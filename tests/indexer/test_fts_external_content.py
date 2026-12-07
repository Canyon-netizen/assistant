# -*- coding: utf-8 -*-
"""`chunks_fts` 改成 **external content**（正文不再存第二份）—— 判据。

## 为什么要有这条（2026-10-20 实测，真库 6.09 GiB / 1,091,555 块）

`chunks_fts` 原来是**普通 FTS5 表** ⇒ 它**自己存了一份正文**
（`chunks_fts_content` = **1,473.7 MiB**），
而那份正文与 `chunks.text` **几乎逐块相同**
（1,181.5 B/块 vs 1,182.4 B/块）⇒ **纯副本**。

⚖ 改法：`content='chunks', content_rowid='id'` ⇒ FTS **不存正文**。
真实切片（30,000 块）实测：

| 建法 | 库大小 | MATCH 命中集合 | 查询延迟 |
|---|---:|---|---|
| 普通 FTS5（现状） | 116,269,056 B | 基准 | 基准 |
| **external content** | **68,845,568 B（-40.8%）** | **逐条一致** | **无差异** |
| contentless | 68,812,800 B（-40.8%） | 逐条一致 | 无差异 |

⇒ 折算全库 **≈ 1,474 MiB = 全库 24%**。
⚖ **contentless 虽然也省，但 `f.paper_id` 取不回来** ⇒ 产品的 JOIN 直接断
⇒ **只有 external content 这条路既省空间又不改查询面**。

## ⚠⚠ 三条承重约定（判据逐条钉住）

① **`rowid` == `chunks.id` == `chunk_id`**
   ⇒ 迁移脚本**一并对齐**；写入路径显式给 rowid。
② **删 `chunks` 必须先删索引**
   ⇒ 反序的代价**不是立刻崩**，是**索引残骸**：MATCH 命中数虚高
   （实测命中 1 条但 JOIN 后 0 行）⇒ 噪音门控被污染。
   ⛔ 而 `'delete'` 命令形式在内容已删时直接 `database disk image is malformed`。
③ **命中词不能靠 `highlight()`**
   ⇒ external content 下索引按**分段文本**建、内容表给**原文**
   ⇒ 字节偏移对不上 ⇒ 标记位置乱（实测中文查询 12 条 → 40 条碎片）
   ⇒ 改走「**逐短语探针**」（命中与否仍由 FTS 决定）。

## 尺子住在产品之外

⚖ 本文件**不**用产品的判定函数算期望值；期望值由本文件自己的 SQL 算。
⚖ 唯一借用产品的是 `fts_shape`（**形状探测**）与 `_expr_phrases`（表达式拆分）——
这两者正是本条要守的对象本身。
"""
from __future__ import annotations

import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tests.srcscan import 代码正文  # noqa: E402
from db.fts_shape import (EXTERNAL_CONTENT_VERSION, fts_delete_paper,  # noqa: E402
                           fts_indexed_ids, fts_insert_chunk, fts_shape)
from indexer.search import cjk_segment  # noqa: E402

#: 普通（自带内容副本）形状的 DDL —— 老库 / 测试夹具用它。
REGULAR_DDL = ("CREATE VIRTUAL TABLE chunks_fts USING fts5("
               "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
               "tokenize = 'unicode61')")

#: external content 形状的 DDL —— 新库用它。
EXTERNAL_DDL = ("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                "content='chunks', content_rowid='id', tokenize = 'unicode61')")

#: 写 FTS 行的那些路径（2026-10-20 全仓清点，与 `test_fts_rowid_alignment.py` 同源）。
#:
#: ⚖⚠ **这 8 处必须全走 `fts_insert_chunk`**：
#: 半改 = 一张表里混着两种形状的行 ⇒ 取回的是**别的块** ⇒ 标签挂错。
WRITE_PATHS = [
    "indexer/pipeline.py",
    "db/arxiv_source.py",
    "db/indexer/incremental.py",
    "db/dpr_source.py",
    "scripts/papers/rechunk_fulltext.py",
    "scripts/papers/rechunk_sections.py",
    "scripts/papers/rebuild_sections.py",
    "scripts/papers/import_zotero_pdfs.py",
]

#: 「删 `chunks`」与「删 FTS 索引」两种动作在源码里的形状。
_DEL_CHUNKS = re.compile(r"DELETE\s+FROM\s+chunks\b", re.IGNORECASE)
_DEL_FTS = re.compile(
    r"fts_delete_paper\s*\(|fts_delete_chunk\s*\(|fts_delete_chunks\s*\(|"
    r"DELETE\s+FROM\s+chunks_fts\b", re.IGNORECASE)
#: 写 FTS 行的动作（用来圈定「哪些文件需要配对的删除」）。
_WRITE_FTS = re.compile(r"fts_insert_chunk\s*\(|INSERT\s+INTO\s+chunks_fts\b",
                        re.IGNORECASE)


# ────────── 夹具 ──────────

