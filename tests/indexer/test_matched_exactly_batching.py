# -*- coding: utf-8 -*-
"""精确匹配标签的**批量化**：一次扫索引，别每条结果扫一次。

## 为什么要有这条

⚠ 2026-10-20 实测（真库 6.5 GB / 1,091,555 块 / `chunks_fts` **2.1 GB**）：

    chunks_fts 的 schema = fts5(text, chunk_id UNINDEXED, paper_id UNINDEXED)
    ⇒ chunk_id **没有索引** ⇒ `AND chunk_id=?` 只能当过滤器，
      过滤不掉任何 posting ⇒ **判一条 = 全索引扫一次**。

⚠⚠ 而标注循环（`indexer/search.py::retrieve`）原来**逐条**调
  `_matched_exactly(query, chunk_id)`：

    top_k=10   → 10 次 →  8.221 s
    top_k=48   → 96 次 → **18.850 s**   ← **生产形状**
      （`app/backend/chat.py` 的 `fetch_n = min(max(top_k*5, 48), 64)`，
        `RAG_TOP_K = 4` ⇒ `fetch_n = 48` ⇒ `retrieve(top_k=48)`）

  ⇒ 用户每问一句，**先等 19 秒**，再看到「精确命中 / ≈已放宽」的徽标。

⚖ 修法：一次 `AND chunk_id IN (...)` ⇒ **一次扫描** ⇒ 0.344 s（20 个 id）
  ⇒ 判定结果与逐条**逐条一致**（实测 True）。

## ⚠⚠ `rowid` 捷径：**前提已修好，但要有门控**（2026-10-20 第七轮）

⚖ 下面这段是**当时的结论，现在只作历史记录**：

    `chunks_fts` 的 rowid 与 chunk_id **不相等**：
        rowid != chunk_id 的行数：1,091,475（全库 1,091,555 行里几乎全不同）
        差值分布：-639（1,018,796 行）/ -636（27,401）/ -735（1,004）/ …
    ⇒ `WHERE rowid IN (...)` 实测 **20 个里只命中 7 个** ⇒ 静默漏判

⇒ **第七轮把前提修好了**：写入路径 8 处全部显式给 `rowid = chunk_id`，
存量库用 `scripts/papers/align_fts_rowids.py` 重建一次
⇒ 真库实测（96 个候选，`.runtime/probe_fts_rowid.py`）：

    AND chunk_id IN (96)（慢路）  0.392 s
    AND rowid   IN (96)（快路）  0.020 s   ⇒ **19.5×**
    逐条 AND chunk_id=? × 96      47.007 s  ⇒ **2330×**

⚖⚠ **快路有门控**：`PRAGMA user_version >= 1` 才开 ⇒ 未迁移的库 / 本文件的
夹具（user_version = 0）**走慢路** ⇒ 不会取回别的块。
⚖ 判据：`tests/indexer/test_fts_rowid_alignment.py`。

## 口径（尺子住在产品之外）

⚖ 本文件**不调用**产品的判定函数来算期望值：期望值由本文件自己的
  SQL 算（`SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ? AND chunk_id = ?`）。
⚖ 唯一借用产品的是**表达式构造器** `_fts_query` —— 因为本条要守的是
  「批量 vs 逐条」这件事，**不是**表达式本身；表达式另有判据守着。
  ⇒ 顺带能抓住「批量那条用了别的表达式」这类改坏。
"""
from __future__ import annotations

import contextlib
import re
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from indexer.search import PaperRetriever, _fts_query  # noqa: E402

#: 「精确判定」那种查询的形状：`... AND chunk_id ...`（逐条或 IN 列表都算）。
#:
#: ⚠⚠ 2026-10-20 补：**快路是 `AND rowid IN (...)`**（rowid 对齐后）
#:   ⇒ 只认 `AND chunk_id` 的话，**快路一开这里就数到 0 条**
#:   ⇒ 「只发一条查询」那条守卫会**瞎**（0 <= 1 恒成立）⇒ 必须两种都认。
#: ⚖ 判据：`tests/indexer/test_fts_rowid_alignment.py`（门控 + 快慢一致）。
_EXACT_SHAPE = re.compile(r"\bAND\s+(?:chunk_id|rowid)\b", re.IGNORECASE)

