# -*- coding: utf-8 -*-
"""问题里点了论文 id：系统必须**看那几篇**，而不是碰巧搜到。

## 缺陷（2026-10-04 真库实测，只读副本）

研究者最常问的一类是横向对比。他把 id 写进问题里：

    「对比 2608.00133v1 和 2607.17560v1 的实验设置」

改前实测：`state = ok`，返回 4 段，来自

    2606.29502v1 / 2607.10390v1 / 2607.17326v1 / 2607.28026v1

—— **与用户点的两篇毫无关系**。界面上是「4 条来源」，
模型据此写对比 ⇒ **自信地答了另一个问题**。

这比 0 条坏得多：0 条用户会换个说法；给了别的论文他会当成对比结论。

## 为什么这不是「自动定位」

`chat.py` 里拒绝过「拿问题匹配本篇小节标题」（实测精度 0.00~0.14）——
**那是猜**。arXiv id 不是猜：它在库里有没有、是不是同一篇，
可以精确查证（`scope_diagnosis` 本来就会做版本后缀匹配）。
⇒ 风险等级完全不同，值得分开做。

## 三件事都要做，缺一件就还是「看起来对」

① **认 id → 当作用域**（`_scope_clause` 走 `IN`）
② **把 id 从检索词里摘掉** —— 它被编译成 `"2608" OR "00133v1"` 这种
   词项，英文正文里根本没有，白占权重还挤掉能命中的分支
③ **每篇至少一个引用位** —— 作用域下去重让路那条是为单篇设计的，
   拿它处理 2 篇 4 段，胜出的那篇吃满全部 4 个位
   ⇒ 拿到的仍是**单篇**证据，模型照样写「对比」

⚠ 只做 ①② 时，**某一篇 0 命中**会让对比缺一边
  （中文提问 + 英文正文，这不是罕见分支而是常态）。
  ⇒ 还要 ④ 给没命中的那篇补它自己的开篇，并如实标注那是开篇。

## ⚠⚠ 本文件最要紧的一条：不能说「按你点的找」而实际没找

系统因为文字里的 id 收窄了范围，那是**替用户做的判断**。
不说的话用户无法区分「按我点的两篇找的」与
「全库按相关度找的、恰好这两篇分数高」。⇒ 载荷 + 前端横幅都要有判据。
"""
from __future__ import annotations

import ast
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.chat import (  # noqa: E402
    _deal_by_paper, _resolve_query_papers, strip_query_paper_ids)

A = "2608.00133v1"
B = "2607.17560v1"


# ── ① 解析：认得出来，且只认库里真有的 ──────────────────────────

def _resolver(ids):
    """**照抄真解析器的形状**：先精确查，查不到再按 base（去版本后缀）查。

    ⚠ 第一版这里只做集合成员判断，于是「少打后缀也能认」那条判红 ——
      看起来像产品缺陷，其实**版本后缀容错在 `scope_diagnosis` 里**
      （它本来就会报 `near`），不在 `_resolve_query_papers` 里。
      判据的替身**必须与真接缝同形**，否则它在测一个不存在的缺口。
    """
    table = set(ids)
    base_of = lambda s: s[:s.rindex("v")] if "v" in s and s.rindex("v") > 0 else s

    def _r(pid):
        if pid in table:
            return pid
        b = base_of(pid)
        hits = [x for x in table if base_of(x) == b]
        return hits[0] if len(hits) == 1 else ""
    return _r


def test_认得出问题里的id():
    got, missing = _resolve_query_papers(
        "对比 %s 和 %s 的实验设置" % (A, B), _resolver([A, B]))
    assert got == [A, B]
    assert missing == []


def test_少打了版本后缀也能认():
    """用户写 `2305.16291`，库里有 `2305.16291v1` —— 极常见。"""
    got, _m = _resolve_query_papers("看 2305.16291 这篇",
                                    _resolver(["2305.16291v1"]))
    assert got == ["2305.16291v1"]


def test_多打了版本后缀也能认():
    """用户写 `2305.16291v9`，库里是裸 `2305.16291`。"""
    got, _m = _resolve_query_papers("看 2305.16291v9",
                                    _resolver(["2305.16291"]))
    assert got == ["2305.16291"]


