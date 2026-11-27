#!/usr/bin/env python3
# tests/indexer/test_retrieval_legs_switch.py
#
# 被测对象：`PaperRetriever.retrieve(..., legs=[...])`（2026-10-08 加）
#
# 为什么加它
# ------------------------------------------------------------------
# `use_vector=False` 的语义是「**不要向量腿**」⇒ 得到 **FTS-only**；
# `use_vector=True` ⇒ hybrid。**「只靠向量腿能召回多少」此前没有入口**。
# 想量它只能绕过产品路径直接调 `PaperRetriever`，
# 而那正是 `llm-exp-method.md` §7 陷阱 2 禁止的
# （「指标必须落在用户走的那条路上，否则量的是没人用的路径」）。
#
# ⚠ 本文件钉的是**行为**，不钉私有函数名。
#   只通过公开入口 `retrieve(..., legs=)` 与公开环境变量
#   `PAPER_RETRIEVAL_LEGS` 观测；`_resolve_legs` 是私有的，改它不该让本文件红。
#
# 边界（别越界）
# ------------------------------------------------------------------
# 本文件**不**判断「哪个腿更好」—— 那是实验的活（`docs/experiments/`）。
# 这里只保证「开关切得动、且切了之后代码不骗人」。

import sqlite3
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.indexer.paper_schema import init_db, rebuild_papers_fts  # noqa: E402
from indexer.search import PaperRetriever  # noqa: E402

MODEL = "bge-m3"
DIM = 4
Q4 = [0.1, 0.2, 0.3, 0.4]

# p1/p2/p4/p5 有正文块；**p3 只有标题+摘要、零正文块** ——
# 真库 18698 篇里 17325 篇（92.7%）就是 p3 这个形态，
# 而它们**只**从 `meta_only` 这条腿进来。少了 p3，`meta_only` 分支
# 在本文件里就是恒不进的 ⇒ 判据看着全绿、实际什么都没钉。
_PAPERS = [
    ("p1", "Transformers for Protein Folding",
     "A transformer model folds protein chains end to end.", True),
    ("p2", "Distilling Small Models",
     "We distil a large transformer teacher into a small student.", True),
    ("p3", "Transformer Surveys: A Compact Digest",
     "This digest reviews the transformer architecture family.", False),
    ("p4", "Reinforcement Learning for Tool Use",
     "An agent learns to call external tools with RL rewards.", True),
    ("p5", "On the History of Typewriters",
     "A completely unrelated paper about mechanical keyboards.", True),
]
_REF = ["[1] Vaswani et al. Attention Is All You Need. NeurIPS 2017.",
        "[2] Hinton et al. Deep Residual Learning. CVPR 2016."]


@pytest.fixture(autouse=True)
def _clean_legs_env(monkeypatch):
    """每个用例都把环境变量抹干净。

    ⚠ `PAPER_RETRIEVAL_LEGS` 是**每次 `retrieve()` 都重读**的（刻意不缓存），
      所以外部残留会污染**每一个**用例 —— 症状是「单跑绿、全跑红」。
    """
    monkeypatch.delenv("PAPER_RETRIEVAL_LEGS", raising=False)


