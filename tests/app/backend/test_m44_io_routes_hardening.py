"""Issue #39 & #40：onboarding/paper_import/modelscope/session 边界、路径与异步卸载回归。"""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import modelscope_api, onboarding, paper_import, session as session_mod


def test_onboarding_db_precedence_and_atomic_start(tmp_path, monkeypatch):
    monkeypatch.setattr(onboarding, "STATE_FILE", tmp_path / "onboarding.json")
    monkeypatch.setattr(onboarding, "JOB", onboarding.IndexJob())

    custom = tmp_path / "env_papers.db"
    monkeypatch.setenv("PAPERS_DB", str(custom))
    assert onboarding._active_db() == custom

    override = tmp_path / "monkey_papers.db"
    monkeypatch.setattr(onboarding, "DEFAULT_DB", override)
    assert onboarding._active_db() == override

    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    (pdf_dir / "a.pdf").write_bytes(b"%PDF-1.4\n")

    orig_thread = threading.Thread

    class FailThread:
        def __init__(self, *a, **kw):
            pass

        def start(self):
            raise RuntimeError("no threads")

    monkeypatch.setattr(
        onboarding.threading,
        "Thread",
        lambda *a, **kw: FailThread() if kw.get("target") is onboarding._run_index else orig_thread(*a, **kw),
    )
    out = onboarding.start_index(str(pdf_dir))
    assert out["status"] == "error"
    assert onboarding.JOB.status == "error"

    class NoopThread:
        def __init__(self, *a, **kw):
            pass

        def start(self):
            return None

    monkeypatch.setattr(
        onboarding.threading,
        "Thread",
        lambda *a, **kw: NoopThread() if kw.get("target") is onboarding._run_index else orig_thread(*a, **kw),
    )
    gate = threading.Barrier(6)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: (gate.wait(), onboarding.start_index(str(pdf_dir)))[1], range(6)))
    assert sum(r["status"] == "ok" for r in results) == 1
    assert sum(r["status"] == "error" for r in results) == 5


def test_onboarding_and_paper_import_origin_guard(tmp_path, monkeypatch):
    monkeypatch.setattr(onboarding, "STATE_FILE", tmp_path / "onboarding.json")
    app = FastAPI()
    onboarding.register_onboarding_routes(app)
    paper_import.register_paper_import_routes(app)
    client = TestClient(app)

    for path, kwargs in (
        ("/onboarding/import", {"json": {"folder": str(tmp_path)}}),
        ("/onboarding/index", {"json": {"folder": str(tmp_path)}}),
        ("/onboarding/index-cancel", {}),
        ("/onboarding/reset", {}),
        ("/api/papers/import?filename=a.pdf", {"content": b"%PDF-1.4\n"}),
    ):
        resp = client.post(path, headers={"Origin": "https://evil.example"}, **kwargs)
        assert resp.status_code == 403
        assert resp.headers["Cache-Control"] == "no-store"

    monkeypatch.setattr(paper_import, "import_pdf_bytes", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("internal /secret/path")))
    err = client.post("/api/papers/import?filename=a.pdf", content=b"%PDF-1.4\n").json()
    assert err["status"] == "error"
    assert "/secret/path" not in err["error"]


@pytest.mark.parametrize("bad_id", [
    "", "single", "org/a/b", r"org\name", "C:org/name", "org/../evil", "-bad/model", "org/bad model",
])
def test_modelscope_rejects_invalid_ids_and_tags(tmp_path, monkeypatch, bad_id):
    monkeypatch.setattr(modelscope_api, "data_root", lambda: tmp_path)
    monkeypatch.setattr(modelscope_api, "_modelscope_available", lambda: {"available": True, "mode": "http", "hint": "ok"})
    with pytest.raises(ValueError):
        modelscope_api.validate_modelscope_id(bad_id)

    app = FastAPI()
    modelscope_api.register_modelscope_routes(app)
    client = TestClient(app)
    resp = client.post("/api/modelscope/install", json={"model_id": bad_id})
    assert resp.json()["ok"] is False

    bad_tag = client.post("/api/modelscope/install", json={"model_id": "Qwen/Qwen3-8B", "tag": "-rf"})
    assert bad_tag.json()["ok"] is False


def test_modelscope_valid_target_offload_and_origin(tmp_path, monkeypatch):
    monkeypatch.setattr(modelscope_api, "data_root", lambda: tmp_path)
    target = modelscope_api._safe_model_target_dir("Qwen/Qwen3-8B")
    assert target == (tmp_path / "models" / "Qwen__Qwen3-8B").resolve()

    owner = threading.get_ident()
    threads = []
    monkeypatch.setattr(modelscope_api, "_search", lambda **kw: (threads.append(threading.get_ident()), {"models": [], "count": 0})[1])
    app = FastAPI()
    modelscope_api.register_modelscope_routes(app)
    ep = next(r.endpoint for r in app.routes if getattr(r, "path", None) == "/api/modelscope/models")
    asyncio.run(ep(q="qwen3", limit=5, max_gb=8.0))
    assert threads and owner not in threads

    client = TestClient(app)
    assert client.post("/api/modelscope/install", json={"model_id": "Qwen/Qwen3-8B"},
                       headers={"Origin": "https://evil.example"}).status_code == 403


def test_session_routes_offload_disk_io(tmp_path, monkeypatch):
    store = session_mod.SessionStore(root=tmp_path / "sessions")
    monkeypatch.setattr(session_mod, "_store", store)
    app = FastAPI()
    session_mod.register_session_routes(app)
    created = store.create("t")
    sid = created["id"]

    owner = threading.get_ident()
    seen = []
    orig_append = store.append_message
    monkeypatch.setattr(store, "append_message", lambda *a, **k: (seen.append(threading.get_ident()), orig_append(*a, **k))[1])

    ep = next(r.endpoint for r in app.routes if getattr(r, "path", None) == "/api/chat/sessions/{session_id}/messages")
    out = asyncio.run(ep(sid, {"role": "user", "content": "hello"}))
    assert out["status"] == "ok"
    assert seen and owner not in seen
