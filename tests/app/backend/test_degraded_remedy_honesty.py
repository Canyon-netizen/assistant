"""Paper search reports recovery steps that match the database failure."""

import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import library
from db.indexer.paper_schema import init_db


@pytest.fixture
def papers_api(tmp_path, monkeypatch):
    database = tmp_path / "papers.db"
    monkeypatch.setenv("PAPERS_DB", str(database))
    app = FastAPI()
    library.register_library_routes(app)
    with TestClient(app) as client:
        yield client, database


def test_missing_index_reports_reimport(papers_api):
    client, database = papers_api
    with closing(sqlite3.connect(database)) as conn, conn:
        init_db(conn)
        conn.execute("INSERT INTO papers (id, title) VALUES (?, ?)", ("p1", "Attention"))
        conn.execute("DROP TABLE chunks_fts")

    response = client.get("/api/papers", params={"q": "注意力机制"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["degraded"] is True
    assert result["degraded_kind"] == "no_fts"
    assert result["db_exists"] is True
    assert result["papers"] == []
    assert result["zh_bridge"] is None
    assert result["zh_unbridged"] is False
    assert "全文索引表" in result["degraded_reason"]
    assert "没坏" in result["degraded_remedy"]
    assert "重新导入" in result["degraded_remedy"]


def test_missing_database_reports_import(papers_api):
    client, _ = papers_api
    response = client.get("/api/papers", params={"q": "注意力机制"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["degraded_kind"] == "no_db"
    assert result["db_exists"] is False
    assert result["papers"] == []
    assert result["zh_bridge"] is None
    assert result["zh_unbridged"] is False
    assert "导入 PDF" in result["degraded_remedy"]


def test_empty_degraded_remedy_is_preserved():
    error = library._Degraded("某原因", kind="")
    result = library._degraded_envelope(error.reason, error.kind, error.remedy)
    assert result["degraded_kind"] == "unknown"
    assert result["degraded_remedy"] == ""
    assert library._Degraded("某原因", kind="some_future_kind").kind == "some_future_kind"
