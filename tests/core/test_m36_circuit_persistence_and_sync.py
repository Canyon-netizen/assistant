"""验证运行时熔断跨重启保留，以及配额遥测的生产入口。"""
import json
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import budget_relay_api as relay_api
from app.backend.quota_command_api import register_quota_command_routes
from core import quota_command_center as center
from core.budget_governor import BudgetGovernor
from core.model_relay import ModelRelayRouter
from core.runtime_relay_client import _CallRouter

PRIMARY = "minimax_code"
BACKUP = "ollama"
CHAIN = [
    {"provider": PRIMARY, "model": "minimax"},
    {"provider": BACKUP, "model": "qwen"},
]


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _limit_primary(provider, model, packet):
    if provider == PRIMARY:
        raise RuntimeError("HTTP 402")
    return provider


def test_runtime_restart_skips_persisted_circuit(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    governor = BudgetGovernor(tmp_path)
    governor.save_relay_settings(CHAIN, [])
    _, router = relay_api.get_runtime_relay_router()
    assert router.execute_with_relay(_limit_primary)["active_provider"] == BACKUP
    path = tmp_path / "relay_circuits.json"
    assert _read(path)[PRIMARY] == {
        "reason": "quota_exhausted",
        "failures": 1,
        "tripped_until_iso": router.circuit_states()[PRIMARY]["tripped_until_iso"],
        "external": False,
    }

    monkeypatch.setattr(relay_api, "_RUNTIMES", {})
    _, restarted = relay_api.get_runtime_relay_router()
    assert restarted is not router
    assert restarted.is_circuit_open(PRIMARY)
    attempts = []

    def call(provider, model, packet):
        attempts.append(provider)
        return provider

    assert restarted.execute_with_relay(call)["active_provider"] == BACKUP
    assert attempts == [BACKUP]
    # 初始策略为空，稍后装载同一提供方时也要保留冷却期。
    empty = ModelRelayRouter([], governor=governor, persist_circuits=True)
    empty.replace_chain(CHAIN)
    assert empty.is_circuit_open(PRIMARY)


def test_expired_circuits_removed_on_load_and_during_use(tmp_path):
    path = tmp_path / "custom.json"
    router = ModelRelayRouter(CHAIN, persist_circuits=True, circuits_path=path)
    past = datetime.now(timezone.utc) - timedelta(hours=2)
    router.execute_with_relay(_limit_primary, now_fn=past.timestamp)
    assert PRIMARY in _read(path)
    restarted = ModelRelayRouter(CHAIN, persist_circuits=True, circuits_path=path)
    assert _read(path) == {}
    assert restarted.execute_with_relay(lambda provider, model, packet: provider)["active_provider"] == PRIMARY

    restarted.sync_external_exhaustion(PRIMARY, monotonic_fn=lambda: 10, default_cooldown_s=5)
    assert not restarted.is_circuit_open(PRIMARY, monotonic_fn=lambda: 15)
    assert _read(path) == {}


@pytest.mark.parametrize("contents", ["{", "[]", '{"minimax_code": {"failures": "bad"}}'])
def test_invalid_circuits_are_ignored(tmp_path, contents):
    path = tmp_path / "relay_circuits.json"
    path.write_text(contents, encoding="utf-8")
    router = ModelRelayRouter(CHAIN, governor=BudgetGovernor(tmp_path), persist_circuits=True)
    assert router.circuit_states() == {}
    assert router.execute_with_relay(_limit_primary)["active_provider"] == BACKUP
    assert _read(path)[PRIMARY]["reason"] == "quota_exhausted"


def test_external_clear_and_call_router_persist_shared_state(tmp_path):
    governor = BudgetGovernor(tmp_path)
    path = tmp_path / "relay_circuits.json"
    router = ModelRelayRouter(CHAIN, governor=governor, persist_circuits=True)
    assert router.sync_external_exhaustion(PRIMARY)
    assert _read(path)[PRIMARY]["external"] is True
    assert router.clear_external_exhaustion(PRIMARY)
    assert _read(path) == {}

    call_router = _CallRouter(router, CHAIN, governor)
    assert call_router.execute_with_relay(_limit_primary)["active_provider"] == BACKUP
    assert _read(path)[PRIMARY]["external"] is False
    assert router.is_circuit_open(PRIMARY)
    assert not router.clear_external_exhaustion(PRIMARY)


def test_single_transient_failure_does_not_write(tmp_path):
    path = tmp_path / "relay_circuits.json"
    router = ModelRelayRouter(CHAIN, circuits_path=path, persist_circuits=True)

    def call(provider, model, packet):
        if provider == PRIMARY:
            raise RuntimeError("HTTP 429")
        return provider

    assert router.execute_with_relay(call)["active_provider"] == BACKUP
    assert router.circuit_states()[PRIMARY]["tripped_until_iso"] is None
    assert not path.exists()


@pytest.mark.parametrize("first, second", [
    ("post", "get"),
    ("get", "post"),
])
def test_sync_endpoints_persist_exhaustion_and_recovery(tmp_path, monkeypatch, first, second):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(center, "_quota_knowledge", lambda: None)
    governor = BudgetGovernor(tmp_path)
    governor.save_relay_settings(CHAIN, [])
    reset = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    reached = True
    reads = []

    def read_telemetry():
        reads.append(reached)
        return {
            "minimax_5h": {"available": True, "reached": reached, "next_reset_at": reset},
            **{pool: {"available": False} for pool in center.POOL_IDS if pool != "minimax_5h"},
        }

    monkeypatch.setattr(center, "read_telemetry", read_telemetry)
    app = FastAPI()
    relay_api.register_budget_relay_routes(app)
    register_quota_command_routes(app)
    router = app.state.budget_relay_router
    path = tmp_path / "relay_circuits.json"
    with TestClient(app) as client:
        requests = {
            "post": lambda: client.post("/api/runtime/relay/sync-telemetry"),
            "get": lambda: client.get("/api/quota-center/overview"),
        }
        tripped = requests[first]()
        assert tripped.status_code == 200
        assert router.is_circuit_open(PRIMARY)
        assert _read(path)[PRIMARY]["external"] is True
        if first == "post":
            assert tripped.json()["synced"] == {PRIMARY: "tripped"}
            assert tripped.json()["circuit_states"][PRIMARY]["tripped_until_iso"] == reset
        reached = False
        cleared = requests[second]()
        assert cleared.status_code == 200
        assert not router.is_circuit_open(PRIMARY)
        assert _read(path) == {}
        if second == "post":
            assert cleared.json()["synced"] == {PRIMARY: "cleared"}
            assert cleared.json()["circuit_states"] == {}
    assert reads == [True, False]


def test_sync_throttle_and_probe_failure(tmp_path, monkeypatch):
    router = ModelRelayRouter(CHAIN, governor=BudgetGovernor(tmp_path))
    calls = []

    def sync(*, router):
        calls.append(router)
        if len(calls) == 2:
            raise OSError("quota telemetry unavailable")
        return {PRIMARY: "tripped"}

    monkeypatch.setattr(center, "sync_telemetry_to_relay_router", sync)
    first = relay_api.sync_quota_telemetry_to_router(router)
    assert first["skipped"] is False
    assert first["synced"] == {PRIMARY: "tripped"}
    assert first["synced_at"] > 0
    assert relay_api.sync_quota_telemetry_to_router(router) == {
        "skipped": True, "synced": {}, "circuit_states": {},
    }
    forced = relay_api.sync_quota_telemetry_to_router(router, force=True)
    assert forced["skipped"] is False
    assert forced["synced"] == {}
    assert forced["circuit_states"] == {}
    assert calls == [router, router]


def test_background_worker_syncs_repeatedly_and_stops(tmp_path, monkeypatch):
    router = ModelRelayRouter(CHAIN, governor=BudgetGovernor(tmp_path))
    monkeypatch.setattr(relay_api, "_QUOTA_SYNC_START_DELAY_S", 0)
    calls = []
    repeated = Event()

    def sync(router, *, force):
        calls.append((router, force))
        if len(calls) >= 2:
            repeated.set()

    monkeypatch.setattr(relay_api, "sync_quota_telemetry_to_router", sync)
    worker = relay_api.start_quota_telemetry_sync(router, interval_s=0.01)
    try:
        assert worker.daemon
        assert repeated.wait(timeout=1)
    finally:
        worker.stop()
    assert not worker.is_alive()
    assert all(call == (router, False) for call in calls)


@pytest.mark.parametrize("disabled", [False, True])
def test_lifespan_starts_and_stops_quota_sync(tmp_path, monkeypatch, disabled):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    if disabled:
        monkeypatch.setenv("RA_DISABLE_QUOTA_SYNC", "1")
    else:
        monkeypatch.delenv("RA_DISABLE_QUOTA_SYNC", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    events = []

    class Worker:
        def stop(self):
            events.append("stop")

    def start(router):
        assert router is app.state.budget_relay_router
        events.append("start")
        return Worker()

    monkeypatch.setattr(relay_api, "start_quota_telemetry_sync", start)
    app = FastAPI()
    relay_api.register_budget_relay_routes(app)
    with TestClient(app):
        assert events == ([] if disabled else ["start"])
    assert events == ([] if disabled else ["start", "stop"])
