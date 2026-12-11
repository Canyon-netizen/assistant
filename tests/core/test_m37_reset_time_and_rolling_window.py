"""离线验证精确恢复时间、首用窗口和被动解锁。"""
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from functools import partial
from types import SimpleNamespace
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import budget_relay_api, im_bot_gateway
from core import model_relay, quota_command_center, runtime_relay_client, usage_analytics
from core.budget_governor import BudgetGovernor
from core.model_relay import ModelRelayRouter, classify_relay_error, parse_reset_time
from core.runtime_relay_client import RelayBudgetLLMClient, _CallRouter

TZ = ZoneInfo("Asia/Shanghai")
BASE = datetime(2026, 12, 3, 18, 0, tzinfo=TZ)
NOW = BASE.timestamp()
PRIMARY = "minimax_code"
BACKUP = "ollama"
CHAIN = [{"provider": PRIMARY, "model": "minimax"}, {"provider": BACKUP, "model": "qwen"}]


def _iso(delta=0):
    return datetime.fromtimestamp(NOW + delta, timezone.utc).isoformat()


@pytest.mark.parametrize(("text", "delta"), [
    ("reset at 2026-12-03T11:30:00Z", 5400),
    ('{"end_time": "2026-12-03T11:30:00z"}', 5400),
    ("2026-12-03T19:30:00+08:00", 5400),
    ("reset at 2026-12-03T19:30:00+0800", 5400),
    ("2026-12-09 12:45", 499500),
    ("2026/12/03 19:30:12", 5412),
    ("2026-12-03 19:30 UTC+8", 5400),
    ("Dec 9, 2026 12:45 PM", 499500),
    ("December 9 at 8:30pm", 527400),
    ("Your limit will reset at 8:30 PM (Asia/Shanghai)", 9000),
    ("Your limit will reset at 8pm (Asia/Shanghai)", 7200),
    ("try again at 01:30", 27000),
    ("retry at 09:30 (PST)", 27000),
    ("将于 19:30 重置", 5400),
    ("将于 20点 重置", 7200),
    ("请于 20点15分 后重试", 8100),
    ("2小时15分钟后重置", 8100),
    ("约 35 分钟后恢复", 2100),
    ("约1.5小时后重置", 5400),
    ("90秒后重试", 90),
    ("3天2小时后恢复", 266400),
    ("try again in 2h 15m", 8100),
    ("resets in 45 minutes", 2700),
    ("retry after 90s", 90),
    ("after 1 hour 30 mins", 5400),
    ("in 3d 4h", 273600),
    ('{"remains_time": 7200000}', 7200),
    ('{"remains_time": "60000s"}', 60000),
    ("remains_time=1250ms", 1.25),
    ("remains_time=180", 180),
    (f'{{"resets_at": {int(NOW + 120)}}}', 120),
    (f"next_reset_at={int((NOW + 120) * 1000)}", 120),
    ('{"end_time": "2026-12-03T19:30:00+08:00"}', 5400),
    ('{"retry_after": 1800}', 1800),
    ("wait_seconds=120", 120),
    ("reset_after_seconds: 60", 60),
    (f"reset_at={int(NOW - 60)}", 30),
    (f"reset_at={int(NOW + 31 * 86400)}", 31 * 86400),
])
def test_parse_error_message(text, delta):
    reset, source = parse_reset_time(text, now_ts=NOW, local_tz=TZ)
    assert reset is not None
    assert reset.tzinfo is timezone.utc
    assert reset.timestamp() == NOW + delta
    assert source == "error_message"


