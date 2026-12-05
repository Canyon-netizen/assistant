"""Issue #39 & #40：Profile 并发/原子切换/同源保护与 Monitor 脱敏/原子写/异步卸载回归。"""
from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import config as cfg_mod
from app.backend import monitor as mon_mod
from app.backend import profile as prof_mod


@pytest.fixture
def isolated_profile(tmp_path, monkeypatch):
    cfg = cfg_mod.default_config()
    monkeypatch.setattr(cfg_mod, "config", cfg)
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(prof_mod, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(prof_mod, "CURRENT_MARKER", tmp_path / "current_profile")
    mgr = prof_mod.ProfileManager(root=tmp_path / "profiles")
    monkeypatch.setattr(prof_mod, "_manager", mgr)
    return mgr, cfg


def test_profile_concurrent_switch_and_atomic_markers(isolated_profile, tmp_path):
    mgr, _ = isolated_profile
    for name in ("alpha", "beta", "gamma"):
        ok, _, _ = mgr.save_profile(name, {"general": {"theme": name}})
        assert ok

    def worker(idx):
        target = ("alpha", "beta", "gamma")[idx % 3]
        ok, msg, info = mgr.switch_profile(target, sync_outgoing=False)
        assert ok, msg
        return info["active"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, range(18)))
    assert all(r in ("alpha", "beta", "gamma") for r in results)
    assert mgr.marker.read_text(encoding="utf-8").strip() in ("alpha", "beta", "gamma")
    assert not list((tmp_path / "profiles").glob("*.tmp"))


def test_profile_switch_aborts_on_save_or_reset_failure(isolated_profile, monkeypatch):
    mgr, cfg = isolated_profile
    cfg.llm.llm_api_key = "sk-old-secret"
    assert mgr.save_profile("alt", {"general": {"theme": "dark"}, "llm": {"provider": "ollama"}})[0]

    monkeypatch.setattr(cfg_mod, "save_config", lambda *a, **k: False)
    ok, msg, _ = mgr.switch_profile("alt", sync_outgoing=False)
    assert not ok and "应用 Profile 配置失败" in msg
    assert mgr.active_name == "default"
    assert cfg.llm.llm_api_key == "sk-old-secret"

    class UnconstructableLLM:
        def __init__(self, required_arg):
            self.llm_api_key = required_arg

    cfg.llm = UnconstructableLLM("sk-must-not-leak")
    monkeypatch.setattr(cfg_mod, "save_config", lambda *a, **k: True)
    ok2, _, _ = mgr.switch_profile("alt", sync_outgoing=False)
    assert not ok2
    assert mgr.active_name == "default"


@pytest.mark.parametrize("path,body", [
    ("/profile/create", {"name": "work"}),
    ("/profile/save", {"name": "default", "settings": {"theme": "dark"}}),
    ("/profile/switch", {"name": "default"}),
    ("/profile/delete", {"name": "work"}),
    ("/profile/rename", {"name": "work", "new_name": "work2"}),
])
@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"}, {"X-Forwarded-For": "127.0.0.1"}])
def test_profile_write_routes_reject_foreign_origin(isolated_profile, path, body, headers):
    app = FastAPI()
    prof_mod.register_profile_routes(app)
    client = TestClient(app)
    resp = client.post(path, json=body, headers=headers)
    assert resp.status_code == 403
    assert resp.headers["Cache-Control"] == "no-store"


def test_monitor_redacts_secrets_and_saves_atomically(tmp_path, monkeypatch):
    mon_file = tmp_path / "monitor.json"
    monkeypatch.setattr(mon_mod, "MONITOR_FILE", mon_file)
    mon = mon_mod.Monitor()

    leaked = (
        "Authorization: Bearer sk-live-secret-99999 failed at "
        "https://alice:topsecretpass@api.example.com/v1?api_key=MYKEY123&token=TOK456&q=ok"
    )
    mon.record_llm_call("gpt-test", 120.0, False, error=leaked)
    mon.record_error("HTTPError", leaked, context="GET https://u:p@host/x?secret=HIDE99")
    mon._save()

    exported = mon.export_logs_text()
    logs_blob = json.dumps(mon.get_logs(), ensure_ascii=False)
    errors_blob = json.dumps(mon.errors_view(), ensure_ascii=False)
    for secret in ("sk-live-secret-99999", "topsecretpass", "MYKEY123", "TOK456", "HIDE99"):
        assert secret not in exported
        assert secret not in logs_blob
        assert secret not in errors_blob
    assert "q=ok" in exported

    saved = json.loads(mon_file.read_text(encoding="utf-8"))
    assert saved["counters"]["llm_errors"] == 1
    assert not list(tmp_path.glob("*.tmp"))


def test_monitor_routes_offload_and_guard_origin(tmp_path, monkeypatch):
    monkeypatch.setattr(mon_mod, "MONITOR_FILE", tmp_path / "monitor.json")
    mon = mon_mod.Monitor()
    monkeypatch.setattr(mon_mod, "_monitor", mon)

    app = FastAPI()
    mon_mod.register_monitor_routes(app)
    client = TestClient(app)

    for method, path in (("GET", "/api/monitor/export/logs"), ("POST", "/api/monitor/save")):
        r = client.request(method, path, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        assert r.headers["Cache-Control"] == "no-store"

    ok_exp = client.get("/api/monitor/export/logs")
    assert ok_exp.status_code == 200
    assert ok_exp.headers["Cache-Control"] == "no-store"

    called_threads = []
    owner = threading.get_ident()
    orig_health = mon.health
    monkeypatch.setattr(mon, "health", lambda: (called_threads.append(threading.get_ident()), orig_health())[1])
    ep = next(r.endpoint for r in app.routes if getattr(r, "path", None) == "/api/monitor/health")
    asyncio.run(ep())
    assert called_threads and owner not in called_threads
