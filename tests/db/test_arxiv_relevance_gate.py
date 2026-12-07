# -*- coding: utf-8 -*-
"""`run_pull` 的**相关性门槛**：入库前的那道闸。

## 为什么要有这个文件（2026-10-07 真库试跑实测）

真机试跑时，裸词检索式 `language model reasoning` 拉回了

    A New Model for the Income Distribution
    Impact of Correlated Test-Mass Noise on Stochastic …
    The neutrino magnetic moment and supernovae …        ← 3/5 无关

`scripts/papers/arxiv_pull.py` 照实报「✅ 完成 · 新增 3」并把它们入库
—— **每晚一批无关论文，配一个绿灯**。

`b05cafc` 修的是**检索式**（裸词必须补 `all:` 前缀）。
但**结果本身没有第二道闸**：分类过滤失效、arXiv 排序变化、
派生词表与用户意图漂移 —— 任何一条都会原样入库。
⇒ 本文件盯的是那道第二道闸。

## 判据强度说明

这些用例调的是**生产的 `run_pull`**，不是复刻的逻辑；
`fetch_new_detailed` / `fetch_fulltexts` / `ingest_arxiv` 都打桩，
所以它们**不联网、不写真库**。
⚠ 它们**不验**「向量相似度阈值该定多少」——
  那是需要真 arXiv 数据 + 人工标注才能定的事，不在代码判据范围内。
  这里只验**闸门的行为**：拒的拒、放的放、拒的看得见、闸坏时不静默丢。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import connect                                    # noqa: E402
from db.arxiv_pull import run_pull                        # noqa: E402


def _paper(aid: str, title: str = "t") -> dict:
    return {"arxiv_id": aid, "title": title, "abstract": "a",
            "matched_query": 'all:"x"'}


@pytest.fixture()
def conn(tmp_path):
    c = connect(str(tmp_path / "t.db"))
    yield c
    c.close()


@pytest.fixture()
def patched(monkeypatch):
    """打桩三个 IO 点，记录入库了哪些论文。"""
    ingested: list = []

    import skills.research.arxiv_daily as ad
    import db.arxiv_source as src

    def fake_fetch(subscription, seen, arxiv_runner=None):
        return list(fake_fetch.papers), []

    def fake_ingest(conn_, papers, embed=False, fulltexts=None):
        ingested.extend(p.get("arxiv_id") for p in papers)
        return {"papers": len(papers), "updated": 0, "chunks": 0,
                "skipped": 0}

    def fake_fulltexts(papers, dest_root=None, limit=None, min_interval=None,
                       http_get=None, progress=None):
        return ({}, {"downloaded": 0, "cached": 0, "failed": 0, "errors": []})

    monkeypatch.setattr(ad, "fetch_new_detailed", fake_fetch)
    monkeypatch.setattr(src, "ingest_arxiv", fake_ingest)
    monkeypatch.setattr(src, "fetch_fulltexts", fake_fulltexts)
    fake_fetch.papers = []
    fake_fetch.ingested = ingested
    return fake_fetch, ingested


SUB = {"name": "t", "keywords": ['all:"x"'], "categories": [],
       "max_results": 20}


def test_R1_低于门槛的不得入库(conn, patched):
    fetch, ingested = patched
    fetch.papers = [_paper("2501.1"), _paper("2501.2"), _paper("2501.3")]

    def gate(p):
        return (p["arxiv_id"] != "2501.2", "与订阅词无关")

    r = run_pull(conn, SUB, download_fulltext=False,
                 relevance=gate)
    assert "2501.2" not in ingested, ingested
    assert "2501.1" in ingested and "2501.3" in ingested, ingested
    assert r["new_count"] == 2, r


def test_R2_被拒的必须逐条记原因(conn, patched):
    """⚠ 静默丢弃 = 「今天没抓到」，而实际是「抓到了但被拒」。

    这两个在界面上必须长得不一样，否则运维会以为网络坏了。
    """
    fetch, _ = patched
    fetch.papers = [_paper("2501.1"), _paper("2501.2")]

    def gate(p):
        return (p["arxiv_id"] != "2501.2", "标题不含订阅关键词")

    r = run_pull(conn, SUB, download_fulltext=False, relevance=gate)
    rej = r["rejected"]
    assert len(rej) == 1, r
    assert rej[0]["arxiv_id"] == "2501.2", rej
    assert "订阅关键词" in rej[0]["reason"], rej
    assert rej[0]["kept"] is False, rej


def test_R3_全部被拒必须报失败且说清原因(conn, patched):
    fetch, ingested = patched
    fetch.papers = [_paper("2501.1"), _paper("2501.2")]

    def gate(p):
        return (False, "全都不相关")

    r = run_pull(conn, SUB, download_fulltext=False, relevance=gate)
    assert not r["ok"], r
    assert ingested == [], ingested
    assert any("相关性门槛" in e for e in r["errors"]), r["errors"]


def test_R4_门槛自己抛异常时放行并记账(conn, patched):
    """⚠ 坏门槛不能变成「静默不抓」。

    一个有 bug 的门槛如果直接 raise，调用方看到的是 0 篇，
    会去查网络/网络/API —— 而真正的原因在门槛里。
    """
    fetch, ingested = patched
    fetch.papers = [_paper("2501.1")]

    def gate(p):
        raise RuntimeError("端点没起")

    r = run_pull(conn, SUB, download_fulltext=False, relevance=gate)
    assert ingested == ["2501.1"], ingested
    notes = r["rejected"]
    assert len(notes) == 1, notes
    assert notes[0]["kept"] is True, notes
    assert "端点没起" in notes[0]["reason"], notes


def test_R5_不给门槛必须在报告里说明未把关(conn, patched):
    """默认不把关（保守），但**不许无声**。

    ⚠ 走 `notes` 不走 `errors` —— `errors` 会进 `last_errors` 的前 10 条，
    塞提醒会淹没真错误。
    """
    fetch, ingested = patched
    fetch.papers = [_paper("2501.1")]
    r = run_pull(conn, SUB, download_fulltext=False)
    assert ingested == ["2501.1"], ingested
    assert r["relevance_checked"] is False, r
    assert any("相关性把关" in n for n in r["notes"]), r
    assert not any("相关性把关" in e for e in r["errors"]), r["errors"]


def test_R6_给了门槛要记已把关(conn, patched):
    fetch, _ = patched
    fetch.papers = [_paper("2501.1")]
    r = run_pull(conn, SUB, download_fulltext=False,
                 relevance=lambda p: (True, ""))
    assert r.get("relevance_checked") is not False, r
    assert r["kept_count"] == 1, r


def test_R7_全被拒时不得去下全文(conn, monkeypatch):
    """⚠ 顺序：把关在**下载全文之前**。

    反过来的话，一个「全都不相关」的夜晚会白下几十个 PDF，
    而它们的正文永远不会被用（也不会入库）。
    """
    import skills.research.arxiv_daily as ad
    import db.arxiv_source as src

    called = []
    papers = [_paper("2501.1"), _paper("2501.2")]

    def fake_fetch(subscription, seen, arxiv_runner=None):
        return list(papers), []

    def fake_fulltexts(ps, **kw):
        called.append(len(ps))
        return ({}, {"downloaded": 0, "cached": 0, "failed": 0, "errors": []})

    monkeypatch.setattr(ad, "fetch_new_detailed", fake_fetch)
    monkeypatch.setattr(src, "fetch_fulltexts", fake_fulltexts)
    monkeypatch.setattr(src, "ingest_arxiv",
                        lambda *a, **k: {"papers": 0, "updated": 0,
                                         "chunks": 0, "skipped": 0})
    run_pull(conn, SUB, download_fulltext=True,
             relevance=lambda p: (False, "不相关"))
    assert called == [], called