@pytest.mark.parametrize(("header", "value", "delta"), [
    ("Retry-After", "600", 600),
    ("retry-after", format_datetime(BASE.astimezone(timezone.utc) + timedelta(seconds=300), usegmt=True), 300),
    ("X-RateLimit-Reset", str(int(NOW + 900)), 900),
    ("anthropic-ratelimit-unified-5h-reset", str(int((NOW + 1800) * 1000)), 1800),
    ("x-ratelimit-reset-requests", "2h15m30s", 8130),
    ("x-ratelimit-reset-tokens", "45m", 2700),
    ("x-ratelimit-reset-tokens", "1s250ms", 1.25),
    ("x-quota-reset", _iso(120), 120),
    ("x-quota-reset", "2026-12-03T11:30:00.1Z", 5400.1),
])
@pytest.mark.parametrize("nested", [False, True])
def test_parse_headers_take_priority(header, value, delta, nested):
    response = SimpleNamespace(headers={header: value})
    exc = SimpleNamespace(response=response) if nested else response
    assert parse_reset_time('{"retry_after": 30}', exc, now_ts=NOW) == (
        datetime.fromtimestamp(NOW + delta, timezone.utc), "http_header",
    )


@pytest.mark.parametrize("text", [
    "HTTP 402", "HTTP 429", "(2056)", "error: 429 retry", "request at 19:30",
    "request at 19:30. Retry later.", "retry in 429", "HTTP 429: reset_at=429",
    "try again at 2026-12-03T11:30:00+08:00", "reset at Dec 2, 2026 12:45 PM",
    "reset at 2027-12-09 12:45", f"reset_at={int(NOW - 61)}", "retry_after=0.5", "-90秒后重试",
    '{"resets_at": "2026-12-03T11:30:00ZZ"}', "reset at 2026-12-03T19:30:00+08:00Z",
    "reset at 2026-12-03 19:30:00+08:00Z",
])
def test_parse_rejects_unrelated_or_out_of_range_values(text):
    assert parse_reset_time(text, now_ts=NOW, local_tz=TZ) == (None, "")


def test_invalid_header_falls_back_and_long_rate_limit_trips_immediately():
    exc = HTTPError("https://example.invalid", 429, "retry in 25 minutes", {"Retry-After": "bad"}, None)
    fault = classify_relay_error(str(exc), exc=exc, now_ts=NOW)
    assert fault["trip_circuit"] is True
    assert fault["cooldown_s"] == 1500
    assert fault["reset_at_iso"] == _iso(1500)
    assert fault["reset_source"] == "error_message"
    short = classify_relay_error("429 retry in 90s", now_ts=NOW)
    assert short["trip_circuit"] is False
    assert short["cooldown_s"] == 90


class _Clock:
    elapsed = 0

    def time(self):
        return NOW + self.elapsed

    def monotonic(self):
        return 100 + self.elapsed

    def execute(self, router, call):
        return router.execute_with_relay(call, now_fn=self.time, monotonic_fn=self.monotonic)

    def windows(self, router):
        return router.window_states(now_fn=self.time)

    def circuits(self, router):
        return router.circuit_states(monotonic_fn=self.monotonic)


def _attempts():
    calls = []

    def call(provider, model, packet):
        calls.append(provider)
        return provider

    def fail(message):
        def limited(provider, model, packet):
            result = call(provider, model, packet)
            if provider == PRIMARY:
                raise RuntimeError(message)
            return result
        return limited

    return calls, call, fail


def test_exact_cooldown_expires_passively_and_persists_source(tmp_path):
    clock = _Clock()
    path = tmp_path / "relay_circuits.json"
    router = ModelRelayRouter(CHAIN, persist_circuits=True, circuits_path=path)
    calls, call, fail = _attempts()
    assert clock.execute(router, fail("402 25 分钟后恢复"))["active_provider"] == BACKUP
    circuit = clock.circuits(router)[PRIMARY]
    assert circuit["tripped_until"] == NOW + 1500
    assert circuit["tripped_until_iso"] == _iso(1500)
    assert circuit["reset_source"] == "error_message"
    assert json.loads(path.read_text())[PRIMARY]["reset_source"] == "error_message"
    clock.elapsed = 1499
    assert clock.circuits(router)[PRIMARY] == circuit
    clock.elapsed = 1501
    assert clock.circuits(router) == {}
    assert calls == [PRIMARY, BACKUP]
    assert clock.execute(router, call)["active_provider"] == PRIMARY