@pytest.fixture()
def lib(tmp_path):
    db = tmp_path / "lib.db"
    conn = sqlite3.connect(str(db))
    init_db(conn)
    cid = 0
    for pid, title, abstract, has_body in _PAPERS:
        conn.execute("INSERT INTO papers (id, title, abstract, year) "
                     "VALUES (?,?,?,2024)", (pid, title, abstract))
        if not has_body:
            continue
        for text in [abstract] + ([title + " body."] if pid == "p1" else []):
            cid += 1
            conn.execute("INSERT INTO chunks (id, paper_id, seq, section, text) "
                         "VALUES (?,?,?,?,?)", (cid, pid, cid, "Abstract", text))
            # ⚠ `chunks_fts` **没有触发器**（见 paper_schema 的说明：
            #   显式重建换来「不在查询时偷偷写库」），夹具必须自己插。
            conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                         "VALUES (?,?,?)", (text, cid, pid))
        if pid == "p4":
            for text in _REF:
                cid += 1
                conn.execute("INSERT INTO chunks (id, paper_id, seq, section, text) "
                             "VALUES (?,?,?,?,?)", (cid, pid, cid, "References", text))
                conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                             "VALUES (?,?,?)", (text, cid, pid))
        for row in conn.execute("SELECT id FROM chunks WHERE paper_id=?",
                                (pid,)).fetchall():
            conn.execute(
                "INSERT INTO embeddings (chunk_id, dim, vector, model) VALUES (?,?,?,?)",
                (row[0], DIM, struct.pack("%df" % DIM, *Q4), MODEL))
    rebuild_papers_fts(conn)      # 派生结构交给生产函数（不自己插一遍）
    conn.commit()
    conn.close()
    return str(db)


@pytest.fixture()
def r(lib, monkeypatch):
    """离线检索器：`_embed_query` 打桩 ⇒ **不连任何后端**。

    ⚠ 判据不许依赖我控制不了的网络 —— 那是 `test_vector_leg.py` 里
      `_no_backend_probe` 记下的一次真实翻车（11450 卡死 ⇒ 库维度的用例全被顶红）。

    ⚠⚠ 打桩必须打在**类**上，不能 `rr._embed_query = ...`：
      实例属性在属性查找里**优先于类**，那样下面的「关掉的腿不发查询」
      探针（挂在类上）会被实例属性**遮蔽** ⇒ 断言恒真 ⇒ **恒绿**。
      恒绿比恒红更危险：它看起来在钉东西，实际什么都没钉。
    """
    rr = PaperRetriever(db_path=lib, embed_model=MODEL)
    monkeypatch.setattr(PaperRetriever, "_embed_query",
                        lambda self, q: list(Q4))
    return rr


def sources(hits):
    out = set()
    for h in hits:
        out.update((h.get("source") or "").split("+"))
    return {s for s in out if s}


def pids(hits):
    return {h.get("paper_id") for h in hits}


# ───────────────── ① 开关切得动 ─────────────────────────────────

def test_每条腿单独打开都只留下自己的标注(r):
    """⚠ `meta_only` 产出的 `source` 是 **`meta_abstract`**（`:3452`，
    `match="abstract_only"`），不是 `meta_only`。
    开关名与标注名不是一回事 —— 写判据时别把它们混成一个。"""
    assert sources(r.retrieve("transformer", legs=["vector"])) == {"vector"}
    assert sources(r.retrieve("transformer", legs=["fts"])) == {"fts"}
    assert sources(r.retrieve("transformer", legs=["meta"])) == {"meta"}
    assert sources(r.retrieve("compact digest", legs=["meta_only"])) == {"meta_abstract"}
    assert sources(r.retrieve("它引用了哪些工作", paper_scope="p4",
                              legs=["ref_section"])) == {"ref"}


def test_切与不切结果真的不同(r):
    """恒绿的镜子：**不**断言「两条腿结果相同」。

    ⚠ 第一版想钉「vector-only 与 fts-only 必然不同」。但那是**语料依赖**的
    —— 某条查询下两条腿恰好召回同一批块是完全正常的 ⇒ 写死就是一条
    会随语料漂移的假红。改成断言「至少存在一条查询使两者不同」。
    """
    q = "transformer"
    a = [h.get("chunk_id") for h in r.retrieve(q, legs=["vector"])]
    b = [h.get("chunk_id") for h in r.retrieve(q, legs=["fts"])]
    assert a and b, "两条腿都空 ⇒ 夹具失效，后面所有断言都无意义: %r %r" % (a, b)
    assert a != b, "vector-only 与 fts-only 召回完全相同，开关没起作用"


