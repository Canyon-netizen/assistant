"""拉取入口的并发、HTTP 边界与状态真实性回归。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def api(monkeypatch, tmp_path):
    from app.backend import arxiv_pull_api as api
    monkeypatch.setattr(api, "JOB", api._PullState())
    monkeypatch.setattr(api, "data_root", lambda: tmp_path)
    monkeypatch.setattr(api, "_papers_db", lambda: str(tmp_path / "papers.db"))
    return api


@pytest.fixture
def client(api, monkeypatch):
    from app.backend import daily_papers
    monkeypatch.setattr(daily_papers, "load_subscriptions", lambda *a: [{"name": "x"}])
    monkeypatch.setattr(api, "start", lambda sub, **kw: {"status": "started", **kw})
    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    with TestClient(app) as client:
        yield client


def test_concurrent_start(api, monkeypatch):
    gate = threading.Barrier(12)
    starts = []
    # 不执行后台任务，使作业在所有竞争者返回前一直保持 running。
    def fake_start(self):
        starts.append(self)
        time.sleep(0.02)
    with ThreadPoolExecutor(max_workers=12) as pool:
        def run():
            gate.wait()
            return api.start_many([{"name": "x"}])
        # 用额外屏障确保线程池线程都已启动，再替换后台线程的 start。
        ready = threading.Barrier(13)
        def waiting():
            ready.wait()
            return run()
        futures = [pool.submit(waiting) for _ in range(12)]
        monkeypatch.setattr(threading.Thread, "start", fake_start)
        ready.wait()
        results = [f.result(timeout=5) for f in futures]
    assert len(starts) == 1
    assert sum(r["status"] == "started" for r in results) == 1
    assert sum(r["status"] == "running" for r in results) == 11



def test_new_job_waits_for_previous_job_to_persist(api, monkeypatch):
    from db import arxiv_pull

    entered = threading.Event()
    release = threading.Event()
    workers = []
    create_thread = threading.Thread

    def record_thread(*args, **kwargs):
        worker = create_thread(*args, **kwargs)
        workers.append(worker)
        return worker

    def save():
        entered.set()
        return release.wait(3)

    monkeypatch.setattr(api.threading, "Thread", record_thread)
    monkeypatch.setattr(api, "_persist_state", save)
    monkeypatch.setattr(arxiv_pull, "run_pull", lambda *a, **kw: {"ok": True, "ingest": {}})
    try:
        assert api.start_many([{"name": "first"}])["status"] == "started"
        assert entered.wait(3)
        assert api.JOB.status == "done"
        assert api.start_many([{"name": "second"}])["status"] == "running"
        assert len(workers) == 1
    finally:
        release.set()
        for worker in workers:
            worker.join(3)
            assert not worker.is_alive()

    assert api.start_many([{"name": "second"}])["status"] == "started"
    workers[-1].join(3)
    assert not workers[-1].is_alive()
    assert api.JOB.status == "done"


def test_start_failure_can_retry(api, monkeypatch):
    def fail(self):
        raise RuntimeError("cannot start")
    monkeypatch.setattr(threading.Thread, "start", fail)
    out = api.start_many([{"name": "x"}])
    assert out == {"status": "error", "reason": "启动后台拉取线程失败：RuntimeError: cannot start",
                   "started": [], "skipped": ["x"]}
    assert api.JOB.status == "error"
    assert api.JOB.error == "RuntimeError: cannot start"
    assert api.JOB.finished_at and api.JOB.current == ""
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    assert api.start_many([{"name": "x"}])["status"] == "started"


@pytest.mark.parametrize("route", ["start", "cancel"])
@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"},
                                      {"X-Forwarded-For": "127.0.0.1"}])
def test_http_origin(client, route, headers):
    response = client.post("/api/arxiv/pull/" + route, json={"name": "x"}, headers=headers)
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("field,value", [
    ("db_path", "/tmp/evil.db"), ("db_path", "a/../evil.db"),
    ("db_path", "a\\..\\evil.db"), ("db_path", 3), ("db_path", "bad\x00.db"),
    ("config_path", "/tmp/evil.json"), ("fulltext_limit", -1),
    ("fulltext_limit", True), ("fulltext_limit", 1.5), ("fulltext_limit", "2"),
])
def test_http_rejects_invalid(client, field, value):
    response = client.post("/api/arxiv/pull/start", json={"name": "x", field: value})
    assert response.status_code == 200
    assert response.json()["status"] == "error"


def test_http_paths(client, tmp_path):
    for field, value in [("db_path", tmp_path / "wrong.txt"),
                         ("config_path", tmp_path / "wrong.db"),
                         ("db_path", tmp_path)]:
        assert client.post("/api/arxiv/pull/start", json={"name": "x", field: str(value)}).json()["status"] == "error"
    for suffix in (".db", ".sqlite", ".sqlite3"):
        out = client.post("/api/arxiv/pull/start", json={"name": "x", "db_path": str(tmp_path / ("ok" + suffix)),
                          "config_path": str(tmp_path / "ok.json"), "fulltext_limit": 0}).json()
        assert out["status"] == "started"
    link = tmp_path / "escape"
    link.symlink_to(tmp_path.parent, target_is_directory=True)
    assert client.post("/api/arxiv/pull/start", json={"name": "x", "db_path": str(link / "evil.db")}).json()["status"] == "error"


def test_exception_summary(api, monkeypatch):
    import db
    monkeypatch.setattr(api, "_persist_state", lambda: None)
    def fail(*a, **kw):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(db, "connect", fail)
    api.JOB.reset("x")
    api._run([{"name": "x"}], fulltext_limit=0, embed=False, db_path="unused.db")
    assert api.JOB.status == "error"
    assert api.JOB.failures == [{"arxiv_id": "-", "error": "RuntimeError: synthetic failure"}]
    assert "Traceback (most recent call last)" not in json.dumps(api.JOB.failures)
    assert ".py" not in json.dumps(api.JOB.failures)


def test_status_does_not_create_an_unavailable_database(api, tmp_path):
    missing = tmp_path / "custom ?# missing.db"
    api.JOB.db_path = str(missing)
    api.JOB.ingested = 1
    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    with TestClient(app) as client:
        payload = client.get("/api/arxiv/pull/status").json()
    assert payload["db_path"] == str(missing)
    assert "with_fulltext" not in payload
    assert not missing.exists()


def test_status_offloads_blocking_work(api, monkeypatch):
    owner = threading.get_ident()
    worker_ids = []
    def load():
        worker_ids.append(threading.get_ident())
        time.sleep(0.05)
        return None, "missing", ""
    monkeypatch.setattr(api, "load_state", load)
    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    endpoint = next(r.endpoint for r in app.routes if r.path == "/api/arxiv/pull/status")
    async def check():
        task = asyncio.create_task(endpoint())
        await asyncio.sleep(0.01)
        assert not task.done()
        return await task
    payload = asyncio.run(check())
    assert worker_ids and owner not in worker_ids
    assert payload["status"] == "idle"
    assert payload["last_run_state"] == "missing"
    assert "report" in payload and "last_run" in payload and "db_path" in payload


def test_concurrent_state_merge(api, monkeypatch):
    api.save_state({"served_labels": ["x"], "last_ok_at": "before"})
    original = api._read_state_file
    def slow_read(path):
        record = original(path)
        time.sleep(0.01)
        return record
    monkeypatch.setattr(api, "_read_state_file", slow_read)
    gate = threading.Barrier(8)
    def write(i):
        gate.wait()
        return api.save_state({str(i): i})
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(write, range(8)))
    record = original(api.state_path())
    assert record == {"served_labels": ["x"], "last_ok_at": "before", **{str(i): i for i in range(8)}}