def _建库(path, shape="external", rows=None):
    """建一个小库（两种形状各一份）。"""
    rows = rows or []
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("CREATE TABLE IF NOT EXISTS papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("""CREATE TABLE IF NOT EXISTS chunks(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        paper_id TEXT, seq INTEGER, text TEXT NOT NULL, section TEXT, tokens INTEGER,
        chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)""")
    conn.execute(REGULAR_DDL if shape == "regular" else EXTERNAL_DDL)
    for pid, sec, text in rows:
        conn.execute("INSERT OR IGNORE INTO papers(id,title) VALUES(?,?)", (pid, pid))
        cur = conn.execute(
            "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES(?,0,?,?,?)",
            (pid, text, sec, len(text) // 4))
        fts_insert_chunk(conn, cur.lastrowid, text, pid)
    conn.commit()
    conn.close()
    return str(path)


def _样本行(n=3):
    return [
        ("pA", "1 Intro", "attention transformer body alpha"),
        ("pA", "2 Method", "diffusion model body beta"),
        ("pB", "1 Intro", "扩散模型在多步采样中表现更稳"),
    ][:n] or [("pA", "1 Intro", "x")]


# ────────── D1 形状 ──────────

def test_D1_新库建出来就是_external_content():
    """`db.connect` 建的新库 ⇒ FTS 必须是 external content 形状。

    ⚖ 两份 schema（`db/schema.sql` 与 `db/indexer/paper_schema.py`）
    **必须同步** —— 2026-10-03 实测踩过：`papers_fts` 只加进 Python 那份，
    `db.connect` 建出来的库根本没有那张表。
    """
    from db import connect
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        conn = connect(str(Path(td) / "new.db"))
        try:
            assert fts_shape(conn) == "external", (
                "新库的 chunks_fts 不是 external content 形状 ⇒ "
                "它会**再存一份正文**（真库那 1,473.7 MiB 的纯副本）")
        finally:
            conn.close()


def _取FTS_DDL(src: str) -> str:
    """从源码里取出 `chunks_fts` 那条 `CREATE VIRTUAL TABLE` 语句。

    ## ⚠⚠⚠ 为什么要**按语句取**，而不是「文件里含不含某个串」

    2026-10-20 变异台实测：把 `db/indexer/paper_schema.py` 的 DDL 里的
    `content='chunks'` 删掉，**D1b 照样绿** ——
    因为那个文件里的**注释**也写着 `content='chunks'`
    ⇒ 「文件含这个串」这条判据**恒真** ⇒ 摆设。

    ⇒ 只看**建表语句本身**（`CREATE VIRTUAL TABLE` 到 `;`）。
    """
    m = re.search(r"CREATE\s+VIRTUAL\s+TABLE[^;]*chunks_fts[^;]*;",
                  src, re.IGNORECASE | re.S)
    assert m, "源码里找不到 chunks_fts 的建表语句"
    return m.group(0)


def test_D1b_两份_schema的FTS_DDL一致():
    """`db/schema.sql` 与 `db/indexer/paper_schema.py` 的 FTS DDL 必须一致。"""
    a = (_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")
    b = (_ROOT / "db" / "indexer" / "paper_schema.py").read_text(encoding="utf-8")
    ddl_a, ddl_b = _取FTS_DDL(a), _取FTS_DDL(b)
    for ddl, name in ((ddl_a, "db/schema.sql"),
                      (ddl_b, "db/indexer/paper_schema.py")):
        assert "content='chunks'" in ddl, \
            "%s 的 FTS DDL 不是 external content" % name
        assert "content_rowid='id'" in ddl, "%s 缺 content_rowid='id'" % name
    归一 = lambda s: re.sub(r"\s+", " ", s).strip()      # noqa: E731
    assert 归一(ddl_a) == 归一(ddl_b), (
        "两份 schema 的 FTS DDL 不一致：\n  %s\n  %s" % (归一(ddl_a), 归一(ddl_b)))


# ────────── D2 内容副本真的没了 ──────────

def test_D2_外部形状没有内容表():
    """external content ⇒ **没有** `chunks_fts_content` 这张表。

    ⚖ 那是省下来的 1,473.7 MiB 的**载体** ⇒ 表还在就等于没省。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT, "
                 "chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)")
    conn.execute(REGULAR_DDL)
    普通 = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE name LIKE 'chunks_fts%'")}
    conn.close()
    assert "chunks_fts_content" in 普通, "普通形状竟然没有内容表 ⇒ 判据的尺子不对"

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT, "
                 "chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)")
    conn.execute(EXTERNAL_DDL)
    外部 = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE name LIKE 'chunks_fts%'")}
    conn.close()
    assert "chunks_fts_content" not in 外部, (
        "external content 形状竟然还有内容表 ⇒ 正文仍在被存第二份")


# ────────── D3 列值取得回（external 相对 contentless 的唯一优势）──