def test_默认不传legs时三条正文腿都参与(r):
    """默认 = 全开。**这是产品路径**（`chat.py` 不透传任何腿参数）。"""
    assert {"fts", "meta", "vector"} <= sources(r.retrieve("transformer"))


# ───────────────── ② 关掉的腿「连查询都不发」 ────────────────────
#
# ⚠⚠ 这是本文件最重要的一组。若只在 `rankings` 层面排除而不阻止查询，
#   `fts_hits` 仍非空 ⇒ `source` 仍写着 `fts` ⇒ **宣称了一次没发生的检索**
#   —— 与 `indexer/search.py:3147` 那条注释是同一个病。
#
# 观测手段：把该腿的查询方法换成「一调用就炸」。
# 不需要计数：**「没抛」就等于「没调用」**。

def _boomerang(monkeypatch, attr):
    """把 `attr` 换成「一调用就抛」的探针（挂在**类**上）。"""
    def boom(self, *a, **k):
        raise AssertionError("这条腿在被关掉的情况下**仍然发了查询**")
    monkeypatch.setattr(PaperRetriever, attr, boom)
    return attr


def test_探针本身有效_默认路径下必炸(r, monkeypatch):
    """**判据的判据。**

    ⚠ 上面那组全绿有个致命可能：探针挂错了地方（或被实例属性遮蔽）
    ⇒ 无论开关怎么切都不炸 ⇒ 「关掉的腿没发查询」变成恒真。
    必须先证明**探针真的会炸**。这与「0 条命中必须自证模式有效」同族。

    ⚠⚠ 第一版这条之外的所有断言都写反了：给**开着**的那条腿也装了炸探针
      （`legs=["fts"]` 恰恰**应该**调 `_fts_search`）⇒ 一次「判据自己错了」
      伪装成「被测代码没拦住查询」。恒红与恒绿同样致命。
    """
    _boomerang(monkeypatch, "_fts_search")
    with pytest.raises(AssertionError, match="仍然发了查询"):
        r.retrieve("transformer")


# 只开一条腿时，**其余**腿的查询方法一次都不许被调。
# ⚠ `legs=["meta"]` 时 `_fts_meta` 仍要被调一次 —— `meta` 与 `meta_only`
#   共用它（只查一次、两个出口分开取），所以它不在 boom 名单里。
@pytest.mark.parametrize("only, must_not_call", [
    (["fts"], ["_vector_search", "_fts_meta", "_embed_query"]),
    (["vector"], ["_fts_search", "_fts_meta"]),
    (["meta"], ["_fts_search", "_vector_search"]),
    (["meta_only"], ["_fts_search", "_vector_search", "_embed_query"]),
])
def test_关掉的腿连查询都不发(r, monkeypatch, only, must_not_call):
    """关掉的腿**连查询都不发**，不只是「不参与 RRF」。

    逐条不靠参数化会漏方向；这里每个方向一条，
    而「探针真的会炸」由上面那条兜底。
    """
    for attr in must_not_call:
        _boomerang(monkeypatch, attr)
    hits = r.retrieve("transformer" if only != ["meta_only"] else "compact digest",
                      legs=only)
    assert hits, "开着的那条腿却一条都没召回 ⇒ 夹具失效: %r" % (only,)


def test_ref_section关掉时参考文献腿不产出(r):
    """`_reference_chunks_of` 没有被 boom 探针覆盖，这里单独行为化断言。"""
    kw = dict(query="它引用了哪些工作", paper_scope="p4")
    assert "ref" in sources(r.retrieve(legs=["ref_section"], **kw))
    assert "ref" not in sources(r.retrieve(legs=["fts", "meta"], **kw))


# ───────────────── ③ meta 与 meta_only 必须是**两个**开关 ────────

