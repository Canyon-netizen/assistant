#!/usr/bin/env python3
# tests/indexer/test_retrieval_leg_honesty.py
#
# 被测对象：indexer/search.py 的 index_status / retrieve
#
# 守四件事，全部来自 2026-10-03 父会话的真库副本复现（真库 md5 全程未变）：
#
# ① `index_status()` 只看「表在不在、行数 > 0」就报 `ok`
#    真库三场景实测：
#        A 表整个删掉            → no_fts  ✓（:1081 早就接住了，别改坏它）
#        B 表在但**不是虚表**    → ok      ✘ 表在、500 行 > 0，而每一次
#                                        `WHERE chunks_fts MATCH ?` 都抛
#                                        `OperationalError: no such column`
#                                        ⇒ FTS 腿一条都召不回，
#                                          状态却说「索引可用」
#        C 虚表完好              → ok      ✓
#    ⇒ 判据要能分辨 A / B / C，只钉 B 会漏掉「永远报 error」的反向失效。
#
# ② `source` 不许宣称没发生的腿，也不许漏报发生过的腿
#    实测 B 场景：FTS 腿全炸，那 5 条来自 meta 腿，
#    而 `source` 写的是 `['fts']`（宣称没发生的）。
#    只修这一半 ⇒ 变成 `''`（空串，比写错腿更让人困惑）。
#
# ③ `rankings` 过滤了空腿、`weights` 没跟着过滤 ⇒ 权重错位
#    实测：FTS 腿空、meta 腿 9 条时
#        rankings = [meta]   但 weights = [1.0, 2.0]
#    ⇒ `rrf_fuse` 把 1.0 配给 meta 腿，它那 2.0 分量静默消失。
#    而 `:1745` 的注释**自己写着**「必须与 rankings 同步增删」——
#    注释里的论证只在推理层面成立，代码当场就踩了。
#
# ④ `top_k` 从没夹过 ⇒ 负数走 Python 负切片语义
#    实测 `q=attention mechanism`：
#        top_k=5    →   5 条 /  6300 字节
#        top_k=-1   →  46 条 / 70110 字节   9.2 倍越界倾泻
#        top_k=-100 →   0 条 /     2 字节   静默清空
#    静默清空最毒：调用方读到空会当成「我查过了，库里没有」。
#
# 装置：一座**小的合成库**，三条腿都是真的 FTS 虚表。
# 不用真库（51958 块 / 200MB，且真库长期只读）。
"""检索层不许把故障说成能力，也不许把能力说成没有。"""

import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import indexer.search as S  # noqa: E402
from indexer.search import PaperRetriever  # noqa: E402

# 合成库：2 篇论文、每篇 2 块，够三腿各自召回又不至于慢
SEED = [
    ("P1", "Attention Is All You Need", ["attention mechanism maps",
                                          "self attention layer"]),
    ("P2", "Graph Neural Networks", ["graph convolution network"]),
]


