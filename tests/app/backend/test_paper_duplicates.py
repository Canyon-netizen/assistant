"""跨源重复检测的判据（只读、离线）。

覆盖：同基 arXiv 号、跨源同题、同源同题不报、limit/truncated、
只读不写、空库/缺库、路由顺序。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import paper_duplicates as api
from db import connect


@pytest.fixture()
def db(tmp_path, monkeypatch):
    path = tmp_path / "papers.db"
    monkeypatch.setenv("PAPERS_DB", str(path))
    conn = connect(str(path))
    conn.close()
    return path


def add(path, pid, title, source="arxiv", year=2026):
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("INSERT INTO papers(id,title,year,source,meta_json) VALUES(?,?,?,?,?)",
                     (pid, title, year, source, "{}"))
        conn.commit()
    finally:
        conn.close()


def test_same_arxiv_base_is_reported(db):
    add(db, "2305.16291", "Old Version Title")
    add(db, "2305.16291v2", "New Version Title")
    out = api.find_duplicates(str(db))
    assert out["status"] == "ok" and out["scanned_papers"] == 2
    groups = out["groups"]
    assert len(groups) == 1 and groups[0]["kind"] == "same_arxiv_base"
    assert [p["paper_id"] for p in groups[0]["papers"]] == ["2305.16291", "2305.16291v2"]


def test_cross_source_title_is_reported(db):
    add(db, "arxiv:paper", "  Dual   Encoder for Reading ", source="arxiv")
    add(db, "pmlr:wahl26a", "Dual Encoder for Reading", source="official_proceedings")
    out = api.find_duplicates(str(db))
    assert [g["kind"] for g in out["groups"]] == ["cross_source_title"]
    g = out["groups"][0]
    assert len(g["papers"]) == 2
    assert "official_proceedings" in g["evidence"] and "arxiv" in g["evidence"]


def test_same_source_same_title_is_not_reported(db):
    add(db, "p1", "Same Title", source="arxiv")
    add(db, "p2", "Same Title", source="arxiv")
    out = api.find_duplicates(str(db))
    assert out["groups"] == [], "同源同题不是本入口承诺的跨源重复"
    assert out["scanned_papers"] == 2


def test_distinct_papers_are_not_reported(db):
    add(db, "p1", "Paper One")
    add(db, "p2", "Paper Two")
    assert api.find_duplicates(str(db))["groups"] == []


def test_limit_and_truncated(db):
    for i in range(3):
        add(db, "2305.%05d" % i, "T%d" % i)
        add(db, "2305.%05dv2" % i, "T%d" % i)
    out = api.find_duplicates(str(db), limit=2)
    assert out["total_groups"] == 3
    assert len(out["groups"]) == 2 and out["truncated"] is True


def test_is_read_only(db):
    add(db, "2305.16291", "T")
    add(db, "2305.16291v2", "T")
    before = db.stat().st_mtime_ns
    size_before = db.stat().st_size
    out = api.find_duplicates(str(db))
    assert out["groups"]
    after = db.stat().st_mtime_ns
    assert db.stat().st_size == size_before, "检测过程不该写库"
    # mtime 允许不变；关键是没有新增行/表。
    conn = sqlite3.connect(str(db))
    try:
        assert conn.execute("SELECT count(*) FROM papers").fetchone()[0] == 2
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert "papers" in tables
    assert not any("dup" in t.lower() or "duplicate" in t.lower() for t in tables)
    assert after >= before


def test_empty_or_missing_db(tmp_path):
    assert api.find_duplicates(str(tmp_path / "nope.db"))["groups"] == []
    empty = tmp_path / "empty.db"
    connect(str(empty)).close()
    out = api.find_duplicates(str(empty))
    assert out["status"] == "ok" and out["groups"] == [] and out["scanned_papers"] == 0


def test_http_endpoint_and_route_order(db):
    add(db, "2305.16291", "T")
    add(db, "2305.16291v2", "T")
    app = FastAPI()
    api.register_duplicate_routes(app)

    @app.get("/api/papers/{paper_id:path}")
    async def greedy(paper_id: str):
        return {"status": "detail", "paper_id": paper_id}

    c = TestClient(app)
    r = c.get("/api/papers/duplicates")
    assert r.status_code == 200
    assert r.json()["groups"][0]["kind"] == "same_arxiv_base"
    assert r.json()["total_groups"] == 1
    source = (_ROOT / "app/backend/server.py").read_text(encoding="utf-8")
    assert source.index('_try("paper_duplicates"') < source.index('_try("library"')


def test_endpoint_never_deletes_on_error(db, monkeypatch):
    add(db, "2305.16291", "T")
    add(db, "2305.16291v2", "T")

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(api, "_connect_ro", boom)
    app = FastAPI()
    api.register_duplicate_routes(app)
    out = TestClient(app).get("/api/papers/duplicates").json()
    assert out["status"] == "error" and out.get("error") and "boom" not in out["error"]
    conn = sqlite3.connect(str(db))
    try:
        assert conn.execute("SELECT count(*) FROM papers").fetchone()[0] == 2
    finally:
        conn.close()
