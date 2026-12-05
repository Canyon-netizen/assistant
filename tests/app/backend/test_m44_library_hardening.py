"""Issue #39 & #40：论文库连接关闭、BEGIN IMMEDIATE 排他删除、事务回滚与本机同源守卫回归。"""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import library


def _make_db(path):
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, year INT, added_at TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT, seq INT, text TEXT,
                             FOREIGN KEY(paper_id) REFERENCES papers(id) ON DELETE CASCADE);
        CREATE TABLE paper_authors (paper_id TEXT, name TEXT,
                                    FOREIGN KEY(paper_id) REFERENCES papers(id) ON DELETE CASCADE);
        CREATE TABLE embeddings (chunk_id INT, vec BLOB);
        INSERT INTO papers VALUES ('p1', 'Paper 1', 'abs', 2026, '2026-01-01 00:00:00', '{}');
        INSERT INTO chunks (paper_id, seq, text) VALUES ('p1', 0, 'hello');
        INSERT INTO paper_authors VALUES ('p1', 'Alice');
        INSERT INTO embeddings VALUES (1, X'00');
        """
    )
    conn.commit()
    conn.close()


def test_connect_closes_handle_on_init_database_error(tmp_path, monkeypatch):
    db_file = tmp_path / "broken.db"
    db_file.write_bytes(b"not sqlite")
    closed = []

    class FakeConn:
        row_factory = None

        def execute(self, sql, *args):
            if "sqlite_master" in sql:
                raise sqlite3.DatabaseError("corrupt")
            return self

        def create_function(self, *args, **kwargs):
            return None

        def fetchone(self):
            return None

        def close(self):
            closed.append(True)

    monkeypatch.setattr(library.sqlite3, "connect", lambda *a, **k: FakeConn())
    with pytest.raises(library._Degraded):
        library._connect(db_file)
    assert closed == [True]


def test_delete_paper_concurrent_atomic_single_winner(tmp_path, monkeypatch):
    db_file = tmp_path / "papers.db"
    _make_db(db_file)
    monkeypatch.setenv("PAPERS_DB", str(db_file))
    gate = threading.Barrier(6)

    def attempt(_):
        gate.wait()
        return library.delete_paper("p1")

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(6)))

    deleted = [r for r in results if isinstance(r, dict) and r.get("deleted") is True]
    not_found = [r for r in results if getattr(r, "status_code", None) == 404]
    assert len(deleted) == 1
    assert len(not_found) == 5


def test_delete_paper_rolls_back_on_mid_transaction_error(tmp_path, monkeypatch):
    db_file = tmp_path / "papers.db"
    _make_db(db_file)
    monkeypatch.setenv("PAPERS_DB", str(db_file))

    orig_connect = sqlite3.connect

    class FaultyConn:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, item):
            return getattr(self._inner, item)

        def execute(self, sql, *args):
            if sql.startswith("DELETE FROM papers WHERE id = ?"):
                raise sqlite3.OperationalError("injected failure")
            return self._inner.execute(sql, *args)

    monkeypatch.setattr(library.sqlite3, "connect", lambda *a, **k: FaultyConn(orig_connect(*a, **k)))
    res = library.delete_paper("p1")
    assert isinstance(res, dict) and res["degraded"] is True and res["deleted"] is False

    check = orig_connect(str(db_file))
    try:
        assert check.execute("SELECT COUNT(*) FROM papers WHERE id='p1'").fetchone()[0] == 1
        assert check.execute("SELECT COUNT(*) FROM chunks WHERE paper_id='p1'").fetchone()[0] == 1
        assert check.execute("SELECT COUNT(*) FROM paper_authors WHERE paper_id='p1'").fetchone()[0] == 1
        assert check.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 1
    finally:
        check.close()


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"},
    {"X-Forwarded-For": "127.0.0.1"},
])
def test_delete_route_rejects_foreign_origin(tmp_path, monkeypatch, headers):
    db_file = tmp_path / "papers.db"
    _make_db(db_file)
    monkeypatch.setenv("PAPERS_DB", str(db_file))
    app = FastAPI()
    library.register_library_routes(app)
    client = TestClient(app)

    resp = client.delete("/api/papers/p1", headers=headers)
    assert resp.status_code == 403
    assert resp.headers["Cache-Control"] == "no-store"

    ok = client.delete("/api/papers/p1")
    assert ok.status_code == 200 and ok.json()["deleted"] is True