def test_D3_外部形状取得到paper_id():
    """external content 下 `f.paper_id` **取得回**。

    ⚖ 这是它相对 contentless 的**唯一**优势：contentless 下
    `SELECT paper_id FROM chunks_fts` 直接 `no such column`
    ⇒ 产品的 JOIN 全断 ⇒ 所以本仓只能走 external 这条路。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT, "
                 "chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)")
    conn.execute(EXTERNAL_DDL)
    conn.execute("INSERT INTO chunks(id,paper_id,text) VALUES(1,'pX','hello world')")
    conn.execute("INSERT INTO chunks_fts(rowid,text) VALUES(1,?)", ("hello world",))
    conn.commit()
    row = conn.execute("SELECT paper_id FROM chunks_fts LIMIT 1").fetchone()
    conn.close()
    assert row == ("pX",), "external content 下取不到 paper_id ⇒ 查询面会断"


# ────────── D4/D5 写入 ──────────

@pytest.mark.parametrize("shape", ["regular", "external"])
def test_D4_写入助手两种形状都写对(tmp_path, shape):
    """同一份文本，两种形状下写进去都要能搜到、paper_id 要对。"""
    path = _建库(tmp_path / ("w_%s.db" % shape), shape, [])
    conn = sqlite3.connect(path)
    conn.execute("INSERT OR IGNORE INTO papers(id,title) VALUES('pZ','pZ')")
    cur = conn.execute(
        "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES('pZ',0,?,?,?)",
        ("attention transformer body", "1 Intro", 10))
    cid = cur.lastrowid
    fts_insert_chunk(conn, cid, "attention transformer body", "pZ")
    conn.commit()
    n = conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                     ('"attention"',)).fetchone()[0]
    pid = conn.execute("SELECT paper_id FROM chunks_fts WHERE chunks_fts MATCH ?",
                       ('"attention"',)).fetchone()
    rid = conn.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?",
                       ('"attention"',)).fetchone()
    conn.close()
    assert n == 1, "%s 形状下写入后搜不到" % shape
    assert pid == ("pZ",), "%s 形状下 paper_id 不对：%r" % (shape, pid)
    assert rid == (cid,), "%s 形状下 rowid != chunk_id" % shape


def test_D5_外部形状下中文能搜(tmp_path):
    """写入的必须是**分段文本** ⇒ 中文查询才命中。

    ⚖ 这是 external content 唯一的「技术前提」：
    索引按分段文本建 ⇒ 查询侧也按分段文本查 ⇒ 字字连续才算命中。
    """
    path = _建库(tmp_path / "zh.db", "external", [])
    conn = sqlite3.connect(path)
    conn.execute("INSERT OR IGNORE INTO papers(id,title) VALUES('pZ','pZ')")
    cur = conn.execute(
        "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES('pZ',0,?,?,?)",
        ("扩散模型在多步采样中表现更稳", "1 Intro", 10))
    fts_insert_chunk(conn, cur.lastrowid, "扩散模型在多步采样中表现更稳", "pZ")
    conn.commit()
    expr = '"%s"' % " ".join("扩散模型")
    n = conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                     (expr,)).fetchone()[0]
    conn.close()
    Path(path).unlink(missing_ok=True)
    assert n == 1, "中文搜不到 ⇒ 写入的不是分段文本（口径错了）"


def test_D5b_写入路径8处全走助手():
    """8 个写入路径**必须全走 `fts_insert_chunk`**。

    ⚖⚠ 半改 = 一张表里混着两种形状的行 ⇒ 取回的是**别的块**
    ⇒ 「精确命中」标签挂错 ⇒ 比慢严重得多。
    """
    for rel in WRITE_PATHS:
        src = (_ROOT / rel).read_text(encoding="utf-8")
        assert "fts_insert_chunk(" in src, "%s 没走 fts_insert_chunk" % rel
        裸 = re.findall(r"INSERT\s+INTO\s+chunks_fts\b", src, re.IGNORECASE)
        assert not 裸, "%s 还有裸的 INSERT INTO chunks_fts：%r" % (rel, 裸)


# ────────── D6 删除顺序是承重结构 ──────────

def test_D6_先删索引再删内容_删得干净(tmp_path):
    """正序：先删 FTS 索引、再删 `chunks` ⇒ 命中归零、无残骸。"""
    path = _建库(tmp_path / "del.db", "external", _样本行(3))
    conn = sqlite3.connect(path)
    fts_delete_paper(conn, "pA")
    conn.execute("DELETE FROM chunks WHERE paper_id=?", ("pA",))
    conn.commit()
    n = conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                     ('"body"',)).fetchone()[0]
    ghost = conn.execute(
        "SELECT COUNT(*) FROM chunks_fts f LEFT JOIN chunks c ON c.id=f.rowid "
        "WHERE c.id IS NULL").fetchone()[0]
    conn.close()
    Path(path).unlink(missing_ok=True)
    assert n == 0, "删完还有命中 ⇒ 索引项没删干净"
    assert ghost == 0, "留下 %d 条索引残骸" % ghost


def test_D6b_反序的代价是索引残骸():
    """反序（先删内容再删索引）⇒ **留下残骸**：MATCH 命中数虚高。

    ⚖⚠ **不是立刻崩** —— 是「命中数虚高、JOIN 后 0 行」
    ⇒ 噪音门控 `_count_fts` 把残骸一起数 ⇒ 真块可能被顶过阈值而整条被丢
    （`db/indexer/incremental.py` 的注释记着同一个病）。
    ⛔ 而 `'delete'` 命令形式在内容已删时直接 `database disk image is malformed`。
    ⇒ 所以**顺序是承重结构**，不是风格问题。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT, "
                 "chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)")
    conn.execute(EXTERNAL_DDL)
    conn.execute("INSERT INTO chunks(id,paper_id,text) VALUES(2,'pA','beta body')")
    conn.execute("INSERT INTO chunks_fts(rowid,text) VALUES(2,?)", ("beta body",))
    conn.commit()
    # 反序：内容先没了
    conn.execute("DELETE FROM chunks WHERE id=2")
    conn.commit()
    conn.execute("DELETE FROM chunks_fts WHERE paper_id=?", ("pA",))
    conn.commit()
    命中 = conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                       ('"beta"',)).fetchone()[0]
    真命中 = conn.execute(
        "SELECT COUNT(*) FROM chunks_fts f JOIN chunks c ON c.id=f.rowid "
        "WHERE chunks_fts MATCH ?", ('"beta"',)).fetchone()[0]
    conn.close()
    assert 命中 > 真命中, (
        "反序没有留下残骸（命中 %d / 真命中 %d）⇒ 这条判据的尺子不对，"
        "或者 FTS 的行为变了 ⇒ 得重新量" % (命中, 真命中))


def test_D7_静态守卫_删chunks前必须先删索引():
    """每个**写 FTS 行**的文件里，`DELETE FROM chunks` 之前必须有 FTS 的删除。

    ⚖⚠ 顺序反了 ⇒ 索引残骸 ⇒ 命中数虚高、噪音门控被污染。
    ⇒ 这条是**静态**判据：它盯的是「以后有人再写一条新的删除路径」，
    而不只是「现在这几处是对的」。
    """
    问题 = []
    for rel in WRITE_PATHS:
        src = 代码正文((_ROOT / rel).read_text(encoding="utf-8"))
        if not _WRITE_FTS.search(src):
            continue
        位置 = [m.start() for m in _DEL_CHUNKS.finditer(src)]
        删fts = [m.start() for m in _DEL_FTS.finditer(src)]
        for p in 位置:
            之前 = [q for q in 删fts if q < p]
            if not 之前:
                行 = src[:p].count("\n") + 1
                问题.append("%s:%d 删 chunks 之前没有删索引" % (rel, 行))
    assert not 问题, "删 chunks 前必须先删 FTS 索引：\n  " + "\n  ".join(问题)


# ────────── D8 命中词 ──────────