def _build(path, *, real_fts=True):
    c = sqlite3.connect(str(path))
    # ⚠⚠ schema 必须**逐字照真库**。真库实测：
    #     chunks_fts USING fts5(text, chunk_id UNINDEXED,
    #                            paper_id UNINDEXED, tokenize='unicode61')
    #     papers_fts  USING fts5(title, abstract, paper_id UNINDEXED, …)
    #   我第一版按「`chunks_fts` 只有 text 一列」的印象建表，漏了
    #   `chunk_id` ⇒ `_fts_exact` 的 `SELECT chunk_id FROM chunks_fts`
    #   抛 `no such column` ⇒ 被它自己的 `except Exception: return []`
    #   **吞成空列表** ⇒ FTS 腿「一条都没召回」⇒ 本文件 8 条断言
    #   全部建立在一个空的 FTS 腿上。
    #
    #   ⚠ 这正是 `_fts_exact` docstring 里 `:1060` 批评的那族病，
    #     只是这次是我自己踩的：**夹具缺件被伪装成了产品行为**。
    #     ⇒ 判据的夹具不只要「能建起来」，还要**证明自己走在
    #       出问题的代码路径上**。第一条判据先跑通再说别的。
    c.executescript(
        """
        -- ⚠ 列名与顺序照真库（`PRAGMA table_info` 实测抄的）：
        --   chunks (id, paper_id, seq, text, section, tokens)
        --   papers (id, title, abstract, year, venue, url, pdf_path,
        --           citation_count, source, added_at, meta_json)
        --   漏 `chunks.section` 就会被 `_hydrate` 的
        --   `except sqlite3.OperationalError: return []` 吞成「0 条结果」。
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
                             year INTEGER, venue TEXT, url TEXT,
                             pdf_path TEXT, citation_count INTEGER DEFAULT 0,
                             source TEXT DEFAULT 'arxiv', added_at TEXT,
                             meta_json TEXT DEFAULT '{}');
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER,
                             text TEXT, section TEXT, tokens INTEGER);
        CREATE VIRTUAL TABLE papers_fts USING fts5(
            title, abstract, paper_id UNINDEXED, tokenize='unicode61');
        """)
    if real_fts:
        c.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                  "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                  "tokenize='unicode61')")
    else:
        # ⚠ 场景 B：表在、行数 > 0，但**不是虚表** ⇒ MATCH 必炸。
        #   这是 ① 那个缺陷的触发方式：FTS5 虚表被换成同名普通表
        #   （导入中断 / 手工改库 / 从旧 schema 迁移）。
        c.execute("CREATE TABLE chunks_fts (text TEXT, chunk_id INTEGER, "
                  "paper_id TEXT)")
    for pid, title, texts in SEED:
        c.execute("INSERT INTO papers (id, title, abstract, year, source, "
                  "added_at, meta_json) VALUES (?,?,?,?,?,?,?)",
                  (pid, title, "abstract " + title, 2017, "arxiv", "", "{}"))
        c.execute("INSERT INTO papers_fts (title, abstract, paper_id) "
                  "VALUES (?,?,?)", (title, "abstract " + title, pid))
        for seq, t in enumerate(texts):
            cur = c.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?,?,?,?,?)", (pid, seq, t, "body", len(t.split())))
            cid = cur.lastrowid
            c.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                      "VALUES (?,?,?)", (t, cid, pid))
    c.commit()
    c.close()
    return str(path)


def _R(path, **kw):
    return PaperRetriever(db_path=str(path), **kw)


@pytest.fixture()
def good(tmp_path):
    """虚表完好（场景 C）——负控基准。"""
    return _R(_build(tmp_path / "good.db"))


@pytest.fixture()
def fake_fts(tmp_path):
    """表在但不是虚表（场景 B）——① 的触发场景。"""
    return _R(_build(tmp_path / "fake.db", real_fts=False))


@pytest.fixture()
def no_fts(tmp_path):
    """表整个没有（场景 A）——别把它改坏。"""
    p = tmp_path / "gone.db"
    r = _R(_build(p))
    c = sqlite3.connect(str(p))
    c.execute("DROP TABLE chunks_fts")
    c.commit()
    c.close()
    return r


# ── 0 夹具自证：这组必须先绿，否则后面每条都是空转 ──────────────

def test_夹具自证_fts腿真的召回了(good):
    """**这一条是全文件的前提**，必须最先跑。

    我第一版合成库漏建 `chunks_fts.chunk_id`（真库有，我按印象建）⇒
    `_fts_exact` 的 `SELECT chunk_id …` 抛 `no such column` ⇒ 被它自己的
    `except Exception: return []` 吞成空列表 ⇒ 现象是「FTS 腿一条没召回」，
    而真相是**装置缺件**。本文件 8 条断言当时全部建立在这条空腿上。

    ⇒ 「FTS 腿返回空」这个前提**必须被独立证明**，不能默认。
      这不是给未来的人看的提醒，是给**现在**的装置看的健康检查。
    """
    hits = good._fts_search("attention", paper_scope="")
    assert hits, ("合成库的 FTS 腿一条都没召回 —— 装置失效，"
                  "本文件其余断言全建立在空的腿上")