#: 扫 `chunks_fts` 索引的那种查询。
_SCAN_SHAPE = re.compile(r"chunks_fts\b.*\bMATCH\b", re.IGNORECASE)


# ────────── 尺子：自己算期望值 ──────────

def _逐条SQL判定(db_path: str, expr: str, ids) -> set:
    """**本文件自己的**判定：一个 id 一条 SQL，逐个查。

    ⛔ 不调产品的任何判定函数 ⇒ 尺子不自证。
    ⚠ 慢（每条一次全索引扫）—— 这正是被测对象原来的做法，
      这里故意照抄，好让「批量」与「逐条」能逐条对齐。
    """
    out = set()
    conn = sqlite3.connect(db_path)
    try:
        for cid in ids:
            row = conn.execute(
                "SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? AND chunk_id=?",
                (expr, cid)).fetchone()
            if row is not None:
                out.add(cid)
    finally:
        conn.close()
    return out


@contextlib.contextmanager
def _看SQL():
    """在旁边**看着**所有经 `sqlite3.connect` 打开的连接上发了什么 SQL。

    ⚖ 尺子住在产品之外：只挂 `set_trace_callback`，
      **不改写任何语句** ⇒ 量到的就是产品真的发了什么。
    """
    log = []
    real_connect = sqlite3.connect

    def patched(*a, **k):
        conn = real_connect(*a, **k)
        conn.set_trace_callback(log.append)
        return conn

    sqlite3.connect = patched
    try:
        yield log
    finally:
        sqlite3.connect = real_connect


def _数(log, pattern) -> int:
    return sum(1 for stmt in log if pattern.search(stmt or ""))


# ────────── 合成库 ──────────

def _建库(path, rows):
    """rows: [(paper_id, section, text)]"""
    from db import connect
    conn = connect(str(path))
    for pid, title, sec, text in rows:
        conn.execute("INSERT OR IGNORE INTO papers (id, title) VALUES (?,?)",
                     (pid, title))
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES (?,0,?,?,?)", (pid, text, sec, len(text) // 4))
        conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?,?,?)",
                     (text, cur.lastrowid, pid))
    conn.commit()
    conn.close()
    return str(path)


@pytest.fixture()
def small_db(tmp_path):
    """24 块，8 篇。

    ⚠⚠ **块的内容要能区分「词级 OR」与「整串短语」**（2026-10-20 补）：
      每篇 3 块分别只含「attention」「transformer」「两个都有」。
    ⇒ 查 "attention transformer" 时，
      `_fts_query`（`"attention" OR "transformer"`）与
      `_fts_query_phrase`（`"attention transformer"`）**命中集合不同**
      ⇒ 「批量那条用了别的表达式」这种改动在合成库上就**看得见**
      （⚠ 早先全用 "attention" 单个词时，两种表达式**逐字节相同**
      ⇒ 那条变异是**空操作**，判据抓不到也说明不了什么）。
    """
    rows = []
    for i in range(8):
        for j in range(3):
            tag = "gamma%02d%02d" % (i, j)
            if j == 0:
                text = "attention transformer %s body text number %d" % (tag, i * 3 + j)
            elif j == 1:
                text = "attention %s body text number %d" % (tag, i * 3 + j)
            else:
                text = "transformer %s body text number %d" % (tag, i * 3 + j)
            rows.append(("p%dv1" % i, "P%d" % i, "1 Introduction", text))
    return _建库(tmp_path / "small.db", rows)


def _候选id(db_path: str, every: int = 2) -> list:
    """**只取一部分** id 当候选。

    ⚠⚠ 2026-10-20 补（变异台抓到的漏洞）：早先这里取的是**全部** id
    ⇒ 判据看不见「多返回了不该返回的 id」（把 `AND chunk_id IN (...)`
    去掉、只按 MATCH 判，集合看起来一样）⇒ 那条变异抓不到。
    ⚖ 候选只给一半 ⇒ 多返回的部分**看得见**。
    """
    conn = sqlite3.connect(db_path)
    try:
        ids = [row[0] for row in conn.execute(
            "SELECT id FROM chunks ORDER BY id").fetchall()]
    finally:
        conn.close()
    return ids[::every]