def test_D8_逐短语探针与highlight路径等价(tmp_path):
    """产品现在走「逐短语探针」⇒ 它必须与旧的 `highlight()` 路径**在这份夹具上**等价。

    ⚖ 尺子住在产品之外：这里**不用**产品的 `_hit_terms_from_phrases`，
    而是自己按「FTS 说命中了哪些短语」算一遍，再与 `_hit_terms(highlight())`
    的结果**逐条比对**（比较**小写归一**后的集合：两边的大小写来源不同 ——
    一边是原文的大小写、一边是查询的大小写）。

    ## ⚠⚠ 本条在**真库**上并不成立 —— 差在哪、为什么新那条更对

    ⚖ 2026-10-20 **服务器实测**（zju-53，真库副本，540 条采样块）：
    两条路**有 2.2%（12/540）**不一致，**只差在词的拼写形态**：

        旧路（highlight，取自**索引里那份文本**）：'attention-mechanism'
        新路（探针，取自**原文**）              ：'attention mechanism'

    ⚖ **根因**：索引里那份文本是**入库当时**的 `cjk_segment` 分的段
    ⇒ 而现在的 `cjk_segment`（或原文本本身）里那个位置是空格/连字符的另一种写法
    ⇒ 探针在新分段文本里找不到那个**查询写法**的短语 ⇒ 退回「查询里的写法」。

    ⚖⚖ **哪条路对？新那条** ⇒ 界面上给用户看的是 `chunks.text`（**原文**），
    而旧路给的是**索引副本**的拼写 ⇒ 那个拼写**可能根本不出现在用户看到的段落里**。
    ⇒ 新路取的是**用户看得见的那份原文**里的写法 ⇒ 与界面一致。

    ⇒ 所以本条断言的是「**算法口径**一致」（夹具上的文本分段是最新的 ⇒ 逐位相同），
    而真库上那 2.2% 是**另一个来源的差异**（历史分段漂移），已记在账本 ㉓。
    """
    from app.backend.library import _hit_terms, _expr_phrases
    rows = [
        ("pA", "1 Intro", "attention transformer body alpha"),
        ("pA", "2 Method", "Attention Transformer mechanisms are widely studied"),
        ("pB", "1 Intro", "diffusion model body beta"),
        ("pC", "1 Intro", "扩散模型在多步采样中表现更稳"),
    ]
    path = _建库(tmp_path / "terms.db", "regular", rows)
    conn = sqlite3.connect(path)
    for expr in ('"attention"', '"attention transformer"',
                 '"注 意 力" OR "attention"', '"扩散 模 型"',
                 '"body" OR "beta"'):
        探针 = _expr_phrases(expr)
        assert 探针, "表达式抽不出短语：%r" % expr
        rids = [int(r[0]) for r in conn.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?", (expr,))]
        if not rids:
            continue
        marks = ",".join("?" * len(rids))
        老 = {}
        for row in conn.execute(
                "SELECT rowid, highlight(chunks_fts,0,char(1),char(2)) "
                "FROM chunks_fts WHERE chunks_fts MATCH ? AND rowid IN (%s)" % marks,
                [expr] + rids):
            老[int(row[0])] = _hit_terms(row[1] or "")
        新 = {}
        for pe in 探针:
            for (rid,) in conn.execute(
                    "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? "
                    "AND rowid IN (%s)" % marks, [pe] + rids):
                新.setdefault(int(rid), []).append(pe)
        for rid in rids:
            老词 = {t.lower() for t in 老.get(rid, [])}
            新词 = set()
            for pe in 新.get(rid, []):
                inner = re.findall(r'"([^"]*)"', pe)
                新词.add((inner[0] if inner else pe).lower())
            assert 老词 == 新词, (
                "表达式 %r rowid %d：highlight 路径得 %r，逐短语探针得 %r"
                % (expr, rid, sorted(老词), sorted(新词)))
    conn.close()


def test_D8b_外部形状下命中词不为空():
    """external content 下命中词**不许静默变空**。

    ⚖ 旧路径（`highlight()`）在 external 下会给出**错位的碎片**
    （实测中文查询 12 条 → 40 条垃圾）⇒ 换成逐短语探针后必须**有词**。
    """
    from app.backend.library import _hit_terms_from_phrases
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT, "
                 "chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)")
    conn.execute(EXTERNAL_DDL)
    原文 = "attention transformer body alpha"
    conn.execute("INSERT INTO chunks(id,paper_id,text) VALUES(1,'pA',?)", (原文,))
    conn.execute("INSERT INTO chunks_fts(rowid,text) VALUES(1,?)",
                 (cjk_segment(原文),))
    conn.commit()
    命中 = [r[0] for r in conn.execute(
        "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?", ('"attention"',))]
    conn.close()
    词 = _hit_terms_from_phrases(['"attention"'], 原文)
    assert 命中, "中文/英文都搜不到 ⇒ 索引口径不对"
    assert 词, "命中词为空 ⇒ 命中词这条信息在界面上消失了"


def test_D8c_产品路径在外部形状下给出正确命中词(tmp_path):
    """★ 走**产品那条路**（`_hit_payloads`）⇒ 命中词必须**有词且正确**。

    ## 为什么必须单独钉一条

    ⚠⚠ D8 只比「探针 vs `highlight()`」两条**算法** ⇒
    若产品**根本没用探针**（退回 `highlight()`），D8 **照样绿**
    ⇒ **它抓不到那个回归**。
    ⇒ 这条直接跑产品的函数，且**建的是 external content 形状的库**
    ⇒ 退回 `highlight()` 时命中词会变成**错位碎片**或**空**
    ⇒ 这条当场变红。

    ⚖ 尺子住在产品之外：期望值由本文件自己算（短语出现在正文里）。
    """
    from app.backend.library import _hit_payloads
    原文 = "attention transformer body alpha"
    path = _建库(tmp_path / "prod.db", "external", [])
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT OR IGNORE INTO papers(id,title) VALUES('pA','pA')")
    cur = conn.execute(
        "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES('pA',0,?,?,?)",
        (原文, "1 Intro", 10))
    cid = cur.lastrowid
    fts_insert_chunk(conn, cid, 原文, "pA")
    conn.commit()
    rows = conn.execute(
        "SELECT 'pA' AS id, ? AS hit_chunk_id, ? AS hit_rowid, "
        "'1 Intro' AS hit_section, 0 AS hit_seq, 0.0 AS best_rank, 1 AS n_hits",
        (cid, cid)).fetchall()
    out = _hit_payloads(conn, '"attention"', rows)
    conn.close()
    词 = (out.get("pA") or {}).get("terms") or []
    assert 词, "产品路径在 external 形状下没给出命中词 ⇒ 退回了 highlight()（偏移错位）"
    assert "attention" in [w.lower() for w in 词], (
        "命中词不对：%r（期望含 attention）" % (词,))