def test_库里没有的id单独报出来():
    got, missing = _resolve_query_papers(
        "对比 %s 和 9999.99999v1" % A, _resolver([A]))
    assert got == [A]
    assert missing == ["9999.99999"], "认不出的 id 必须单独报，不能静默丢"


def test_同一个id出现两次只算一次():
    got, _m = _resolve_query_papers("%s 和 %s" % (A, A), _resolver([A]))
    assert got == [A]


def test_问题里没有id就什么都不认():
    got, missing = _resolve_query_papers("对比两篇讲扩散的论文", _resolver([A]))
    assert got == [] and missing == []


def test_不像id的数字不能被认成论文():
    """`2607.12345` 是 id；`2024.5678` 也长得像 —— ⚠ 那正是 arXiv 的形态。

    这里能区分的只有**库里有没有**，所以判据是「认不出」（resolver 返空）
    ⇒ 必须落到 `missing` 而不是 `found`。**故意不引入词表猜测**。
    """
    got, missing = _resolve_query_papers("2024.5678 那篇", _resolver([A]))
    assert got == []
    assert missing == ["2024.5678"]


# ── ② 检索词：id 必须摘掉（它是标识符，不是词）──────────────────

def test_摘掉id之后只剩真正要搜的部分():
    out = strip_query_paper_ids("对比 %s 和 %s 的实验设置" % (A, B))
    # ⚠ 不能手写期望的空格数 —— 摘 id 是 `sub(" ", …)`，留下几个空格
    #   取决于原文里有几个。第一版手写了「对比   和 的实验设置」，
    #   而真实是三个空格，判据红在自己身上。
    # ⇒ 折叠空白后比：**词**一个不能少、一个不能多。
    assert out.split() == "对比 和 的实验设置".split()


def test_摘id不改变其它文字():
    q = "把 A 这篇的 %s 方法用到 %s 上" % (A, B)
    out = strip_query_paper_ids(q)
    assert "A 这篇的" in out and "方法用到" in out and "上" in out
    assert A not in out and B not in out


def test_问题里没有id时摘完逐字相同():
    q = "对比两篇讲扩散模型可控生成的论文"
    assert strip_query_paper_ids(q) == q


# ── ③ 发牌：每篇至少一个引用位 ──────────────────────────────────

def _s(pid, n):
    return {"paper_id": pid, "chunk_id": n, "score": 100 - n, "n": 1}


def test_两篇都必须拿到位():
    out = [_s(A, 0), _s(A, 1), _s(A, 2), _s(A, 3),
           _s(B, 10), _s(B, 11), _s(B, 12), _s(B, 13)]
    got = _deal_by_paper(out, [A, B], 4)
    assert {x["paper_id"] for x in got} == {A, B}, (
        "少数派拿到了 0 个引用位 ⇒ 拿到的仍是单篇证据，"
        "模型照样写「对比」")


def test_发牌按用户点名的顺序起手():
    out = [_s(A, 0), _s(A, 1), _s(B, 10), _s(B, 11)]
    got = _deal_by_paper(out, [A, B], 2)
    assert [x["paper_id"] for x in got] == [A, B]


def test_某一篇没命中时不凑数():
    """没命中就是没命中 ⇒ 不给它发牌。

    硬凑 = 把没命中的那一篇说成有依据 —— 本项目治过很多次的谎报。
    """
    out = [_s(A, 0), _s(A, 1), _s(A, 2), _s(A, 3)]
    got = _deal_by_paper(out, [A, B], 4)
    assert {x["paper_id"] for x in got} == {A}
    assert len(got) == 4


def test_某一篇段落数少于轮数时不能越界():
    """⚠ 这一条给 `used < len(bucket)` 那道闸上牙齿。

    夹具 A 5 块 / B **1** 块、top_k=4：第二轮轮到 B 时
    `bucket[1]` 已越界。闸去掉 ⇒ 直接 IndexError。
    实测：上一版夹具两篇都是 5 块，**永远走不到**那一步，
    于是变异 A6（去掉这道闸）判据不红。
    """
    out = [_s(A, i) for i in range(5)] + [_s(B, 99)]
    got = _deal_by_paper(out, [A, B], 4)
    assert [x["chunk_id"] for x in got] == [0, 99, 1, 2], (
        "发牌顺序错了：B 的一张，然后 A 依次补齐。实得 %r"
        % [x["chunk_id"] for x in got])


