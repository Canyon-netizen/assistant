"""后端路由完整性、4 个线上路由 Bug 修复、事件循环卸载、懒导入与 GPU Watchdog 竞态回归测试。"""
from __future__ import annotations

import inspect
import logging
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Match

from app.backend import config as cfg_mod
from app.backend import gpu_cluster_api, server
from app.backend.gpu_cluster_api import GpuWatchdogService, _WatchdogConfig

_ROOT = Path(__file__).resolve().parents[3]


def _run_python(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=str(_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_create_app_passes_route_integrity_and_library_is_last():
    app = server.create_app()
    assert app is not None
    assert server.find_route_integrity_issues(app) == []
    server._assert_route_integrity(app)

    priorities = {spec.name: spec.priority for spec in server.MODULE_SPECS}
    assert priorities["library"] == max(priorities.values())
    for paper_mod in ("paper_digest", "paper_synthesis", "paper_import", "paper_add", "paper_duplicates"):
        assert priorities[paper_mod] < priorities["library"]


def test_paper_routes_dispatch_before_library_catchall():
    app = server.create_app()
    assert app is not None
    cases = (
        ("GET", "/api/papers/sample/version/digest", "paper_digest"),
        ("GET", "/api/papers/synthesis/sample", "paper_synthesis"),
        ("POST", "/api/papers/import", "paper_import"),
        ("GET", "/api/papers/duplicates", "paper_duplicates"),
        ("GET", "/api/papers/sample/version", "library"),
    )
    positions = []
    for method, path, module in cases:
        scope = {"type": "http", "method": method, "path": path}
        match = next(
            ((index, route) for index, route in enumerate(app.routes)
             if route.matches(scope)[0] is Match.FULL),
            None,
        )
        assert match is not None, (method, path)
        index, route = match
        assert route.endpoint.__module__ == f"app.backend.{module}", (method, path)
        positions.append(index)

    digest, synthesis, import_route, duplicates, library = positions
    assert digest < synthesis < import_route < library
    assert duplicates < library


def test_route_integrity_detects_duplicates_and_shadowing():
    dup_app = FastAPI()

    @dup_app.get("/api/dup")
    def first():
        return {"v": 1}

    @dup_app.get("/api/dup")
    def second():
        return {"v": 2}

    issues = server.find_route_integrity_issues(dup_app)
    assert any("duplicate route GET /api/dup" in item for item in issues)
    with pytest.raises(RuntimeError, match="duplicate route"):
        server._assert_route_integrity(dup_app)

    shadow_app = FastAPI()

    @shadow_app.get("/api/items/{name}")
    def item_by_name(name: str):
        return {"name": name}

    @shadow_app.get("/api/items/overview")
    def items_overview():
        return {"overview": True}

    shadow_issues = server.find_route_integrity_issues(shadow_app)
    assert any("shadowed route" in item and "/api/items/overview" in item for item in shadow_issues)
    with pytest.raises(RuntimeError, match="shadowed route"):
        server._assert_route_integrity(shadow_app)

    # 同样覆盖 APIRouter（FastAPI include_router 生成的嵌套路由）内的遮蔽检测
    from fastapi import APIRouter

    router_app = FastAPI()
    router = APIRouter(prefix="/api/nested")

    @router.get("/{item_id}")
    def nested_by_id(item_id: str):
        return {"item_id": item_id}

    @router.get("/summary")
    def nested_summary():
        return {"summary": True}

    router_app.include_router(router)
    nested_issues = server.find_route_integrity_issues(router_app)
    assert any("shadowed route" in item and "/api/nested/summary" in item for item in nested_issues)


def test_telemetry_skills_overview_not_shadowed_by_name_route(monkeypatch):
    from telemetry import skill_monitor

    class _FakeMonitor:
        def get_overview(self):
            return {"total_calls": 42, "unique_skills": 3}

        def get_stats(self, name: str):
            return {"calls": 7, "skill_marker": name}

        def get_top_skills(self, limit: int = 10):
            return []

        def get_slowest_skills(self, limit: int = 10):
            return []

    monkeypatch.setattr(skill_monitor, "get_skill_monitor", lambda: _FakeMonitor())
    client = TestClient(server.create_app())

    overview = client.get("/api/telemetry/skills/overview")
    assert overview.status_code == 200
    body = overview.json()
    assert body["status"] == "ok"
    assert body["total_calls"] == 42
    assert "skill_marker" not in body

    named = client.get("/api/telemetry/skills/arxiv_search")
    assert named.status_code == 200
    assert named.json()["skill_marker"] == "arxiv_search"


def test_skill_info_missing_returns_404_json_response(monkeypatch):
    from skills import router_registry

    class _FakeReg:
        def get_metadata(self, name: str):
            if name == "known_skill":
                return {"name": "known_skill", "description": "ok"}
            return {"error": f"Skill '{name}' not found"}

    monkeypatch.setattr(router_registry, "init_router_registry", lambda: _FakeReg())
    client = TestClient(server.create_app())

    missing = client.get("/api/skills/info/__missing_skill__")
    assert missing.status_code == 404
    data = missing.json()
    assert isinstance(data, dict)
    assert "not found" in data["error"]

    ok = client.get("/api/skills/info/known_skill")
    assert ok.status_code == 200
    assert ok.json() == {"name": "known_skill", "description": "ok"}


def test_skill_list_details_are_opt_in(monkeypatch):
    from skills import router_registry

    registry = router_registry.SkillRouterRegistry()
    registry.register("json_format", lambda: {}, {"description": "格式化 JSON"})
    monkeypatch.setattr(router_registry, "init_router_registry", lambda: registry)
    client = TestClient(server.create_app())
    item = {"name": "json_format", "category": "data"}

    assert client.get("/api/skills/list").json() == {"count": 1, "skills": [item]}
    assert client.get("/api/skills/list?details=true").json() == {
        "count": 1,
        "skills": [{**item, "description": "格式化 JSON"}],
    }


def test_locales_reads_real_language_from_settings(monkeypatch):
    cfg = cfg_mod.default_config()
    cfg.general.language = "en-US"
    monkeypatch.setattr(cfg_mod, "config", cfg)

    client = TestClient(server.create_app())
    resp = client.get("/api/locales")
    assert resp.status_code == 200
    assert resp.json()["current"] == "en-US"

    cfg.general.language = "zh-CN"
    resp2 = client.get("/api/locales")
    assert resp2.status_code == 200
    assert resp2.json()["current"] == "zh-CN"


def test_search_passes_clamped_top_k_to_memory(monkeypatch):
    import core.app as core_app
    from memory import manager as mem_manager

    seen_limits: list[int] = []

    class _FakeMem:
        def search(self, query: str, limit: int = 20):
            seen_limits.append(limit)
            return []

    monkeypatch.setattr(core_app, "build_context", lambda *a, **k: SimpleNamespace(retriever=None))
    monkeypatch.setattr(mem_manager, "MemoryManager", lambda *a, **k: _FakeMem())

    client = TestClient(server.create_app())

    neg = client.get("/search", params={"q": "diffusion", "top_k": -5})
    assert neg.status_code == 200
    assert neg.json()["top_k"] == 5
    assert neg.json()["top_k_clamped"] is True

    huge = client.get("/search", params={"q": "diffusion", "top_k": 99999})
    assert huge.status_code == 200
    assert huge.json()["top_k"] == 200
    assert huge.json()["top_k_clamped"] is True

    assert seen_limits == [5, 200]


def test_health_and_memory_endpoints_offloaded_off_event_loop(monkeypatch, tmp_path):
    from app.backend import health as health_mod
    from memory import manager as mem_manager

    health_threads: list[int] = []
    mem_threads: list[int] = []
    loop_threads: list[int] = []

    class _FakeChecker:
        def __init__(self):
            self.checks = []

        def run_all_sync(self):
            health_threads.append(threading.get_ident())
            return [{"name": "Python 版本", "status": "ok", "message": "ok", "suggestion": None}]

        def summary(self):
            return {"ok": len(self.checks), "warnings": 0, "errors": 0}

    class _FakeMem:
        def stats(self):
            mem_threads.append(threading.get_ident())
            return {"notes": 0}

    monkeypatch.setattr(health_mod, "get_health_checker", lambda: _FakeChecker())
    monkeypatch.setattr(mem_manager, "MemoryManager", lambda *a, **k: _FakeMem())
    monkeypatch.setattr(server, "ensure_data_root", lambda: str(tmp_path))

    app = server.create_app()

    # 确认端点函数本身不是 async def（避免阻塞事件循环）
    route_map = {
        (tuple(sorted(r.methods or ())), r.path): r.endpoint
        for r in app.routes
        if hasattr(r, "path") and hasattr(r, "methods")
    }
    for path in (
        "/api/health",
        "/setup/full-check",
        "/api/memory/stats",
        "/api/memory/search",
        "/api/memory/notes",
    ):
        endpoint = next(ep for (methods, p), ep in route_map.items() if p == path and "GET" in methods)
        assert not inspect.iscoroutinefunction(endpoint), f"{path} should be sync def for threadpool offload"

    async def record_loop(request, call_next):
        loop_threads.append(threading.get_ident())
        return await call_next(request)

    app.middleware("http")(record_loop)
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    assert client.get("/api/memory/stats").status_code == 200

    assert len(health_threads) == 1
    assert len(mem_threads) == 1
    assert health_threads[0] != loop_threads[0]
    assert mem_threads[0] != loop_threads[1]


def test_lazy_imports_eliminate_package_side_effects():
    res = _run_python(
        "import sys; import app.backend.config; "
        "assert 'app.backend.server' not in sys.modules"
    )
    assert res.returncode == 0, res.stderr

    res2 = _run_python(
        "import sys; import app.backend; "
        "assert 'app.backend.server' not in sys.modules; "
        "import app.backend.server as srv; "
        "assert srv._APP_INITIALIZED is False; "
        "from app.backend.server import app; "
        "assert app is not None and srv._APP_INITIALIZED is True; "
        "assert srv.app is app; "
        "from app.backend import create_app, main; "
        "assert callable(create_app) and callable(main)"
    )
    assert res2.returncode == 0, res2.stderr


def test_failed_modules_recorded_and_exposed_in_health(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fail_playbook(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "app.backend" and "playbook_presets" in (fromlist or ()):
            raise ImportError("simulated playbook_presets failure")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fail_playbook)
    app = server.create_app()
    client = TestClient(app)
    health = client.get("/health").json()

    assert health["status"] == "ok"
    assert "playbook_presets" not in health["modules"]
    failed = health["failed_modules"]
    assert any(
        item["name"] == "playbook_presets"
        and item.get("error")
        and "simulated playbook_presets failure" not in item["error"]
        for item in failed
    )


def test_global_exception_handler_emits_trace_id_and_redacts_secrets(caplog):
    app = server.create_app()
    secret_key = "sk-supersecretkey99887766"
    secret_token = "ghp_secretTokenValue12345"

    @app.get("/_test/boom")
    async def boom():
        raise RuntimeError(f"connection failed api_key={secret_key} token={secret_token}")

    client = TestClient(app, raise_server_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="app.backend.server"):
        resp = client.get("/_test/boom")

    assert resp.status_code == 500
    body = resp.json()
    uuid.UUID(body["trace_id"])
    assert body["error_type"] == "RuntimeError"
    assert "网络" in body["suggestion"]
    assert secret_key not in resp.text
    assert secret_token not in resp.text
    assert secret_key not in caplog.text
    assert secret_token not in caplog.text


def test_gpu_cluster_has_no_global_http_middleware_and_keeps_prefix_no_store():
    standalone = FastAPI()
    gpu_cluster_api.register_gpu_cluster_routes(standalone)
    assert standalone.user_middleware == []

    app = server.create_app()
    assert not any(
        getattr(m.kwargs.get("dispatch"), "__name__", "") == "gpu_cluster_no_store"
        for m in app.user_middleware
    )

    for target_app in (standalone, app):
        client = TestClient(target_app)
        for response, expected_status in (
            (client.post("/api/gpu-cluster/nodes"), 405),
            (client.get("/api/gpu-cluster/nonexistent-route"), 404),
            (client.get("/api/gpu-cluster"), 404),
        ):
            assert response.status_code == expected_status
            assert response.headers["cache-control"] == "no-store"

        unrelated = client.get("/api/gpu-cluster-other")
        assert unrelated.status_code == 404
        assert "cache-control" not in unrelated.headers


def test_gpu_watchdog_discards_stale_receipt_when_save_rebuilds_tracker(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))

    gpu_uuid = "GPU-00f90021-a8da-2428-6658-000000000001"
    push_entered = threading.Event()
    release_push = threading.Event()
    recorded_deliveries: list[tuple[str, bool]] = []

    def fake_probe(aliases, cancel):
        return {
            "status": "ok",
            "nodes": [{
                "node_alias": "zju-57",
                "status": "ok",
                "gpus": [{
                    "uuid": gpu_uuid,
                    "index": 0,
                    "name": "NVIDIA RTX 6000D",
                    "memory_used_mib": 8192,
                    "memory_total_mib": 85651,
                    "utilization_gpu": 0,
                    "temperature_gpu": 45,
                }],
                "apps": [{"pid": 101, "gpu_uuid": gpu_uuid, "process_name": "python", "is_own": True}],
                "own_pids": [101],
                "own_gpu_uuids": [gpu_uuid],
                "own_fast_gpu_uuids": [gpu_uuid],
                "owner_complete": True,
                "unknown_owner_pids": [],
                "zero_util_alerts": [{
                    "gpu_uuid": gpu_uuid,
                    "pids": [101],
                    "involves_own": True,
                    "owner_unknown": False,
                }],
            }],
            "summary": {"probed_nodes": 1, "failed_nodes": 0, "banned_nodes": 0},
        }

    def slow_push(title, body, *, severity, cancel):
        push_entered.set()
        assert release_push.wait(timeout=5)
        return {"status": "ok", "sent": 1, "failed": 0}

    service = GpuWatchdogService(fake_probe, slow_push, lambda: ["feishu"])
    service.save(_WatchdogConfig(enabled=False, consecutive_checks=1, aliases=["zju-57"]))

    old_tracker = service._tracker
    orig_record_delivery = old_tracker.record_delivery

    def spy_record_delivery(event, *, delivered, now):
        recorded_deliveries.append((event["gpu_uuid"], delivered))
        return orig_record_delivery(event, delivered=delivered, now=now)

    old_tracker.record_delivery = spy_record_delivery  # type: ignore[method-assign]

    result_box: dict = {}

    def run_check():
        result_box["result"] = service.check_now(dry_run=False)

    worker = threading.Thread(target=run_check)
    worker.start()
    assert push_entered.wait(timeout=3)

    # 在网络推送释放锁期间通过 PUT /watchdog (save) 更改 aliases，触发重建 tracker
    service.save(_WatchdogConfig(enabled=False, consecutive_checks=1, aliases=["zju-99"]))
    assert service._tracker is not old_tracker

    release_push.set()
    worker.join(timeout=5)
    assert not worker.is_alive()

    outcome = result_box["result"]
    assert outcome["status"] == "cancelled"
    assert outcome["notifications"] == []
    assert recorded_deliveries == []

    runtime = service.snapshot()["runtime"]
    assert runtime["recent_notifications"] == []
    assert runtime["active_alert_uuids"] == []
    assert runtime["tracked_idle_count"] == 0
    assert gpu_cluster_api._PREFIX == "/api/gpu-cluster"