def test_D8d_探针只问给定的候选rowid(tmp_path):
    """`fts_probe_phrases` 必须**只**在给定的 rowid 里找命中。

    ⚖ 它的入参 `rowids` 是**候选集**（产品那边只关心这几十行）⇒
    探针越过候选集去扫全表 = 每条短语都全索引扫一遍
    ⇒ 命中集合也**不属于**这个候选集。
    """
    from db.fts_shape import fts_probe_phrases
    rows = [
        ("pA", "1 Intro", "attention transformer body alpha"),
        ("pB", "1 Intro", "attention other body beta"),
    ]
    path = _建库(tmp_path / "p.db", "external", rows)
    conn = sqlite3.connect(path)
    out = fts_probe_phrases(conn, ['"attention"'], [1])
    conn.close()
    Path(path).unlink(missing_ok=True)
    assert out == {1: ['"attention"']}, (
        "探针越出了候选集：%r（rowid=2 不在候选里，不该出现）" % (out,))


# ────────── D9 门控：普通形状走老路 ──────────

def test_D9_普通形状不被当成external():
    """形状以 **DDL** 为准，不以 `user_version` 为准。

    ⚖ `user_version` 是**迁移脚本的账本**，形状是 **schema 的事实**；
    两者对不上时用 user_version 就会走错分支 ⇒ 写在老库上直接崩。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT, "
                 "chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)")
    conn.execute(REGULAR_DDL)
    assert fts_shape(conn) == "regular"
    conn.close()


def test_D9e_账本是2但形状还是普通_不许当成external():
    """⚠ `user_version = 2` **不等于**「这个库是 external 形状」。

    ⚖⚖ 为什么要单列一条：`user_version` 是**迁移脚本写的账本**，
    而形状是 **schema 的事实**。两者一旦对不上（有人手工建过库、
    迁移中断、或者从别处拷来一个库），拿 `user_version` 当开关
    ⇒ 写在普通形状的库上直接 `no such column: chunk_id` 崩在写入路径上。

    ⚖ 判据的期望值由本文件自己定：**DDL 是普通形状 ⇒ 就该判普通**，
    哪怕账本写着 2。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT, "
                 "chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)")
    conn.execute(REGULAR_DDL)
    conn.execute("PRAGMA user_version = %d" % EXTERNAL_CONTENT_VERSION)
    判 = fts_shape(conn)
    conn.close()
    assert 判 == "regular", (
        "账本是 %d，但 DDL 是普通形状 ⇒ 形状必须按 DDL 判（判成了 %r）"
        % (EXTERNAL_CONTENT_VERSION, 判))


def test_D9b_索引到的id集合两种形状都能取():
    """`fts_indexed_ids` 按形状取列（external 没有 `chunk_id` 列）。"""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, text TEXT, "
                 "chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)")
    conn.execute(REGULAR_DDL)
    conn.execute("INSERT INTO chunks(id,paper_id,text) VALUES(7,'pA','hello')")
    conn.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES(?,?,?)",
                 ("hello", 7, "pA"))
    conn.commit()
    assert fts_indexed_ids(conn) == {7}
    conn.close()


# ────────── D9c/D9d 孤儿/幽灵两个守卫在 external 形状下**不许恒绿** ──────────

def test_D9c_外部形状下孤儿与幽灵都数得出来(tmp_path):
    """★ 两个守卫（`fts_orphan_count` / `fts_ghost_count`）在 external 形状下
    **必须真的能数出东西**。

    ## 为什么单列一条

    ⚠⚠⚠ 2026-10-20 实测踩到：external content 形状下
    `SELECT rowid FROM chunks_fts` 返回的是**内容表**的 rowid
    ⇒ 拿它算孤儿/幽灵 ⇒ **两个守卫双双恒返回 0**（恒绿摆设）。
    ⚖ 而它们恰恰是「索引漏了块 / 索引有残骸」的唯一守门人 ——
    恒绿 = 没人守门。

    ⚖ 索引自己的账本是 **`chunks_fts_docsize`**（FTS5 恒为每个被索引的
    文档建一行）⇒ 期望值由本文件自己算：挖掉 1 条索引 ⇒ 孤儿 1；
    删掉 1 行内容（不删索引）⇒ 幽灵 1。
    """
    from db import fts_ghost_count, fts_orphan_count
    path = _建库(tmp_path / "g.db", "external", _样本行(3))
    conn = sqlite3.connect(path)
    删内容前_孤儿 = fts_orphan_count(conn)
    删内容前_幽灵 = fts_ghost_count(conn)
    # ① 删掉 1 行**内容**（不删索引）⇒ 索引留下 1 条残骸
    conn.execute("DELETE FROM chunks WHERE paper_id='pB'")
    conn.commit()
    幽灵 = fts_ghost_count(conn)
    # ② 挖掉 1 条**索引**（内容还在）⇒ 1 个块漏索引
    conn.execute("DELETE FROM chunks_fts WHERE rowid=1")
    conn.commit()
    孤儿 = fts_orphan_count(conn)
    conn.close()
    Path(path).unlink(missing_ok=True)
    assert 删内容前_孤儿 == 0 and 删内容前_幽灵 == 0, (
        "干净的库就不该有孤儿/幽灵：孤儿 %d、幽灵 %d ⇒ 守卫的尺子不对"
        % (删内容前_孤儿, 删内容前_幽灵))
    assert 幽灵 == 1, (
        "删掉内容行后索引留下了 1 条残骸，但守卫数出 %d 条 ⇒ "
        "它数的是**内容表**不是索引 ⇒ 恒绿摆设" % 幽灵)
    assert 孤儿 == 1, (
        "挖掉 1 条索引后有 1 个块漏索引，但守卫数出 %d 个 ⇒ "
        "它数的是**内容表**不是索引 ⇒ 恒绿摆设" % 孤儿)