# ────────── 1. 批量 vs 逐条：判定必须逐条一致 ──────────

def test_批量判定与逐条SQL判定一致(small_db):
    """★ 本轮的第一条判据：批量与逐条**逐条一致**。

    ⛔ 期望值由本文件自己的 SQL 算（`_逐条SQL判定`）⇒ 尺子不自证。
    ⚠ 查的是**两个词**（"attention transformer"）⇒ 词级 OR 与整串短语
      的命中集合不同 ⇒ 「表达式被换掉」这类改动在这里看得见。
    """
    r = PaperRetriever(db_path=small_db)
    ids = _候选id(small_db)
    expr = _fts_query("attention transformer")
    got = r._matched_exactly_bulk("attention transformer", ids)
    want = _逐条SQL判定(small_db, expr, ids)
    assert got == want, (
        "批量判定与逐条判定不一致：批量多判 %s / 漏判 %s"
        % (sorted(got - want)[:5], sorted(want - got)[:5]))


def test_批量判定只返回候选里的id(small_db):
    """★ 补上变异台抓到的那个漏洞：判定集**不许**超出候选。

    ⚠⚠ 早先这条判据的候选是**全部** id ⇒ 把 `AND chunk_id IN (...)`
      去掉（只按 MATCH 判）时，集合看起来一样 ⇒ 抓不到那条变异。
    ⚖ 候选只给一半 ⇒ 多返回的部分看得见。
    """
    r = PaperRetriever(db_path=small_db)
    ids = _候选id(small_db)
    got = r._matched_exactly_bulk("attention transformer", ids)
    assert got <= set(ids), (
        "判定集里有**候选之外**的 id：%s ⇒ 过滤条件没生效"
        % sorted(got - set(ids))[:5])


def test_批量判定不把没命中的算成命中(small_db):
    """库外 id 一律不在判定集里 ⇒ 不会被标成「精确命中」。"""
    r = PaperRetriever(db_path=small_db)
    ids = _候选id(small_db)
    got = r._matched_exactly_bulk("attention transformer", ids)
    ghost = max(ids) + 9999
    assert ghost not in got
    assert got <= set(ids), "判定集里有库外的 id"


def test_空候选列表不报错也不发查询(small_db):
    """没有要判的块 ⇒ 不该去扫索引（更不该报错）。"""
    r = PaperRetriever(db_path=small_db)
    with _看SQL() as log:
        got = r._matched_exactly_bulk("attention transformer", [])
    assert got == set()
    assert _数(log, _SCAN_SHAPE) == 0, "空候选也去扫索引了"


def test_库坏了不抛异常也不谎报精确(tmp_path):
    """⚠ 判不出来时**不许**谎报「精确命中」。

    这是 2026-10-02 已经修过一次的老病（`except: return True`）——
    批量化是新的接线点 ⇒ 同一条纪律要在**新**的口子上再钉一次。
    """
    bad = tmp_path / "no-fts.db"
    sqlite3.connect(bad).close()
    r = PaperRetriever(db_path=str(bad))
    got = r._matched_exactly_bulk("attention", [1, 2, 3])
    assert got == set(), "判不出来却报成精确命中 ⇒ 谎报高精度"
    assert r._fts_error, "查不了却没有留下痕迹（`_fts_error` 为空）"


# ────────── 2. 接线：标注循环必须走批量 ──────────

def test_精确判定只发一条查询(small_db):
    """★ 接线判据：一次 `retrieve()` 里，精确判定**只发一条** SQL。

    ⚠ 判据数的是**形状**（`AND chunk_id`），不数产品函数调用次数
      —— 数调用次数就得知道产品的方法名 ⇒ 那是让产品自报 ⇒ 尺子自证。
    """
    r = PaperRetriever(db_path=small_db)
    with _看SQL() as log:
        hits = r.retrieve("attention transformer", top_k=5)
    assert hits, "检索被打空了 ⇒ 下面的断言不作数"
    n = _数(log, _EXACT_SHAPE)
    assert n <= 1, (
        "一次检索发了 %d 条精确判定查询（每条结果一次 ⇒ 每次都全扫 2.1 GB 索引）"
        % n)