def test_发牌不超过top_k():
    out = [_s(A, i) for i in range(5)] + [_s(B, i) for i in range(5, 10)]
    assert len(_deal_by_paper(out, [A, B], 4)) == 4
    assert len(_deal_by_paper(out, [A, B], 2)) == 2


def test_发牌不重复发同一段():
    out = [_s(A, 0), _s(A, 1), _s(B, 10), _s(B, 11)]
    got = _deal_by_paper(out, [A, B], 4)
    assert len({x["chunk_id"] for x in got}) == len(got)


def test_空输入不炸():
    assert _deal_by_paper([], [A, B], 4) == []


# ── ④ SQL 形状：多篇走 IN，且**单篇逐字节不变** ──────────────────

def test_多篇走IN():
    from indexer.search import _scope_clause
    sql, args = _scope_clause([A, B])
    assert "IN (?,?)" in sql and args == (A, B)


def test_单篇逐字节等于改之前():
    from indexer.search import _scope_clause
    assert _scope_clause(A) == (" AND paper_id = ?", (A,))
    assert _scope_clause(A, "S") == (
        " AND paper_id = ? AND chunk_id IN "
        "(SELECT id FROM chunks WHERE paper_id = ? AND section = ?)",
        (A, A, "S"))


def test_多篇加小节时子查询也必须限定全部id():
    """⚠ 只在 `paper_id = ?` 那半过滤的话，另一篇的同名小节会被收进来
    （库里确实有两篇共用 `1.2.1 …` 这样的小节名）。"""
    from indexer.search import _scope_clause
    sql, args = _scope_clause([A, B], "S")
    assert sql.count("paper_id = ?") == 2, "子查询里少了一篇的限定"
    assert args == (A, B, "S", A, B), (
        "占位符与参数对不上 —— SQLite 会报错或静默绑错列")


def test_传列表而不是str不会变成字面量():
    """⚠ 原来 `str(paper_scope or "")` 会把 list 变成 `"['a', 'b']"` ——
    静默 0 命中，且与「库里真没有」在界面上完全一样。"""
    from indexer.search import _scope_ids
    assert _scope_ids([A, B]) == [A, B]
    assert _scope_ids(A) == [A]
    assert _scope_ids("") == [] and _scope_ids(None) == []
    assert _scope_ids([A, A, " ", ""]) == [A], "要去重也要去空"


# ── ⑦ 端到端：这一节才是**大多数变异**的接缝 ────────────────────
#
# ⚠⚠⚠ 上面 ①~⑥ 全在测**纯函数**，于是「这些纯函数有没有被接上」
#   一条都没验。实测：变异台 13 条正控里 **10 条保持绿** ——
#   把「认了 id 之后真的当作用域」「真的传给检索层」
#   「真的发牌」「真的补开篇」「真的报出去」全删掉，判据照样全绿。
#
#   那正是本项目反复吃的「载荷算对了、没投递」，
#   而且这里连「投递」都不成立：**中间那一段没人走过**。
#
#   ⇒ 下面这几条走**真实的库 + 真实的 `retrieve_sources_detailed`**。
_SCHEMA = [
    """CREATE TABLE papers (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, abstract TEXT,
        year INTEGER, venue TEXT, url TEXT, pdf_path TEXT,
        citation_count INTEGER DEFAULT 0, source TEXT, meta_json TEXT)""",
    """CREATE TABLE chunks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT, seq INTEGER,
        text TEXT NOT NULL, section TEXT, tokens INTEGER)""",
    """CREATE TABLE embeddings (
        chunk_id INTEGER PRIMARY KEY, dim INTEGER NOT NULL,
        vector BLOB NOT NULL, model TEXT NOT NULL)""",
]

# 两篇都用同一个词，但要能分清「A 的段」与「B 的段」——靠正文里的独有词
A_ONLY = "alphaonly"
B_ONLY = "betaonly"
SHARED = "quaternion"          # 两篇都有
NOTHING = "zzznotpresentzzz"   # 两篇都没有
# 第三篇：正文里**没有** `experimental setup`。
# ⚠ 没有它就没有「一篇命中、一篇没命中」的场景 ⇒ 「补开篇把缺口盖住」
#   这类谎报在判据里完全不可见（实测：变异 A12 因此不红）。
T_ID = "2607.00009v1"