def test_夹具自证_三张表schema与真库一致(good):
    """列名对不上时，报错会被 `except …: return []` 伪装成「没命中」。

    我在这个文件上连栽**两次**：
      ① 漏 `chunks_fts.chunk_id` ⇒ `_fts_exact` 抛 `no such column`
         ⇒ 被 `except Exception: return []` 吞 ⇒ 「FTS 腿空」
      ② 漏 `chunks.section` ⇒ `_hydrate` 抛 `no such column`
         ⇒ 被 `except sqlite3.OperationalError: return []` 吞 ⇒ 「0 条结果」
    两次的现象都长得像产品行为（真的召回不到），真相都是**装置缺列**。

    ⇒ 所以把真库的列名直接钉在这里。装置与 schema 的一致性
      **必须被独立证明**，不能靠「跑出来是绿的」—— 那正是缺列时的表现。
    """
    import sqlite3 as _sq
    con = _sq.connect(good.db_path)
    try:
        cols = {t: [r[1] for r in con.execute("PRAGMA table_info(%s)" % t)]
                for t in ("chunks", "chunks_fts", "papers", "papers_fts")}
    finally:
        con.close()
    assert cols["chunks"] == ["id", "paper_id", "seq", "text", "section",
                              "tokens"], cols["chunks"]
    assert cols["chunks_fts"] == ["text", "chunk_id", "paper_id"], \
        "chunks_fts 列与真库不一致：%r" % (cols["chunks_fts"],)
    assert cols["papers_fts"] == ["title", "abstract", "paper_id"], \
        "papers_fts 列与真库不一致：%r" % (cols["papers_fts"],)
    assert cols["papers"] == ["id", "title", "abstract", "year", "venue",
                             "url", "pdf_path", "citation_count", "source",
                             "added_at", "meta_json"], \
        "papers 列与真库不一致：%r" % (cols["papers"],)


# ── ① index_status 必须自己真走一遍那条路 ────────────────────────

def test_表在但不是虚表时必须报不可用而不是ok(fake_fts):
    st = fake_fts.index_status()
    assert st["state"] != "ok", \
        "表在、行数 > 0 就报「索引可用」，而 MATCH 必炸：%r" % st
    assert st["ok"] is False, st
    # 报错必须**说清是哪一道不过**，且带上真实原因
    assert "不可用" in st["detail"], st["detail"]
    assert "no such column" in st["detail"] or "OperationalError" in st["detail"], \
        "没透出真实原因，用户无从知道该做什么：%s" % st["detail"]


def test_负控_虚表完好时必须报ok(good):
    """防止「永远报 error」这种反向失效混过 ①。"""
    st = good.index_status()
    assert st["state"] == "ok", "完好的索引被误报成不可用：%r" % st
    assert st["ok"] is True, st


def test_负控_表不存在时仍报no_fts而不是error(no_fts):
    """`:1081` 早就接住了这一档，别把它改成 error 之外的东西。"""
    st = no_fts.index_status()
    assert st["state"] == "no_fts", \
        "表整个不在应当报 no_fts（可执行的重建提示），实测 %r" % st
    assert st["ok"] is False, st


# ── ② source 必须只宣称真的召回过的腿 ────────────────────────────

def test_fts腿炸了不许再宣称fts(fake_fts):
    got = fake_fts.retrieve("attention mechanism", top_k=5, use_vector=False)
    assert got, "这条查询在合成库里应当还有 meta 腿能召回"
    for r in got:
        assert "fts" not in r.get("source", ""), \
            "FTS 腿一条没召回（查询抛错）却宣称 fts：%r" % r.get("source")


def test_fts腿炸了source不许是空串(fake_fts):
    """只修「无条件 append fts」的一半 ⇒ source 变成 ''。

    空串读起来像「这批结果没有出处」，比写错腿更让人困惑。
    """
    got = fake_fts.retrieve("attention mechanism", top_k=5, use_vector=False)
    for r in got:
        assert r.get("source"), "source 是空串：%r" % r
        assert r.get("source") != "no_leg", \
            "明明有腿参与了却报 no_leg：%r" % r


def test_负控_一切正常时source确实含fts(good):
    got = good.retrieve("attention mechanism", top_k=5, use_vector=False)
    assert got, "合成库里查不到东西，装置失效"
    for r in got:
        assert "fts" in r.get("source", ""), \
            "FTS 腿真的召回过却没出现在 source 里：%r" % r.get("source")