def test_索引扫描次数不随结果数增长(small_db):
    """★ 更稳的那条：扫描次数**不随 top_k 增长**。

    ⚖ 这条不依赖任何 SQL 形状 ⇒ 将来有人把查询改写成别的写法，
      它照样能抓住「又变回每条一次」。
    """
    r = PaperRetriever(db_path=small_db)
    with _看SQL() as log:
        r.retrieve("attention transformer", top_k=2)
    few = _数(log, _SCAN_SHAPE)
    with _看SQL() as log:
        r.retrieve("attention transformer", top_k=10)
    many = _数(log, _SCAN_SHAPE)
    assert many <= few + 1, (
        "结果数从 2 涨到 10，索引扫描次数却从 %d 涨到 %d ⇒ 又变回每条一次"
        % (few, many))


def test_检索结果非空且带标签(small_db):
    """⚠ 装置自证：没有结果就没有标签可判。"""
    r = PaperRetriever(db_path=small_db)
    hits = r.retrieve("attention transformer", top_k=5)
    assert hits
    for h in hits:
        assert h.get("match") in ("exact", "diffuse", "relaxed", "semantic"), \
            "结果没有 `match` 标签：%r" % (h.get("match"),)


# ────────── 3. 真库 ──────────

@pytest.fixture(scope="module")
def real_db(real_library_snapshot: Path):
    return str(real_library_snapshot)


@pytest.mark.real_library
def test_装置自证_跑的是真库(real_db: str):
    conn = sqlite3.connect("file:%s?mode=ro" % real_db, uri=True)
    try:
        n = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    finally:
        conn.close()
    assert n > 1_000_000, "块数不像真库（%d）⇒ 装置指错了库" % n


@pytest.mark.real_library
def test_真库上批量判定与逐条SQL一致(real_db: str):
    """真库上也要逐条一致 —— 合成库的 id 分布太干净。"""
    conn = sqlite3.connect("file:%s?mode=ro" % real_db, uri=True)
    try:
        ids = [row[0] for row in conn.execute(
            "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH ? "
            "ORDER BY rank LIMIT 12", (_fts_query("large language model"),)).fetchall()]
    finally:
        conn.close()
    assert ids, "真库上没召回到候选 ⇒ 前提失效"
    r = PaperRetriever(db_path=real_db)
    got = r._matched_exactly_bulk("large language model", ids)
    want = _逐条SQL判定(real_db, _fts_query("large language model"), ids)
    assert got == want, (
        "真库上批量判定与逐条判定不一致：多判 %s / 漏判 %s"
        % (sorted(got - want)[:5], sorted(want - got)[:5]))


@pytest.mark.real_library
def test_真库上标签与独立SQL一致(real_db: str):
    """★ 语义不变的那条：每条结果的 `match` 标签必须与独立 SQL 对得上。

    ⚖ 期望口径（**只用本文件自己的 SQL**）：
      块被精确表达式命中 ⇒ 标签 ∈ {exact, diffuse}
      块**没**被命中     ⇒ 标签 **必须**是 relaxed
    ⚖ 本条**不**去区分 exact 与 diffuse —— 那个门控（`_exact_match_facts`）
      不在本次改动的范围内，把它复述进判据只会让判据变脆。
    ⚠ 只在 FTS 腿上验：本机没有 ollama，向量腿召不回 ⇒
      「semantic」那一档无法在这里被触发（**未验**，不是「没问题」）。
    """
    r = PaperRetriever(db_path=real_db)
    hits = r.retrieve("large language model", top_k=10, use_vector=False)
    assert hits, "真库上检索打空了 ⇒ 前提失效"
    expr = _fts_query("large language model")
    want = _逐条SQL判定(real_db, expr, [h["chunk_id"] for h in hits])
    for h in hits:
        cid = h["chunk_id"]
        label = h.get("match")
        if cid in want:
            assert label in ("exact", "diffuse"), (
                "块 %d 被独立 SQL 判成精确命中，标签却是 %r" % (cid, label))
        else:
            assert label == "relaxed", (
                "块 %d 没被精确表达式命中，标签却是 %r（谎报精确命中）"
                % (cid, label))