def test_meta与meta_only互不牵连(r):
    """p3 零正文块 ⇒ 它**只能**从 `meta_only` 进来。

    ⚠ 漏掉 `meta_only` 会怎样：`legs=["vector","fts","meta"]` 看着像
    「三条正文腿」，实际真库 92.7% 的论文一条都进不来 ⇒ 臂间对比失去意义。
    这是本实验最容易踩的一条。
    """
    assert "p3" in pids(r.retrieve("compact digest", legs=["meta_only"]))
    assert "p3" not in pids(r.retrieve("compact digest", legs=["vector", "fts", "meta"]))


def test_meta关掉不影响meta_only(r):
    hits = r.retrieve("compact digest", legs=["meta_only"])
    assert sources(hits) == {"meta_abstract"}, "关了 meta 不该把 meta_only 带走"


def test_meta_only关掉时source不再宣称它(r):
    hits = r.retrieve("compact digest", legs=["vector", "fts", "meta"])
    assert "meta_abstract" not in sources(hits)


# ───────────────── ④ 坏输入必须响亮地失败 ────────────────────────

@pytest.mark.parametrize("bad", [["vectr"], ["vector", "bogus"], ["元数据"], "  "])
def test_非法腿名抛异常不静默忽略(r, bad):
    """⚠ 静默忽略拼错的腿名 = 请求三条只跑两条，实验照常出数，
    而那个数的含义与设计的不一样 —— 本项目反复栽的「静默降级」族。"""
    with pytest.raises(ValueError, match="未知的检索腿|腿集合为空"):
        r.retrieve("transformer", legs=bad)


def test_腿集合为空时报错而不是全关(r):
    """`legs=["", "  "]` 不是「全关」也不是「全开」，是**写错了**。"""
    with pytest.raises(ValueError, match="腿集合为空"):
        r.retrieve("transformer", legs=["", " "])


def test_传None等于全开不是全关(r):
    """⚠ `None` 是「别管腿」；传 `None` 却全关会让默认路径变成空库，
    而症状是「检索什么都查不到」—— 与「库里真没有」在界面上完全一样。"""
    assert sources(r.retrieve("transformer", legs=None)) == \
        sources(r.retrieve("transformer"))


# ───────────────── ⑤ 环境变量通道（产品路径能切腿的关键） ───────

def test_环境变量能切腿(r, monkeypatch):
    """`chat.py` 不透传腿参数 ⇒ 环境变量是产品路径唯一的切腿入口。"""
    monkeypatch.setenv("PAPER_RETRIEVAL_LEGS", "fts")
    assert sources(r.retrieve("transformer")) == {"fts"}


def test_显式参数优先于环境变量(r, monkeypatch):
    """评测脚本显式传参时，不能被外部环境悄悄改掉臂。"""
    monkeypatch.setenv("PAPER_RETRIEVAL_LEGS", "fts")
    assert sources(r.retrieve("transformer", legs=["vector"])) == {"vector"}


def test_环境变量每次都重读_同进程内可切(r, monkeypatch):
    """⚠ 不缓存是刻意的：评测要在**同一进程内**逐臂切换。
    缓存会让第二个臂拿到第一个臂的腿集合 —— 结果照常出数，只是全错。"""
    monkeypatch.setenv("PAPER_RETRIEVAL_LEGS", "fts")
    assert sources(r.retrieve("transformer")) == {"fts"}
    monkeypatch.setenv("PAPER_RETRIEVAL_LEGS", "vector")
    assert sources(r.retrieve("transformer")) == {"vector"}


def test_环境变量非法值也要抛(r, monkeypatch):
    monkeypatch.setenv("PAPER_RETRIEVAL_LEGS", "vector,bogus")
    with pytest.raises(ValueError, match="未知的检索腿"):
        r.retrieve("transformer")


# ───────────────── ⑥ `legs` 只收紧，不覆盖既有硬约束 ─────────────

def test_scope内可以只用向量腿且不串篇(r):
    """先限定再排名，显式 vector-only 不混入 FTS 或其它论文。"""
    hits = r.retrieve("transformer", paper_scope="p4", legs=["vector"])
    assert hits and pids(hits) == {"p4"}
    assert sources(hits) == {"vector"}