def test_rolling_window_lifecycle_and_restart(tmp_path, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(model_relay, "time", clock)
    governor = BudgetGovernor(tmp_path)
    router = ModelRelayRouter(CHAIN, governor=governor, persist_circuits=True)
    windows_path = tmp_path / "relay_windows.json"
    calls, call, fail = _attempts()

    window = clock.windows(router)[PRIMARY]
    assert window["state"] == "idle"
    assert window["starts_on_first_use"] is True
    clock.execute(router, fail("HTTP 402"))
    assert clock.windows(router)[PRIMARY] == window
    assert not windows_path.exists()

    clock.elapsed = 3600
    assert clock.execute(_CallRouter(router, CHAIN, governor), call)["active_provider"] == PRIMARY
    window = clock.windows(router)[PRIMARY]
    assert window == {
        "state": "active", "starts_on_first_use": True, "window_hours": 5.0,
        "window_started_at_iso": _iso(3600), "window_ends_at_iso": _iso(21600),
        "remaining_s": 18000, "source": "first_use",
    }
    persisted = windows_path.read_text()
    clock.elapsed += 3600
    clock.execute(router, call)
    assert clock.windows(router)[PRIMARY] == dict(window, remaining_s=14400)
    assert windows_path.read_text() == persisted

    clock.elapsed += 3600
    assert clock.execute(router, fail("HTTP 402"))["active_provider"] == BACKUP
    circuit = clock.circuits(router)[PRIMARY]
    assert circuit["tripped_until"] == NOW + 21600
    assert circuit["reset_source"] == "rolling_5h_window"
    restarted = ModelRelayRouter(CHAIN, governor=governor, persist_circuits=True)
    assert clock.circuits(restarted)[PRIMARY] == circuit
    assert clock.windows(restarted)[PRIMARY] == clock.windows(router)[PRIMARY]

    clock.elapsed = 21600
    before = list(calls)
    assert clock.circuits(restarted) == {}
    assert clock.windows(restarted)[PRIMARY]["state"] == "idle"
    assert json.loads(windows_path.read_text()) == {}
    assert calls == before
    assert clock.execute(restarted, call)["active_provider"] == PRIMARY
    assert clock.windows(restarted)[PRIMARY]["window_started_at_iso"] == _iso(21600)


@pytest.mark.parametrize("reset_in", [7200, 20000])
def test_server_reset_overrides_local_window_and_only_calibrates_nearby(tmp_path, reset_in):
    clock = _Clock()
    router = ModelRelayRouter(CHAIN, governor=BudgetGovernor(tmp_path), persist_circuits=True)
    _, call, fail = _attempts()
    clock.execute(router, call)
    clock.elapsed = 120
    reset_at = clock.elapsed + reset_in
    clock.execute(router, fail(f'HTTP 402 {{"resets_at": {NOW + reset_at}}}'))
    assert clock.circuits(router)[PRIMARY]["tripped_until_iso"] == _iso(reset_at)
    window = clock.windows(router)[PRIMARY]
    if reset_in == 7200:
        assert window["window_ends_at_iso"] == _iso(reset_at)
        assert window["source"] == "error_message"
        assert window["window_started_at_iso"] == _iso(reset_at - 18000)
    else:
        assert window["window_ends_at_iso"] == _iso(18000)
        assert window["source"] == "first_use"


def test_available_telemetry_calibrates_window_without_model_call():
    clock = _Clock()
    router = ModelRelayRouter(CHAIN)
    telemetry = {"minimax_5h": {"available": True, "window_started_at": _iso(-3600)}}
    assert quota_command_center.sync_telemetry_to_relay_router(telemetry, router, now_fn=clock.time) == {}
    assert clock.windows(router)[PRIMARY]["window_ends_at_iso"] == _iso(14400)
    assert clock.windows(router)[PRIMARY]["source"] == "telemetry"
    assert clock.circuits(router) == {}


@pytest.mark.parametrize("succeeds", [False, True])
def test_stream_records_only_after_real_success(tmp_path, monkeypatch, succeeds):
    clock = _Clock()
    governor = BudgetGovernor(tmp_path)
    router = ModelRelayRouter([], governor=governor, persist_circuits=True)
    monkeypatch.setattr(router, "record_provider_use", partial(router.record_provider_use, now_fn=clock.time))
    monkeypatch.setattr(runtime_relay_client, "time", clock)
    monkeypatch.setattr(usage_analytics, "record_usage", lambda **event: None)

    class Upstream:
        def iter_chat_full(self, system, user, **options):
            yield {"text": "开头"}
            if not succeeds:
                raise HTTPError("https://example.invalid", 429, "limited", {"Retry-After": "20000"}, None)
            yield {"done": True, "completion_observed": True}

    client = RelayBudgetLLMClient(Upstream(), PRIMARY, "minimax", router, governor)
    stream = client.iter_chat_full("system", "user")
    assert next(stream)["text"] == "开头"
    assert clock.windows(router)[PRIMARY]["state"] == "idle"
    if succeeds:
        assert list(stream)[0]["done"] is True
        assert clock.windows(router)[PRIMARY]["state"] == "active"
    else:
        with pytest.raises(RuntimeError):
            list(stream)
        assert clock.windows(router)[PRIMARY]["state"] == "idle"
        assert clock.circuits(router)[PRIMARY]["reset_source"] == "http_header"
        assert clock.circuits(router)[PRIMARY]["tripped_until"] == NOW + 20000


def test_budget_status_and_im_display_window_and_cooldown(tmp_path, monkeypatch):
    clock = _Clock()
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    governor = BudgetGovernor(tmp_path)
    chain = [*CHAIN, {"provider": "claude_code", "model": "claude"},
             {"provider": "antigravity_cli", "model": "gemini"}]
    governor.save_relay_settings(chain, [])
    app = FastAPI()
    budget_relay_api.register_budget_relay_routes(app)
    router = app.state.budget_relay_router
    monkeypatch.setattr(router, "circuit_states", partial(router.circuit_states, monotonic_fn=clock.monotonic))
    monkeypatch.setattr(router, "window_states", partial(router.window_states, now_fn=clock.time))
    monkeypatch.setattr(budget_relay_api, "get_runtime_relay_router", lambda: (governor, router))
    _, _, fail = _attempts()
    clock.execute(router, fail("402 retry in 38 minutes"))
    router.record_provider_use("claude_code", now_fn=clock.time)

    monkeypatch.setattr(budget_relay_api, "time", clock)
    monkeypatch.setattr(im_bot_gateway, "time", clock)
    with TestClient(app) as client:
        status = client.get("/api/runtime/budget/status").json()
        policy = client.get("/api/runtime/relay-policy").json()
    assert status["rolling_windows"] == clock.windows(router)
    assert "rolling_windows" not in policy
    assert status["circuit_states"][PRIMARY]["remaining_s"] == 2280
    assert status["circuit_states"][PRIMARY]["reset_source"] == "error_message"
    reply_status, reply = im_bot_gateway._model_order_command("")
    assert reply_status == "ok"
    assert "38 分钟后自动恢复" in reply
    assert im_bot_gateway._format_local_reset_clock(_iso(2280)) + " · 报错提示" in reply
    assert "5h 窗口余 5 小时" in reply
    assert "5h 窗口未激活，首次使用起计时" in reply
    settings = SimpleNamespace(provider=PRIMARY, llm_model="minimax")
    inventory = im_bot_gateway._model_inventory(settings, [], feishu=True)
    assert "38 分钟后自动恢复" in inventory
    assert "5h 窗口余 5 小时" in inventory