# ── ③ weights 必须跟着 rankings 一起过滤 ─────────────────────────

def test_空腿被剔掉时权重不许错位(good, monkeypatch):
    """③ 的核心断言：量**运行时行为**，不看源码形态。

    旧写法是 grep「有没有同步过滤的那几行」——那是在问「代码长得像
    不像我写的那样」，写法一变就报假警（真的栽过）。
    """
    seen = {}
    orig = S.rrf_fuse

    def spy(rankings, k=60, weights=None):
        seen["n"] = len(rankings)
        seen["w"] = list(weights) if weights is not None else None
        return orig(rankings, k, weights)

    monkeypatch.setattr(S, "rrf_fuse", spy)
    # ⚠ 2026-10-04：`section` 是 `_fts_search` 的第三个位置参数，
    #   替身漏了它 ⇒ 「unexpected keyword argument 'section'」。
    monkeypatch.setattr(PaperRetriever, "_fts_search",
                        lambda self, q, paper_scope="", section="": [])
    good.retrieve("attention mechanism", top_k=5, use_vector=False)

    assert seen["n"] == len(seen["w"]), \
        "腿数 %d != 权重数 %r ⇒ rrf_fuse 里 weights[i] 配到了第 i 条腿，" \
        "而第 i 条已经不是原来那条" % (seen["n"], seen["w"])
    assert seen["w"] == [S._META_LEG_WEIGHT], \
        "只剩 meta 腿时它必须拿到自己的 %s，实测 %r" \
        % (S._META_LEG_WEIGHT, seen["w"])


def test_负控_两腿都在时权重仍是各自的值(good, monkeypatch):
    """防止「过滤」写成「清空」这种反向失效。"""
    seen = {}
    orig = S.rrf_fuse

    def spy(rankings, k=60, weights=None):
        seen["n"] = len(rankings)
        seen["w"] = list(weights) if weights is not None else None
        return orig(rankings, k, weights)

    monkeypatch.setattr(S, "rrf_fuse", spy)
    good.retrieve("attention mechanism", top_k=5, use_vector=False)
    assert seen["n"] == len(seen["w"]), seen
    assert seen["w"] == [1.0, S._META_LEG_WEIGHT], \
        "两条腿的权重应当是 [fts 1.0, meta %s]，实测 %r" \
        % (S._META_LEG_WEIGHT, seen["w"])


# ── ④ top_k 必须被夹到合法区间 ──────────────────────────────────

@pytest.mark.parametrize("bad", [-1, -2, -100, -1000])
def test_负top_k不许倾泻也不许静默清空(good, bad):
    """`[:top_k*2]` 在负数下是「去掉末尾 N 条」，不是「不要」。

    实测真库：`top_k=-1` → 46 条 / 70KB，`top_k=-100` → 0 条。
    两者都是把一个非法参数渲染成「一个合法的结果集」。
    """
    got = good.retrieve("attention", top_k=bad, use_vector=False)
    assert len(got) <= S.TOP_K_MAX, \
        "top_k=%d 越界返回 %d 条（真库实测 46 条 / 70KB）：%d" \
        % (bad, len(got), S.TOP_K_MAX)
    # 不许静默清空成「库里没有」：合成库里明明有 3 块命中 attention
    assert got, "top_k=%d 让全部命中消失 ⇒ 调用方会当成「库里没有」" % bad


def test_超大top_k被夹到上限(good):
    got = good.retrieve("attention", top_k=10 ** 7, use_vector=False)
    assert len(got) <= S.TOP_K_MAX, len(got)


def test_正常top_k逐位不变(good):
    """夹取不能顺手改掉正常路径的行为。"""
    got = good.retrieve("attention", top_k=2, use_vector=False)
    assert len(got) == 2, "top_k=2 应当回 2 条，实测 %d" % len(got)


def test_top_k区间常量本身合法():
    assert S.TOP_K_MIN == 0
    assert S.TOP_K_MAX >= 1
    assert S.TOP_K_MIN < S.TOP_K_MAX