def test_D9d_索引条目数与内容行数不是一回事(tmp_path):
    """`fts_index_count` 数的是**索引条目**，不是内容表的行数。

    ⚖⚖ 为什么要钉这一条：external content 形状下
    `COUNT(*) FROM chunks_fts` = **内容表行数**（实测删掉一行内容 3→2，
    而索引条目还在）⇒ 凡是拿它当「索引大小」的地方，
    判据会**恒绿**（自检里 `fts == total` 恒成立 ⇒ 「不一致」永不响）。
    """
    from db.fts_shape import fts_index_count
    path = _建库(tmp_path / "c.db", "external", _样本行(3))
    conn = sqlite3.connect(path)
    内容行 = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    索引条 = fts_index_count(conn)
    conn.execute("DELETE FROM chunks WHERE paper_id='pB'")
    conn.commit()
    内容行后 = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    索引条后 = fts_index_count(conn)
    COUNT后 = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
    conn.close()
    Path(path).unlink(missing_ok=True)
    assert 索引条 == 3, "3 块 ⇒ 索引里就该有 3 条，实测 %d" % 索引条
    assert 内容行后 == 2, "删掉 pB 的块后内容表该剩 2 行，实测 %d" % 内容行后
    assert 索引条后 == 3, (
        "索引条目没被删（内容删了，索引条目还在）⇒ 实测 %d" % 索引条后)
    assert COUNT后 == 2, (
        "COUNT(*) FROM chunks_fts 在 external 形状下数的是内容表 ⇒ 实测 %d"
        % COUNT后)
    assert 索引条后 != COUNT后, (
        "这两个数居然一样 ⇒ 那就分不出「索引条目」与「内容行」⇒ "
        "本条判据的尺子不对（SQLite 行为变了？）")


