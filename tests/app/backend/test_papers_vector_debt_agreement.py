# -*- coding: utf-8 -*-
"""**两处说向量，数字必须一致** —— 库级欠账（④）与篇级徽章（①）不许分家。

## 为什么要有这条

⚠⚠ 同一个「向量缺口」在**两个地方**出现：
  · **④ 库级**：`/api/papers/debts` 的 `vector_gap`
    （`blocks` 缺向量的块数 · `papers` 有缺口的篇数）
  · **① 篇级**：卡片上的「还缺向量」徽章
    （每篇 `vector.state` = `ok`/`partial`/`none`/`empty`/`missing`）

⚖ 两者**必须**是同一件事的两种说法：
  · 库级说的「有缺口的篇数」 == 篇级里 `partial + none` 的篇数
  · 库级说的「缺向量的块数」 == 篇级里每篇 `missing` 之和

⚗ **为什么这条不能省**：本项目已经吃过多次「口径分家」的亏
（同一件事两个地方各算一遍，各说各的，而后端只改了其中一处
⇒ 界面自己跟自己打架 ⇒ 用户看到哪一半都像真的）。
⚖ 而这两个数**是两条独立的查询**（一条全库统计、一条按当页聚合）
⇒ 天生会漂 ⇒ 必须有一条判据钉住它们相等。

## ⚠⚠ 两条前提（不写清楚，这条判据会名不副实）

⚖ **前提一：列表端点必须覆盖全库。**
  篇级那个数来自 `/api/papers`（**分页**），库级那个数来自全库统计。
  ⇒ 真库 18,959 篇时，列表只给当页 ⇒ **两个数在真库上本就不可比**。
  ⚗ 这条判据锁的是「**实现口径一致**」，不是「同一集合上的数相等」；
  ⇒ 它只在**列表覆盖了全库**时才有意义（夹具 4 篇 < limit 50，成立）。
  ⇒ 判据 0 专门盯这个前提，破了它就明确报出来，而不是给出一个费解的失败。

⚖ **前提二：`embeddings.chunk_id` 必须是主键。**
  两处的算法**本来就不一样**：
    · 库级：`LEFT JOIN embeddings ... WHERE e.chunk_id IS NULL`（**按块**判缺）
    · 篇级：`COUNT(e.chunk_id)`（**按行**数向量）
  ⇒ 若同一个 `chunk_id` 能有多行（换 embedding 模型不重建库），
    篇级会把 `n_vec` 数大 ⇒ `n_missing` 偏小 ⇒ **两处真的会分家**。
  ✅ 生产的 `chunk_id INTEGER PRIMARY KEY`（`db/indexer/paper_schema.py`）
  ⇒ 结构上不可能重复 ⇒ 两条算法恒等。
  ⚗⇒ 判据 5 盯住这个前提（读**生产 DDL 源码**，不是查真库 ——
  测试里 `PAPERS_DB` 被重定向到沙箱，真库不可依赖）。
  ⇒ 若哪天有人把主键去掉（为了多模型共存），判据 5 会先红，
  提醒「两处算法都得改」，而不是等界面自己跟自己打架。

## 夹具为什么要跟生产同款

⚠ 夹具原先的 `embeddings` 表**没有主键** ⇒ 它允许重复 `chunk_id`
⇒ 那是在测一个**生产不可能发生**的场景（测错对象）。
⇒ 现在夹具直接用 `db/indexer/paper_schema.py` 的**生产同款 DDL**
（`papers` / `chunks` / `embeddings` 三张表），测的就是生产真实形状。

## 判据

0. **前提**：列表端点确实覆盖了全库（否则下面两条不可比）。
1. 篇数相等（库级 `vector_gap.papers` == 篇级 `partial + none` 的篇数）。
2. 块数相等（库级 `vector_gap.blocks` == 篇级每篇 `missing` 之和）。
3. 两处都带口径（`basis` / `what`）⇒ 谁都能复核。
4. ⛔ 「量不到」的两处要**一起**量不到（缺 `embeddings` 表时，
   库级报 `missing` + `None`，篇级也报 `missing` + `None`）
   —— ⛔ 不许一处说「缺 12 块」、另一处说「量不到」。
5. 结构性前提：生产 DDL 里 `embeddings.chunk_id` 是主键（见上面前提二）。
"""
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library  # noqa: E402

