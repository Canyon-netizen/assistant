"""Paper search reports the query bridge and empty-result distinction over HTTP."""

import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.library import register_library_routes
from db.indexer.paper_schema import init_db
from indexer.search import cjk_segment


@pytest.fixture
def papers_client(tmp_path, monkeypatch):
    database = tmp_path / "papers.db"
    with closing(sqlite3.connect(database)) as conn, conn:
        init_db(conn)
        conn.executemany(
            "INSERT INTO papers (id, title, meta_json) VALUES (?, ?, '{}')",
            [
                ("attention-study", "Attention for Long Sequences"),
                ("unrelated-study", "Forecasting Seasonal Demand"),
            ],
        )
        texts = {
            "attention-study": "We study the attention mechanism for long sequences.",
            "unrelated-study": "The survey analyzes temperature and seasonal demand.",
        }
        for paper_id, text in texts.items():
            chunk = conn.execute(
                "INSERT INTO chunks (paper_id, seq, section, text, tokens) VALUES (?, 0, ?, ?, ?)",
                (paper_id, "Method", text, len(text) // 4),
            )
            conn.execute(
                "INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?, ?, ?)",
                (cjk_segment(text), chunk.lastrowid, paper_id),
            )

    monkeypatch.setenv("PAPERS_DB", str(database))
    app = FastAPI()
    register_library_routes(app)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize(
    "query, bridge, unbridged, matches",
    [
        ("注意力机制", "注意力机制", False, ["attention-study"]),
        ("attention mechanism", None, False, ["attention-study"]),
        ("attention 怎么调", None, False, ["attention-study"]),
        ("怎么复现这个结果", None, True, []),
    ],
)
def test_papers_report_query_translation(papers_client, query, bridge, unbridged, matches):
    response = papers_client.get("/api/papers", params={"q": query})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["zh_bridge"] == bridge
    assert result["zh_unbridged"] is unbridged
    assert [paper["id"] for paper in result["papers"]] == matches
    assert result["total"] == len(matches)