def test_D10c_VACUUM不许报没拿到的页大小(tmp_path):
    """`--vacuum` 报出来的页大小，必须等于**事后读出来**的那个。

    ## 为什么要有这条

    ⚠⚠⚠ 2026-10-20 **服务器实测**（zju-53，真库副本 6.09 GiB）：
    `PRAGMA page_size = 16384` + `VACUUM` 之后**读出来仍是 8192**
    ⇒ **WAL 模式下 SQLite 不允许改页大小**
    ⇒ 而脚本原来那句 `page_size=%d`（把**期望值**当成**实测值**打印）是**假账**。

    ⚖ 判据的尺子：**输出里报的** vs **事后读出来的** ⇒ 两者必须一致。
    ⚖ 装置用 **WAL 模式**的库（默认 `delete` 模式能改页大小 ⇒ 复现不出这个病）。
    """
    import sqlite3 as _s3

    script = _ROOT / "scripts" / "papers" / "align_fts_rowids.py"
    path = _建库(tmp_path / "vac.db", "regular", _样本行(3))
    conn = _s3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")          # ⚠ 复现 WAL 模式
    conn.execute("PRAGMA page_size = 8192")
    conn.commit()
    conn.close()

    r = subprocess.run([sys.executable, str(script), "--db", path,
                        "--external-content", "--vacuum", "--no-backup"],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, "迁移失败：\n%s\n%s" % (r.stdout[-2000:], r.stderr[-2000:])
    m = re.search(r"页大小\s+(\d+)\s+→\s+(\d+)", r.stdout)
    assert m, "输出里没有「页大小 X → Y」这一行 ⇒ 脚本没如实报告：\n%s" % r.stdout[-1500:]
    报的 = int(m.group(2))
    conn = _s3.connect(path)
    实际 = int(conn.execute("PRAGMA page_size").fetchone()[0])
    conn.close()
    Path(path).unlink(missing_ok=True)
    assert 报的 == 实际, (
        "脚本说页大小是 %d，实际是 %d ⇒ **报的是期望值不是实测值**（假账）"
        % (报的, 实际))


# ────────── D10 迁移 ──────────

def test_D10_迁移脚本带external_content开关():
    """迁移脚本必须支持 `--external-content`（对齐 + 换形状一趟做完）。

    ⚖ 用户只肯停一次后端 ⇒ **一次命令**要同时做完
    「对齐 + 换 external content」。
    """
    src = (_ROOT / "scripts" / "papers" / "align_fts_rowids.py").read_text(encoding="utf-8")
    assert "--external-content" in src, "迁移脚本没有 --external-content 开关"
    assert "--vacuum" in src, "迁移脚本没有 --vacuum 开关（一次维护窗口要一起做）"
    assert str(EXTERNAL_CONTENT_VERSION) in src, "迁移脚本没写 user_version=2"


def test_D10b_迁移后对齐率100且命中集合不变(tmp_path):
    """迁移：对齐率 100% / 命中集合逐条一致 / 文本指纹一致 / user_version=2。"""
    script = _ROOT / "scripts" / "papers" / "align_fts_rowids.py"
    rows = [
        ("pA", "1 Intro", "attention transformer body alpha"),
        ("pA", "2 Method", "diffusion model body beta"),
        ("pB", "1 Intro", "扩散模型在多步采样中表现更稳"),
    ]
    # ⚠ 夹具**先建空库**再自己插 —— 否则 chunks 会有两遍（行数对不上）
    path = _建库(tmp_path / "mig.db", "regular", [])
    # 故意造出「不对齐」：普通形状下不给 rowid
    conn = sqlite3.connect(path)
    for pid, sec, text in rows:
        cur = conn.execute(
            "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES(?,0,?,?,?)",
            (pid, text, sec, len(text) // 4))
        conn.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES(?,?,?)",
                     (cjk_segment(text), cur.lastrowid, pid))
    conn.commit()
    迁移前 = {q: {r[0] for r in conn.execute(
        "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ?", (q,))}
        for q in ('"attention"', '"beta"', '"扩 散 模 型"')}
    conn.close()

    r = subprocess.run([sys.executable, str(script), "--db", path,
                        "--external-content", "--no-backup"],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, "迁移失败：\n%s\n%s" % (r.stdout[-2000:], r.stderr[-2000:])

    conn = sqlite3.connect(path)
    assert fts_shape(conn) == "external", "迁移后不是 external content 形状"
    uv = conn.execute("PRAGMA user_version").fetchone()[0]
    assert uv == EXTERNAL_CONTENT_VERSION, "user_version = %r，应为 %d" % (
        uv, EXTERNAL_CONTENT_VERSION)
    不对齐 = conn.execute(
        "SELECT COUNT(*) FROM chunks_fts f JOIN chunks c ON c.id=f.rowid "
        "WHERE f.rowid <> c.id").fetchone()[0]
    assert 不对齐 == 0, "还有 %d 行 rowid != chunk_id" % 不对齐
    迁移后 = {q: {r[0] for r in conn.execute(
        "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?", (q,))}
        for q in ('"attention"', '"beta"', '"扩 散 模 型"')}
    conn.close()
    for q in 迁移前:
        assert 迁移后[q] == 迁移前[q], "查询 %r 的命中集合变了" % q


# ────────── D11 空索引时删索引项不许崩 ──────────

def _建空索引库(path):
    """建一个 **external 形状、但 FTS 索引一条都没有** 的库。

    ⚖⚠ **这就是本轮真实故障的现场**（`tests/db/test_arxiv_vector_loss_marker.py`
    的夹具就是这样：`db.connect()` 建库 ⇒ 建出 external 形状的 FTS 表，
    但它只往 `chunks` 和 `embeddings` 写 ⇒ **索引从头到尾是空的**）。
    """
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("""CREATE TABLE chunks(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        paper_id TEXT, seq INTEGER, text TEXT NOT NULL, section TEXT, tokens INTEGER,
        chunk_id INTEGER GENERATED ALWAYS AS (id) VIRTUAL)""")
    conn.execute(EXTERNAL_DDL)
    conn.execute("INSERT INTO papers(id,title) VALUES('pC','pC')")
    cur = conn.execute(
        "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES('pC',0,?,?,?)",
        ("半截正文 orphan body", "1 Intro", 6))
    conn.commit()
    cid = cur.lastrowid
    conn.close()
    return str(path), cid


def test_D11_空索引时删索引项不许崩(tmp_path):
    """⚠⚠ **本条是 2026-10-20 补的**：本轮实打实踩到的那 5 条红。

    ## 现象

    `db/arxiv_source.py::_replace_chunks` 调 `fts_delete_paper()` 删索引，
    而这个库里 **FTS 索引是空的**（`chunks` 里有行、索引里一条都没有）
    ⇒ `DELETE FROM chunks_fts WHERE rowid=?` 直接抛
    `sqlite3.DatabaseError: database disk image is malformed`
    ⇒ **整篇论文的重切块当场失败**。

    ## ⚖⚠ 故障条件是**充要**的（实测 24 组矩阵，`.runtime/probe_fts_ext_delete.py`）

        索引非空 + 目标不在索引   ⇒ ✅ 成功（无害的 no-op）
        索引非空 + 目标在索引     ⇒ ✅ 成功
        **索引为空 + 内容表有该行** ⇒ ❌ `database disk image is malformed`
        索引为空 + 内容表无该行   ⇒ ✅ 成功

    ⇒ 炸的**不是**「这条没进索引」，而是「**索引整个是空的，而内容表里
    恰好有这一行**」⇒ 只测「非空索引 + 缺一条」**测不到**这个坑
    （本条判据的第一版就栽在这儿：它恒绿，撤掉修复照样全过）。

    ## 判据

    空索引 + 内容表有行 ⇒ `fts_delete_paper()` **不许抛**，且
    随后 `DELETE FROM chunks` 也要能成功（顺序是承重结构）。
    """
    path, _ = _建空索引库(tmp_path / "d11.db")
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM chunks_fts_docsize").fetchone()[0] == 0, \
        "夹具前提错了：索引不是空的"
    # ⛔ 修前这一句直接抛 `database disk image is malformed`
    fts_delete_paper(conn, "pC")
    conn.execute("DELETE FROM chunks WHERE paper_id=?", ("pC",))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id='pC'"
                        ).fetchone()[0] == 0
    conn.close()
    Path(path).unlink(missing_ok=True)


def test_D11b_混合场景下在索引里的那条必须真的删掉(tmp_path):
    """⚠ 只测「不崩」不够 —— 会退化成「怕崩就整篇跳过」。

    ⇒ 同一篇里：一条在索引里、一条不在 ⇒ 删完**在索引里的那条必须没命中**。
    """
    path = _建库(tmp_path / "d11b.db", "external", _样本行(3))
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO papers(id,title) VALUES('pD','pD')")
    cur = conn.execute(
        "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES('pD',0,?,?,?)",
        ("会进索引的那条 body gamma", "1 Intro", 6))
    进索引id = cur.lastrowid
    fts_insert_chunk(conn, 进索引id, "会进索引的那条 body gamma", "pD")
    conn.execute(
        "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES('pD',1,?,?,?)",
        ("不进索引的那条 body delta", "1 Intro", 6))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM chunks_fts_docsize WHERE id=?",
                        (进索引id,)).fetchone()[0] == 1

    fts_delete_paper(conn, "pD")
    conn.execute("DELETE FROM chunks WHERE paper_id=?", ("pD",))
    conn.commit()
    残 = conn.execute("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
                       ('"gamma"',)).fetchone()[0]
    幽灵 = conn.execute(
        "SELECT COUNT(*) FROM chunks_fts f LEFT JOIN chunks c ON c.id=f.rowid "
        "WHERE c.id IS NULL").fetchone()[0]
    conn.close()
    Path(path).unlink(missing_ok=True)
    assert 残 == 0, "在索引里的那条没删干净（还有 %d 条命中）" % 残
    assert 幽灵 == 0, "留下 %d 条索引残骸" % 幽灵


def test_D11c_按块删也一样不许崩(tmp_path):
    """`fts_delete_chunks()` 与 `fts_delete_paper()` 是同一条路 ⇒ 同样的坑。"""
    path, cid = _建空索引库(tmp_path / "d11c.db")
    conn = sqlite3.connect(path)
    from db.fts_shape import fts_delete_chunks
    fts_delete_chunks(conn, [cid])                # ⛔ 修前抛 malformed
    conn.execute("DELETE FROM chunks WHERE paper_id=?", ("pC",))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id='pC'"
                        ).fetchone()[0] == 0
    conn.close()
    Path(path).unlink(missing_ok=True)