#: 生产同款 DDL（抄自 `db/indexer/paper_schema.py` 的论文库三张表）。
#: ⚠⚠ 必须与生产**一致** —— 夹具比生产宽松就是在测一个不存在的场景
#:   （`embeddings.chunk_id` 的 PRIMARY KEY 是前提二，见文件头）。
DDL = """
CREATE TABLE papers (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    abstract      TEXT,
    year          INTEGER,
    venue         TEXT,
    url           TEXT,
    pdf_path      TEXT,
    citation_count INTEGER DEFAULT 0,
    source        TEXT DEFAULT 'arxiv',
    added_at      TEXT DEFAULT (datetime('now')),
    meta_json     TEXT DEFAULT '{}'
);
CREATE TABLE chunks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id   TEXT REFERENCES papers(id) ON DELETE CASCADE,
    seq        INTEGER,
    text       TEXT NOT NULL,
    section    TEXT,
    tokens     INTEGER
);
CREATE TABLE embeddings (
    chunk_id   INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    dim        INTEGER NOT NULL,
    vector     BLOB NOT NULL,
    model      TEXT NOT NULL
);
"""

#: 每篇的块与「哪些块有向量」
#:   p1 三块都有向量 ⇒ ok
#:   p2 两块都没有   ⇒ none
#:   p3 四块只有一块有 ⇒ partial
#:   p4 没有块       ⇒ empty（**不**算有缺口）
CHUNKS = {
    "p1": 3,
    "p2": 2,
    "p3": 4,
    "p4": 0,
}
VECTORIZED = {"p1": 3, "p2": 0, "p3": 1, "p4": 0}

#: 库级口径下**有缺口**的篇数（partial + none；empty 不算）
EXPECTED_GAP_PAPERS = 2
#: 库级口径下缺向量的块数（p2 的 2 块 + p3 的 3 块）
EXPECTED_GAP_BLOCKS = 5


def _make_db(path, with_embeddings=True):
    c = sqlite3.connect(str(path))
    c.executescript(DDL)
    if not with_embeddings:
        c.execute("DROP TABLE embeddings")
    for i, pid in enumerate(sorted(CHUNKS)):
        c.execute(
            "INSERT INTO papers (id,title,abstract,year,venue,url,pdf_path,"
            "citation_count,source,added_at,meta_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (pid, "论文 %s" % pid, "摘要", 2025, "NeurIPS", "u", None,
             0, "arxiv", "2025-01-0%d 00:00:00" % (i + 1),
             json.dumps({"doi": "10.1/%s" % pid}, ensure_ascii=False)),
        )
        for seq in range(CHUNKS[pid]):
            cur = c.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens)"
                " VALUES (?,?,?,?,?)",
                (pid, seq, "a reasonably long chunk body for counting %d" % seq,
                 "1. Sec", 20),
            )
            if with_embeddings and seq < VECTORIZED[pid]:
                c.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                          (cur.lastrowid, 4, b"\x00" * 16, "bge-m3"))
    c.commit()
    c.close()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p)
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


@pytest.fixture()
def db_no_embeddings(tmp_path, monkeypatch):
    p = tmp_path / "noemb.db"
    _make_db(p, with_embeddings=False)
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


def _client(db_path):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    library.register_library_routes(app, db_path_override=str(db_path))
    return TestClient(app)


def _both(db_path):
    """一次拿两个端点的响应（**都走真路由**）。"""
    c = _client(db_path)
    r1 = c.get("/api/papers", params={"limit": 50})
    r2 = c.get("/api/papers/debts")
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    return r1.json(), r2.json()


def _states(papers):
    by_state = {}
    for p in papers:
        st = str((p.get("vector") or {}).get("state") or "")
        by_state[st] = by_state.get(st, 0) + 1
    return by_state


# ── 0. 前提：列表覆盖全库（否则下面两条不可比）─────────────────────
def test_前提_列表端点覆盖了全库(db):
    lst, debts = _both(db)
    papers = lst.get("papers") or []
    total = (debts.get("library") or {}).get("papers")
    assert len(papers) == total, (
        "列表端点只返回了 %d 篇，库里共 %s 篇 ⇒ 下面两条「两处相等」的判据"
        "不可比（分页时两个数本来就不该相等）" % (len(papers), total))


