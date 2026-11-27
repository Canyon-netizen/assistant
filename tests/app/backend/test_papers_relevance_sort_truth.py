# -*- coding: utf-8 -*-
"""`sort=relevance`（按相关性排序）——**没有查询词时不许静默变成时间序**。

## 缺陷（2026-10-19 真代码路径核对）

论文库的排序有三档，两档守住规矩，唯独一档在说假话：

| 排序 | 没有查询词时 | 守住没 |
|---|---|---|
| `score` | `_unsupported_sort` 先拦（缺列时 400 + 原因） | ✅ |
| `interest` | `_Degraded(kind="interest_needs_query")` **如实报错** | ✅ |
| **`relevance`** | 🔴 **静默落回 `p.added_at DESC`** | ❌ |

⚖⚠ **项目自己的规矩就写着这是骗人** ——
`app/backend/library.py::_order_by` 的 docstring：
「缺列/缺 JSON1 时静默回落到默认排序是**不允许的**
（`sort=score` 悄悄变成按时间排 = 骗人）」；
`_query_papers` 里 `sort=interest` 的注释：
「这里**不回落到 date 排序**：用户点了「按相关度」，结果按时间排，
而界面一个字都不提示」。

⇒ ⚖ **`relevance` 是唯一漏掉的那一档。**

⚖⚠ **而且前端主动把它开给了用户**：`app/frontend/js/papers.js` 里
「语义相关性」在无查询时被 `disabled`，**「相关性」没有**
⇒ 用户可以在空搜索框下选它 ⇒ 拿到一份时间序结果，
⚖ 而下拉框仍显示「相关性」。

⚖ **规模**：18,886 篇里**一篇都排不出「相关性」**（没有查询词就没有相关性），
⚖ 但**每一次**无查询下点「相关性」都会拿到一份**时间序**结果。

## 判据分两层

① **后端**（本文件）：不许静默降级 ⇒ 如实报错，且**不给**一批时间序结果。
② **前端**（`app/frontend/tests/papers_relevance_sort_truth.test.mjs`）：
   无查询时根本不该把 `sort=relevance` 发出去。

## 负控（不许把「有查询」也打死）

⚖ `sort=relevance` **带** `q` 时是**正路**（BM25 名次）⇒ 必须照旧能用。
"""
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library  # noqa: E402

SEED = ["p%d" % i for i in range(1, 7)]


def _make_db(path):
    c = sqlite3.connect(str(path))
    c.executescript(
        """
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
                             year INTEGER, url TEXT, source TEXT,
                             meta_json TEXT, added_at REAL);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER,
                             text TEXT);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, paper_id UNINDEXED, tokenize='unicode61');
        """)
    # ⚠⚠ FTS 里必须存 **cjk_segment 之后**的文本（生产入库就是这么做的）。
    #   直接存原文 ⇒ `unicode61` 把中文当一整词，逐字短语查询一条都不中。
    from indexer.search import cjk_segment
    for i, pid in enumerate(SEED):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, "论文 %s" % pid, "摘要：多智能体协作研究", 2026,
                   "u", "arxiv", None, float(i)))
        body = "多智能体 body %s" % pid
        c.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?,?,?)",
                  (pid, 0, body))
        c.execute("INSERT INTO chunks_fts (text, paper_id) VALUES (?,?)",
                  (cjk_segment(body), pid))
    c.commit()
    c.close()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p)
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


def _ids(res):
    return [p["id"] for p in res["papers"]]


# ─────────────────── ① 没有查询词 ⇒ 如实报错，不许静默降级 ───────────

def test_没有查询词时如实报错而不是退回时间序(db):
    """🔴 本文件的主判据：修之前它返回一批**按时间排**的论文。

    ⚠ 判别力放在**行为**上（返回什么），不放「代码长什么样」——
    后者改个写法就判红，那是测实现不是测语义。
    """
    res = library.list_papers(sort="relevance", limit=5)
    assert res["degraded"] is True, (
        "没有查询词却没报错 ⇒ 拿到的多半是时间序，"
        "而界面写着「相关性」：%r" % res.get("papers"))
    assert res["degraded_kind"] == "relevance_needs_query", res.get("degraded_kind")


def test_降级时不该还塞一批按时间排的结果(db):
    """⚠ 这一条是「不许骗人」的**核心**。

    ⚖ 只报 degraded 但仍返回一批结果 ⇒ 用户照样看到一屏论文，
    ⚖ 以为「按相关性排过了」⇒ **报错文案救不了这个**。
    """
    res = library.list_papers(sort="relevance", limit=5)
    assert res["papers"] == [], "降级时不该还塞一批按时间排的结果：%r" % _ids(res)


def test_降级理由要说清是缺查询词(db):
    res = library.list_papers(sort="relevance", limit=5)
    assert "查询词" in res["degraded_reason"], res.get("degraded_reason")


def test_降级必须同时给出补救办法(db):
    """⚠ 项目约定（`papers.js` 注释里记过）：
    「`degradedRemedy` 必须与 `degradedReason` 一起投递」——
    只给原因不给下一步，用户还是不知道怎么脱困。
    """
    res = library.list_papers(sort="relevance", limit=5)
    assert res.get("degraded_remedy"), "降级必须同时给出补救办法"


# ─────────────────── ② 负控：不许把「有查询」也打死 ─────────────────

def test_有查询词时相关性排序照旧可用(db):
    """⚠ 负控：修法不能把**正路**也拦掉。"""
    res = library.list_papers(q="多智能体", sort="relevance", limit=10)
    assert res["degraded"] is False, res.get("degraded_reason")
    assert len(res["papers"]) == 6, "有查询时不该少给论文：%r" % _ids(res)


def test_没有查询词时按时间排照旧可用(db):
    """⚠ 负控：`sort=date` 是**浏览**论文库的正常姿势，不许被牵连。"""
    res = library.list_papers(sort="date", limit=5)
    assert res["degraded"] is False
    assert len(res["papers"]) == 5


def test_默认排序不受影响(db):
    """⚠ 负控：不带 sort 时照旧按入库时间倒序。"""
    res = library.list_papers(limit=5)
    assert res["degraded"] is False
    assert _ids(res) == ["p6", "p5", "p4", "p3", "p2"], _ids(res)