def test_D10d_WAL模式下也要真把页大小改掉_且把journal模式还回去(tmp_path):
    """⚠⚠ **本条把「页大小改不改得动」从「报告口径」升级成「实际行为」**。

    ## 背景（2026-10-20 全部实测）

    - **WAL 模式**下 `PRAGMA page_size` 是**空动作** ⇒ 改不动
      （服务器收据 `page_experiment.wal_vacuum`：设 16384、VACUUM、读回 8192）。
    - **切 `DELETE` 模式**就能改 ⇒ 服务器收据 `page_experiment.delete_mode`：
      page_size **16384**、库 **4,493,934,592 B**（比 8192 档小 **468,566,016 B = −9.44%**）、
      且 journal_mode **已切回 wal**。
    - 延迟：两种页大小的 A/B **五条差异全部落在噪声底内**
      （同页大小连测 3 轮，轮内极差 14.4% ~ 22.6%）⇒ **测不出差别**。

    ⇒ 所以脚本**必须自己走 DELETE 那条路**，否则 `--vacuum` 在真库（WAL）上
    只是一个「回收空页」的动作，**9.44% 的空间白拿不到**。

    ## 判据（两条，都要）

    ① 跑完之后**读回来的** `page_size` == 16384（不是「报的是 16384」）
    ② `journal_mode` **回到 wal**（脚本不能把用户的库留在 DELETE 模式）
    """
    import sqlite3 as _s3

    script = _ROOT / "scripts" / "papers" / "align_fts_rowids.py"
    path = _建库(tmp_path / "pg.db", "regular", _样本行(3))
    conn = _s3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA page_size = 8192")
    conn.commit()
    conn.close()

    r = subprocess.run([sys.executable, str(script), "--db", path,
                        "--external-content", "--vacuum", "--no-backup"],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, "迁移失败：\n%s\n%s" % (r.stdout[-2000:], r.stderr[-2000:])
    conn = _s3.connect(path)
    实际页 = int(conn.execute("PRAGMA page_size").fetchone()[0])
    实际模式 = (conn.execute("PRAGMA journal_mode").fetchone()[0] or "").lower()
    conn.close()
    Path(path).unlink(missing_ok=True)
    assert 实际页 == 16384, (
        "跑完读回来的 page_size 是 %d（不是 16384）⇒ 脚本在 WAL 模式下"
        "**没真把页大小改掉**（`PRAGMA page_size` 在 WAL 下是空动作）"
        "⇒ 真库上的 9.44% 空间拿不到" % 实际页)
    assert 实际模式 == "wal", (
        "journal_mode 被留在了 `%s` ⇒ 脚本必须把模式还回去" % 实际模式)


def test_D10e_页大小没改成时必须报实测值_不许报目标值(tmp_path, capsys):
    """⚠⚠ **本条是给 D10c 保住牙齿的**（变异 M16 一度失效的原因）。

    ## 变异 M16 为什么掉过

    M16 = 「把报告里的**实测值**换成**目标值**」⇒ 期望 D10c 变红。
    ⚖⚠ 但脚本改成**真能改页大小**之后（2026-10-20）⇒
    **目标值与实测值恰好重合**（目标 16384、实测也是 16384）
    ⇒ 那个变异**不再是说谎** ⇒ 判据抓不到它
    ⇒ 实测那一轮变异台是 **17/18，M16 掉了**。

    ## 所以必须造一个「实测 ≠ 目标」的真场景

    SQLite 对**非法页大小**（非 2 的幂 / 越界）是**静默忽略**、不报错
    （实测：设 99999 / 1234 / 300，读回来都是原值 4096）
    ⇒ 把目标设成非法值 ⇒ **页大小真的没变**
    ⇒ 报告必须说「**没变**」，而不是说那个目标值。

    ⚖ 这条守住的是「**报出来的永远是实测值**」这条约定本身，
    而不只是「在顺利路径上报对了」。
    """
    import importlib.util
    import sqlite3 as _s3

    script = _ROOT / "scripts" / "papers" / "align_fts_rowids.py"
    spec = importlib.util.spec_from_file_location("_mig_under_test", str(script))
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    path = _建库(tmp_path / "pg2.db", "regular", _样本行(3))
    conn = _s3.connect(path)
    conn.execute("PRAGMA page_size = 8192")
    conn.commit()
    旧 = int(conn.execute("PRAGMA page_size").fetchone()[0])

    mig.VACUUM_PAGE_SIZE = 99999          # ⛔ 非法页大小 ⇒ SQLite 静默忽略
    mig._vacuum(conn)
    out = capsys.readouterr().out
    新 = int(conn.execute("PRAGMA page_size").fetchone()[0])
    conn.close()
    Path(path).unlink(missing_ok=True)

    m = re.search(r"页大小\s+(\d+)\s+→\s+(\d+)", out)
    assert m, "输出里没有「页大小 X → Y」这一行：\n%s" % out[-800:]
    报的 = int(m.group(2))
    assert 新 == 旧, "夹具前提错了：页大小被改成了 %d" % 新
    assert 报的 == 新, (
        "页大小实际是 %d，报告写的是 %d ⇒ 报的是**目标值**不是**实测值**（假账）"
        % (新, 报的))