# ── 1. 篇数一致 ───────────────────────────────────────────────────
def test_库级与篇级说的缺向量篇数一致(db):
    lst, debts = _both(db)
    papers = lst.get("papers") or []
    gap = (debts.get("debts") or {}).get("vector_gap") or {}

    by_state = _states(papers)
    per_papers = by_state.get("partial", 0) + by_state.get("none", 0)

    # ⚠ 负控：夹具里 p4（没有正文块）必须真的走 empty 那条路，
    #   否则「empty 不算缺口」这件事根本没被测到，这条判据就是平凡通过。
    assert by_state.get("empty", 0) == 1, (
        "夹具里 p4 没有走 empty 那条路（状态分布 %s）⇒ 这条判据平凡通过了" % by_state)

    assert gap.get("papers") == per_papers, (
        "库级说 %s 篇有缺口，篇级算出来是 %s 篇（状态分布 %s）⇒ 两处口径分家了"
        % (gap.get("papers"), per_papers, by_state))
    assert gap.get("papers") == EXPECTED_GAP_PAPERS, (
        "库级说有缺口的篇数是 %s，夹具里应该是 %s"
        % (gap.get("papers"), EXPECTED_GAP_PAPERS))


# ── 2. 块数一致 ───────────────────────────────────────────────────
def test_库级与篇级说的缺向量块数一致(db):
    lst, debts = _both(db)
    papers = lst.get("papers") or []
    gap = (debts.get("debts") or {}).get("vector_gap") or {}
    per_blocks = sum(int((p.get("vector") or {}).get("missing") or 0) for p in papers)
    assert gap.get("blocks") == per_blocks, (
        "库级说缺 %s 块，篇级加起来是 %s 块 ⇒ 两处口径分家了"
        % (gap.get("blocks"), per_blocks))
    assert gap.get("blocks") == EXPECTED_GAP_BLOCKS, (
        "库级说缺 %s 块，夹具里应该是 %s"
        % (gap.get("blocks"), EXPECTED_GAP_BLOCKS))


# ── 3. 两处都带口径 ───────────────────────────────────────────────
def test_两处都带口径(db):
    lst, debts = _both(db)
    papers = lst.get("papers") or []
    gap = (debts.get("debts") or {}).get("vector_gap") or {}
    assert gap.get("basis"), "库级缺口径"
    for p in papers:
        assert (p.get("vector") or {}).get("what"), "篇级缺口径"


# ── 4. 「量不到」要一起量不到 ─────────────────────────────────────
def test_量不到时两处一起量不到(db_no_embeddings):
    lst, debts = _both(db_no_embeddings)
    papers = lst.get("papers") or []
    gap = (debts.get("debts") or {}).get("vector_gap") or {}
    assert gap.get("state") == "missing", gap
    assert gap.get("blocks") is None and gap.get("papers") is None, gap
    for p in papers:
        v = p.get("vector") or {}
        assert v.get("state") == "missing", v
        assert v.get("missing") is None, v


# ── 5. 结构性前提：生产 DDL 里 chunk_id 是主键 ─────────────────────
def _schema_path() -> Path:
    """生产 DDL 源码的位置。

    ⚖ 默认就是生产文件（`db/indexer/paper_schema.py`）。
    ⚖ `PAPER_SCHEMA_PATH` **只给变异台用** ——
      证明判据 5 有牙齿，就得能指向一份**改坏的** DDL 副本，
      而**不碰**仓库里的文件（本项目的老规矩：原文件一律不碰）。
    """
    p = os.environ.get("PAPER_SCHEMA_PATH")
    return Path(p) if p else (ROOT / "db" / "indexer" / "paper_schema.py")


def test_生产schema里chunk_id是主键():
    src = _schema_path().read_text(encoding="utf-8")
    blocks = re.findall(
        r"CREATE TABLE IF NOT EXISTS embeddings\s*\((.*?)\);", src, re.S)
    assert len(blocks) == 1, (
        "生产 DDL 里 embeddings 的建表语句有 %d 段（应该只有 1 段）" % len(blocks))
    chunk_line = [ln.strip() for ln in blocks[0].splitlines()
                  if ln.strip().startswith("chunk_id")]
    assert len(chunk_line) == 1, chunk_line
    assert "PRIMARY KEY" in chunk_line[0], (
        "生产 DDL 里 embeddings.chunk_id 不是主键：%s\n"
        "⇒ 同一个块能有多行向量（换模型不重建库）⇒ 库级按块判缺、"
        "篇级按行数向量，两处口径会分家（见本文件头的前提二）" % chunk_line[0])