def _build_e2e(path: Path):
    con = sqlite3.connect(str(path))
    for sql in _SCHEMA:
        con.execute(sql)
    con.execute("INSERT INTO papers (id,title,abstract,year,meta_json) "
                "VALUES (?,?,?,?,?)", (A, "Paper A", "a", 2026, "{}"))
    con.execute("INSERT INTO papers (id,title,abstract,year,meta_json) "
                "VALUES (?,?,?,?,?)", (B, "Paper B", "b", 2026, "{}"))
    con.execute("INSERT INTO papers (id,title,abstract,year,meta_json) "
                "VALUES (?,?,?,?,?)", (T_ID, "Paper T", "t", 2026, "{}"))
    fts = []
    # ⚠⚠ 数量必须**刻意不对称**：A 20 块、B 2 块，且两块都含 SHARED。
    #   对称时「取前 top_k 段」与「轮流发牌」的结果**碰巧一样** ——
    #   实测夹具对称时，变异 A4（把发牌换回 `out[:top_k]`）**判据不红**。
    #   让少数派只有 2 块之后，它才抢不到 top_k=4 里的位子，
    #   两个实现才分得开。
    for pid, own, tag, n in ((A, A_ONLY, "A", 20), (B, B_ONLY, "B", 2)):
        for i in range(n):
            # ⚠ 正文必须含 `experimental setup`。
            #   问句是中文（「的实验设置」），而 `unicode61` 不切中文
            #   ⇒ 只有靠桥接表那条 `实验设置 → experimental setup` 才召得回。
            #   少了它，端到端用例**全程 0 命中**，全靠「补开篇」撑着通过
            #   —— 那正是它变成假绿的路径（实测：夹具里没有它时
            #   `scope_papers_hit` 是 `[]`）。
            body = ("%s %s %s %s experimental setup. Paragraph %d of %s "
                    "reports every metric with five independent seeds over "
                    "three public benchmarks and a full ablation study. "
                    % (own, tag, own, SHARED, i, tag) * 3)
            cur = con.execute(
                "INSERT INTO chunks (paper_id,seq,text,section,tokens) "
                "VALUES (?,?,?,?,?)", (pid, i, body, "1 Intro", len(body) // 4))
            fts.append((body, cur.lastrowid, pid))
    # T：正文**不含** `experimental setup` ⇒ 问「实验设置」时它 0 命中，
    # 而补开篇会把它补回来 ⇒ 「命中」必须是补**之前**算的。
    for i in range(3):
        body = ("gammaonly gammaonly. Paragraph %d of T concerns theoretical "
                "analysis and convergence proofs, with no empirical protocol "
                "described anywhere in this paper. " % i) * 4
        cur = con.execute(
            "INSERT INTO chunks (paper_id,seq,text,section,tokens) "
            "VALUES (?,?,?,?,?)", (T_ID, i, body, "1 Intro", len(body) // 4))
        fts.append((body, cur.lastrowid, T_ID))
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                "tokenize = 'unicode61')")
    con.executemany("INSERT INTO chunks_fts(text,chunk_id,paper_id) "
                    "VALUES (?,?,?)", fts)
    con.commit()
    con.close()
    return path


@pytest.fixture
def e2e_db(tmp_path, monkeypatch):
    path = _build_e2e(tmp_path / "papers.db")
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    return path


def _ask(db_path, q, top_k=4):
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db_path)
    return C.retrieve_sources_detailed(q, top_k=top_k)


def test_端到端_点两篇就只回这两篇的段(e2e_db):
    out, st = _ask(e2e_db, "对比 %s 和 %s 的实验设置" % (A, B))
    assert st.get("scope_papers") == [A, B], (
        "没把问题里的 id 当成作用域 —— 状态键是 %r" % sorted(st.keys()))
    got = {s["paper_id"] for s in out}
    assert got <= {A, B}, (
        "限定了却返回了别的论文：%s" % sorted(got))


def test_端到端_两篇都必须拿到引用位(e2e_db):
    """⚠ 这是「多篇对比」能不能用的分水岭。

    拿到的若是单篇证据，模型照样写对比，而界面显示
    「只在你点的 2 篇里找」—— **那是最坏的一类看起来对**。
    """
    out, _st = _ask(e2e_db, "对比 %s 和 %s 的实验设置" % (A, B))
    got = {s["paper_id"] for s in out}
    assert got == {A, B}, (
        "少数派拿到 0 个引用位 ⇒ 拿到的仍是单篇证据。实得：%s"
        % {p: sum(1 for s in out if s["paper_id"] == p) for p in got})


def test_端到端_命中必须是真检索到的不是补开篇(e2e_db):
    """⚠⚠ 这一条是补开篇那个功能的**诚实性守卫**。

    补完之后再算「命中」的话，某一篇哪怕**根本没被检索到**
    也会算成命中 —— 补进去的开篇把缺口盖住了。
    实测：那正是第一版的样子，变异 A12（把 hit 改回补后算）因此判据不红。

    ⚠ 场景必须真的造出「一篇命中、一篇没命中」：
      T 的正文里没有 `experimental setup`，问「实验设置」时它必然 0 命中。
    """
    out, st = _ask(e2e_db, "对比 %s 和 %s 的实验设置" % (A, T_ID))
    assert st.get("scope_papers_hit") == [A], (
        "T 根本没被检索到，不能算成命中。实得 hit=%r missed=%r padded=%r"
        % (st.get("scope_papers_hit"), st.get("scope_papers_missed"),
           st.get("scope_papers_padded")))
    assert st.get("scope_papers_missed") == [T_ID]
    assert st.get("scope_papers_padded") == [T_ID]
    # 补了也要**真的出现在结果里**（对比不塌成单篇）
    assert {s["paper_id"] for s in out} == {A, T_ID}


def test_端到端_两篇都有内容时都必须真检索到(e2e_db):
    """⚠⚠ 用来区分「限定生效」与「限定退化成只查第一篇 + 补开篇」。

    补开篇那一步会**掩盖**作用域没生效：只查了 A 之后，
    B 的开篇被补进来，`{A, B}` 仍然成立，界面上也仍然显示
    「只在你点的 2 篇里找」—— 但 B 的内容是**开篇**，
    而用户问的是「实验设置」。

    实测：变异 A3（`paper_scope=scoped_paper`，只传第一篇）
    在只有「结果里有没有 B」这一条判据时**判据不红**。
    ⇒ 必须钉「**真检索到**」，也就是 `hit` 里要有它、`missed` 里不能有。
    """
    _out, st = _ask(e2e_db, "对比 %s 和 %s 的实验设置" % (A, B))
    assert st.get("scope_papers_hit") == [A, B], (
        "两篇正文里都有 experimental setup，却没都检索到 ⇒ "
        "作用域多半退化成了只查第一篇。hit=%r missed=%r"
        % (st.get("scope_papers_hit"), st.get("scope_papers_missed")))
    assert not st.get("scope_papers_missed"), (
        "不该有「没找到」的：%r" % st.get("scope_papers_missed"))


def test_端到端_少数派的段数不该被多数派挤光(e2e_db):
    """夹具里 A 20 块 / B 2 块 —— 少数派只有 2 块，
    「取前 4 段」会全给 A。这条钉住轮流发牌真的在起作用。"""
    out, _st = _ask(e2e_db, "对比 %s 和 %s 的实验设置" % (A, B), top_k=4)
    nb = sum(1 for s in out if s["paper_id"] == B)
    assert nb >= 1, "B 只有 2 块，却一个引用位都没拿到：%r" % [
        s["paper_id"] for s in out]


def test_端到端_id不会被当成检索词(e2e_db):
    """`A_ONLY` 只在 A 里；改了作用域之后按「对比 和 的实验设置」搜，
    能不能召回来是另一回事 —— 但**id 本身不该进检索词**。

    判据用 `status["query"]`：它必须**不含** id。
    """
    _out, st = _ask(e2e_db, "对比 %s 和 %s 的实验设置" % (A, B))
    q = str(st.get("query") or "")
    assert A not in q and B not in q, (
        "id 还在检索词里 ⇒ 它会被编译成必然不匹配的 FTS 词项：%r" % q)
    assert "实验设置" in q, "真正要搜的那部分被一起摘掉了：%r" % q


def test_端到端_库里没有的id必须报出来(e2e_db):
    _out, st = _ask(e2e_db, "对比 %s 和 9999.99999v1" % A)
    assert st.get("scope_papers_unknown") == ["9999.99999"], (
        "认不出的 id 被静默丢掉 ⇒ 用户以为系统看过了")


def test_端到端_没点id时行为完全不变(e2e_db):
    """不设作用域 ⇒ 不得被多篇逻辑碰到。"""
    out, st = _ask(e2e_db, "alphaonly")
    assert "scope_papers" not in st
    assert out and {s["paper_id"] for s in out} == {A}


def test_端到端_已经有单篇作用域时不再从文字里认(e2e_db):
    """用户已经用界面指明了「哪一篇」⇒ 再从文字认一遍就是替他改问题。"""
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(e2e_db)
    out, st = C.retrieve_sources_detailed(
        "对比 %s 和 %s" % (A, B), top_k=4, paper_id=A)
    assert not st.get("scope_papers"), (
        "已经有作用域了还从文字里认 —— 那是替用户改问题")
    assert {s["paper_id"] for s in out} == {A}


def test_端到端_某一篇没命中时补它自己的开篇(e2e_db):
    """中文问法在英文正文里 0 命中是**常态**（`unicode61` 不切中文）。

    补开篇 + 如实标注，是让对比**不塌成单篇**的最后一环。
    """
    out, st = _ask(e2e_db, "对比 %s 和 %s 的这两篇有什么不同" % (A, B))
    got = {s["paper_id"] for s in out}
    assert got == {A, B}, (
        "对比缺了一边 ⇒ 结论必然是单边的。实得：%s" % sorted(got))
    if st.get("scope_papers_missed"):
        assert st.get("scope_papers_padded"), (
            "说了「没找到」却没说明给的是什么")


def test_端到端_两篇都没命中时也给得出东西(e2e_db):
    out, st = _ask(e2e_db, "对比 %s 和 %s 的 %s" % (A, B, NOTHING))
    assert st.get("scope_papers") == [A, B]
    assert out, "两篇都没命中时仍应给出各自的开篇，而不是 0 条"


# ── ⑤ 投递：状态字段必须在白名单里（否则界面收不到）─────────────

def test_多篇标记会通过SSE投递():
    from app.backend.chat import needs_local_search_notice
    assert needs_local_search_notice(
        {"state": "ok", "scope_papers": [A, B]}) is True, (
        "这个标记挂在 state=ok 上，不加进投递门就永远不发 —— "
        "界面那一支成了死代码")
    assert needs_local_search_notice(
        {"state": "ok", "scope_papers_unknown": ["9999.99999"]}) is True


def test_投递门里必须真的有这两个字段():
    """AST 查条件，不 grep 源码 —— grep 会匹配到注释，
    而那段注释里就写着字段名。"""
    src = (ROOT / "app" / "backend" / "chat.py").read_text("utf-8")
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef)
              and n.name == "needs_local_search_notice")
    ret = next(n for n in ast.walk(fn)
               if isinstance(n, ast.Return) and n.value is not None)
    fields = set()
    for node in ast.walk(ret):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            fields.add(node.args[0].value)
    assert fields, "没解析出字段名 —— 判据自己失效了"
    for f in ("scope_papers", "scope_papers_unknown"):
        assert f in fields, "投递门里没有 %s" % f


def test_真实流式响应区分范围命中缺失和补用开篇(e2e_db, monkeypatch):
    from fastapi.testclient import TestClient

    from app.backend import chat
    from app.backend.server import app

    monkeypatch.setattr(chat, "_papers_db_path", lambda: e2e_db)
    unknown = "9999.99999"
    with TestClient(app) as client:
        response = client.post("/api/chat/stream", json={
            "message": f"对比 {A}、{T_ID} 和 {unknown} 的实验设置",
            "web_search": False,
        })

    assert response.status_code == 200
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: {")]
    (notice,) = [event for event in events if event.get("type") == "local_search_status"]
    assert notice["state"] == "ok"
    assert notice["scope_papers"] == [A, T_ID]
    assert notice["scope_papers_hit"] == [A]
    assert notice["scope_papers_missed"] == [T_ID]
    assert notice["scope_papers_padded"] == [T_ID]
    assert notice["scope_papers_unknown"] == [unknown]
    assert f"补用了 {T_ID} 的开篇" in notice["reason"]
