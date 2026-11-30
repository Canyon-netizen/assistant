"""预算门槛、接力边界、本地持久化与 REST 合约。"""
import json
import math
import select
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.budget_relay_api import register_budget_relay_routes
from core import budget_governor
from core.budget_governor import (
    BudgetGovernor, BudgetPolicy, ProviderQuota, StorageCorruptError, evaluate_step_controls,
    resolve_effective_budget,
)
from core.model_relay import ModelRelayRouter, build_handoff_packet, classify_relay_error

CHAIN = [
    {"provider": "claude_code", "model": "first-model"},
    {"provider": "codex_cli", "model": "backup-model"},
]
NOW = 1_800_000_000
DEADLINE = "2027-01-15T08:01:40Z"  # NOW + 100 秒
QUOTA = ProviderQuota("claude_code", "Claude Code", 650_000, 150_000)
POLICY_URL = "/api/runtime/relay-policy"
STATUS_URL = "/api/runtime/budget/status"
EVALUATE_URL = "/api/runtime/budget/evaluate"
SIMULATE_URL = "/api/runtime/relay/simulate"


def test_capped_budget_takes_minimum_with_exact_floor():
    combined = BudgetPolicy("capped", max_tokens_total=200_000, max_quota_ratio=0.20)
    assert resolve_effective_budget(combined, 500_000) == 100_000
    assert resolve_effective_budget(combined, 2_000_000) == 200_000
    assert resolve_effective_budget(combined, 4) == 0
    assert resolve_effective_budget(BudgetPolicy("capped", max_quota_ratio=0.29), 100) == 29
    assert resolve_effective_budget(BudgetPolicy("capped", max_tokens_total=200_000), None) == 200_000
    assert resolve_effective_budget(BudgetPolicy(), None) is None


@pytest.mark.parametrize(("pct", "stage", "thinking", "effort", "branches"), [
    (30, "NORMAL", True, "high", 2),
    (59.999, "NORMAL", True, "high", 2),
    (60, "CONSERVE", True, "medium", 1),
    (70, "CONSERVE", True, "medium", 1),
    (85, "LANDING", False, "low", 1),
    (88, "LANDING", False, "low", 1),
    (95, "HARD_STOP", False, "low", 0),
    (96, "HARD_STOP", False, "low", 0),
    (120, "HARD_STOP", False, "low", 0),
])
def test_stage_controls(pct, stage, thinking, effort, branches):
    spent = round(pct * 1000)
    result = evaluate_step_controls(
        BudgetPolicy("capped", max_tokens_total=100_000), spent_tokens=spent,
        provider_remaining_tokens=500_000, provider_kind="llama_cpp",
    )
    controls = result["controls"]
    assert result["stage"] == stage
    assert result["utilization_pct"] == pytest.approx(min(pct, 100))
    assert result["effective_cap"] == 100_000
    assert result["spent_tokens"] == spent
    assert controls["allow_call"] is (stage != "HARD_STOP")
    assert controls["allow_new_tools"] is thinking
    assert controls["allow_new_branches"] is (stage == "NORMAL")
    assert controls["final_only"] is (stage == "LANDING")
    assert controls["max_parallel_branches"] == branches
    assert controls["thinking"] is thinking
    assert controls["reasoning_effort"] == effort
    assert controls["max_tokens"] <= result["remaining_tokens"]
    assert controls["request_kwargs"]["max_tokens"] == controls["max_tokens"]
    if thinking:
        assert controls["request_kwargs"]["reasoning_budget_tokens"] == controls["thinking_budget_tokens"]
        assert controls["thinking_budget_tokens"] < controls["max_tokens"]
    else:
        assert controls["thinking_budget_tokens"] == 0
        assert "reasoning_budget_tokens" not in controls["request_kwargs"]
    if stage == "HARD_STOP":
        assert controls["max_tokens"] == 0
        assert result["checkpoint"]["spent_tokens"] == spent


def test_provider_quota_bounds_output_even_with_larger_absolute_cap():
    result = evaluate_step_controls(
        BudgetPolicy("capped", max_tokens_total=100_000), spent_tokens=200,
        provider_remaining_tokens=201, provider_kind="claude_code",
    )
    assert result["remaining_tokens"] == result["controls"]["max_tokens"] == 1
    assert result["controls"]["thinking_budget_tokens"] == 0
    assert result["controls"]["adapter_supports_request_limits"] is False
    result = evaluate_step_controls(
        BudgetPolicy("capped", max_quota_ratio=0.2), spent_tokens=0,
        provider_remaining_tokens=None, provider_kind="openai",
    )
    assert result["stage"] == "HARD_STOP"


@pytest.mark.parametrize(("elapsed", "action", "branches"), [
    (100, "accelerate_explore", 3),
    (12.5, "steady", 2),
    (5, "throttle_breadth", 1),
])
def test_deadline_pacing(elapsed, action, branches):
    result = evaluate_step_controls(
        BudgetPolicy("deadline_explore", max_tokens_total=1, deadline_iso=DEADLINE),
        spent_tokens=1000, provider_remaining_tokens=10_000, provider_kind="openai",
        now_ts=NOW, elapsed_s=elapsed, stagnant_rounds=2,
    )
    pacer = result["pacer"]
    assert result["stage"] == "EXPLORE"
    assert result["effective_cap"] == 10_000
    assert pacer["remaining_seconds"] == 100
    assert pacer["landing_reserve_tokens"] == 1000
    assert pacer["target_burn_rate_tps"] == 80
    assert pacer["actual_burn_rate_tps"] == 1000 / elapsed
    assert pacer["pacing_ratio"] == (1000 / elapsed) / 80
    assert pacer["action"] == action
    assert pacer["prune_branch"] is True
    assert result["controls"]["prune_branch"] is True
    assert result["controls"]["max_parallel_branches"] == branches


def test_deadline_landing_reserve_and_expiry():
    options = {"provider_remaining_tokens": 10_000, "provider_kind": "anthropic"}
    policy = BudgetPolicy("deadline_explore", deadline_iso=DEADLINE)
    landing = evaluate_step_controls(policy, spent_tokens=9000, now_ts=NOW, **options)
    assert landing["stage"] == "LANDING"
    assert landing["pacer"]["action"] == "landing_now"
    assert landing["controls"]["request_kwargs"] == {
        "max_tokens": 1000, "thinking": False, "reasoning_effort": "low",
    }
    expired = evaluate_step_controls(policy, spent_tokens=1000, now_ts=NOW + 100, **options)
    assert expired["pacer"]["action"] == "landing_now"
    assert expired["stage"] == "HARD_STOP"
    earlier_reserve = BudgetPolicy("deadline_explore", deadline_iso=DEADLINE, landing_reserve_ratio=0.20)
    before = evaluate_step_controls(earlier_reserve, spent_tokens=7990, now_ts=NOW, **options)
    assert before["stage"] == "CONSERVE"
    assert before["controls"]["max_tokens"] == 10
    assert evaluate_step_controls(earlier_reserve, spent_tokens=8000, now_ts=NOW, **options)["stage"] == "LANDING"


@pytest.mark.parametrize(("remaining", "now", "stage"), [
    pytest.param(1000, NOW, "HARD_STOP", id="quota-empty"),
    pytest.param(10**400 * 100 // 95, NOW, "HARD_STOP", id="at-95-percent"),
    pytest.param(10**401, NOW + 100, "HARD_STOP", id="deadline-expired"),
    pytest.param(10**401, NOW, "EXPLORE", id="finite-active-rates"),
])
def test_deadline_pacing_handles_huge_token_counts(remaining, now, stage):
    result = evaluate_step_controls(
        BudgetPolicy("deadline_explore", deadline_iso=DEADLINE),
        spent_tokens=10**400, provider_remaining_tokens=remaining, provider_kind="openai",
        now_ts=now, elapsed_s=5e-324,
    )
    assert result["stage"] == stage
    pacer = result["pacer"]
    for key in ("target_burn_rate_tps", "actual_burn_rate_tps"):
        assert type(pacer[key]) is float and math.isfinite(pacer[key])
    if stage == "HARD_STOP":
        assert result["controls"]["allow_call"] is False
        assert result["checkpoint"]["spent_tokens"] == 10**400
        assert pacer["pacing_ratio"] is None
        assert pacer["action"] == "landing_now"
    else:
        assert pacer["pacing_ratio"] == sys.float_info.max
        assert pacer["action"] == "throttle_breadth"
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("pattern", [
    "ValueError", "TypeError", "KeyError", "AssertionError", "SyntaxError",
    "pytest failed", "traceback", "schema validation", "assertion failed", "test failed",
])
def test_deterministic_text_takes_precedence_over_status_and_quota(pattern):
    text = f"HTTP 429: {pattern}: usage limit test"
    for status in (None, 402, 429):
        assert classify_relay_error(text, status)["error_kind"] == "deterministic_error"
        assert classify_relay_error(text, status)["failover"] is False


@pytest.mark.parametrize(("message", "status", "kind", "trip", "cooldown", "retry", "failover", "compress"), [
    ("", 402, "quota_exhausted", True, 3600, False, True, False),
    ("insufficient_quota", 429, "quota_exhausted", True, 3600, False, True, False),
    ("配额已用尽", None, "quota_exhausted", True, 3600, False, True, False),
    ("HTTP 429", None, "rate_limited", False, 120, True, True, False),
    ("", 529, "rate_limited", False, 120, True, True, False),
    ("context_length_exceeded", 400, "context_overflow", False, 0, False, True, True),
    ("pytest failed: expected usage limit fixture", None, "deterministic_error", False, 0, False, False, False),
    ("connection reset", None, "transient", False, 0, True, True, False),
    ("unrecognized failure", None, "unknown_error", False, 0, False, False, False),
])
def test_classifies_faults(message, status, kind, trip, cooldown, retry, failover, compress):
    assert classify_relay_error(message, status) == {
        "error_kind": kind, "trip_circuit": trip, "cooldown_s": cooldown,
        "retry_same": retry, "failover": failover, "compress_and_retry": compress,
    }


@pytest.mark.parametrize("limit", [2, 30, 256, 4000])
def test_handoff_packet_bounds_the_full_json_with_multilingual_text(limit):
    packet = build_handoff_packet(
        goal="照原协议继续",
        exact_next_action="重跑 R1",
        frozen_redlines=["固定种子"],
        completed_facts=["重复“事实”\n" * 3000],
        max_chars=limit,
    )
    assert len(json.dumps(packet)) <= limit
    if limit == 4000:
        assert packet["frozen_redlines"] == ["固定种子"]
        assert packet["exact_next_action"] == "重跑 R1"
        assert "重跑 R1" in packet["markdown"]
        assert packet["truncated"] is True


def test_relay_handoff_audit_and_cooldown_expiry():
    router = ModelRelayRouter(CHAIN)
    calls = []
    now = NOW
    elapsed = 0

    def call(provider, model, packet):
        calls.append((provider, model, packet))
        if provider == "claude_code" and now == NOW:
            raise RuntimeError("402 insufficient_quota")
        return "complete"

    first = router.execute_with_relay(
        call, now_fn=lambda: now, monotonic_fn=lambda: elapsed,
        handoff_context={"goal": "复现实验", "frozen_redlines": ["固定种子"], "exact_next_action": "跑 R1"},
    )
    assert first["ok"] is True
    assert first["result"] == "complete"
    assert first["active_provider"] == "codex_cli"
    assert first["active_model"] == "backup-model"
    assert calls[0] == ("claude_code", "first-model", None)
    assert calls[1][2]["exact_next_action"] == "跑 R1"
    assert calls[1][2]["source_provider"] == "claude_code"
    assert calls[1][2]["target_provider"] == "codex_cli"
    assert first["handoff_events"] == router.audit_log == [{
        "from_provider": "claude_code", "to_provider": "codex_cli", "reason": "quota_exhausted",
        "error_kind": "quota_exhausted", "ts": now,
    }]
    assert first["circuit_states"]["claude_code"]["tripped_until"] == NOW + 3600
    expiry = datetime.fromtimestamp(NOW + 3600, tz=timezone.utc).isoformat()
    assert first["circuit_states"]["claude_code"]["tripped_until_iso"] == expiry
    now, elapsed = NOW + 86_400, 3599  # 墙钟前跳不能提前解除熔断。
    blocked = router.execute_with_relay(call, now_fn=lambda: now, monotonic_fn=lambda: elapsed)
    assert blocked["active_provider"] == "codex_cli"
    assert blocked["circuit_states"]["claude_code"]["tripped_until_iso"] == expiry
    assert [call[0] for call in calls] == ["claude_code", "codex_cli", "codex_cli"]
    now, elapsed = NOW - 86_400, 3600  # 墙钟后跳不能延长熔断。
    reopened = router.execute_with_relay(call, now_fn=lambda: now, monotonic_fn=lambda: elapsed)
    assert reopened["active_provider"] == "claude_code"
    assert reopened["handoff_events"] == []
    assert reopened["circuit_states"] == {}


@pytest.mark.parametrize("error", ["402 insufficient_quota", "HTTP 429"])
def test_sut_pauses_and_never_calls_backup(error):
    router = ModelRelayRouter(CHAIN)
    calls = []

    def call(provider, model, packet):
        calls.append(provider)
        raise RuntimeError(error)

    result = router.execute_with_relay(call, role="sut", now_fn=lambda: NOW)
    assert calls == ["claude_code"]
    assert result["ok"] is False
    assert result["paused_for_sut_integrity"] is True
    assert result["checkpoint_recommended"] is True
    assert result["checkpoint"]["model"] == "first-model"
    assert result["provider"] == "claude_code"
    assert result["failover"] is False
    assert result["handoff_events"] == router.audit_log == []


def test_sut_policy_role_and_preexisting_circuit_both_preserve_identity(tmp_path):
    router = ModelRelayRouter(CHAIN, governor=BudgetGovernor(tmp_path))

    def quota_failure(provider, model, packet):
        if provider == "claude_code":
            raise RuntimeError("insufficient_quota")
        return True

    assert router.execute_with_relay(quota_failure, now_fn=lambda: NOW)["ok"]
    result = router.execute_with_relay(
        lambda *args, **kwargs: pytest.fail("不得调用熔断中的 SUT 或备用模型"),
        role="orchestrator", budget_policy=BudgetPolicy(role="sut"), now_fn=lambda: NOW + 1,
        handoff_context={"budget_state": {"provider_remaining_tokens": 100}},
    )
    assert result["paused_for_sut_integrity"] is True
    assert result["handoff_events"] == []


@pytest.mark.parametrize(("error_type", "message"), [
    (ValueError, "fixture contains HTTP 429 insufficient_quota"),
    (RuntimeError, "pytest failed: usage limit test"),
])
def test_deterministic_error_stops_without_changing_circuits(error_type, message):
    router = ModelRelayRouter(CHAIN)
    calls = []
    failure = error_type(message)
    failure.status_code = 429

    def call(provider, model, packet):
        calls.append(provider)
        raise failure

    result = router.execute_with_relay(call, now_fn=lambda: NOW)
    assert calls == ["claude_code"]
    assert result["error_kind"] == "deterministic_error"
    assert result["failover"] is False
    assert result["handoff_events"] == []
    assert result["circuit_states"] == {}


def test_repeated_rate_limits_open_circuit_and_concurrent_success_cannot_clear_it():
    router = ModelRelayRouter(CHAIN)
    started = Event()
    release = Event()

    def late_success(provider, model, packet):
        started.set()
        assert release.wait(timeout=5)
        return True

    def limited(provider, model, packet):
        if provider == "claude_code":
            raise RuntimeError("too many requests")
        return True

    first = router.execute_with_relay(limited, now_fn=lambda: NOW, monotonic_fn=lambda: 0)
    assert first["circuit_states"]["claude_code"]["tripped_until"] == 0
    with ThreadPoolExecutor(max_workers=1) as executor:
        monotonic = 1
        pending = executor.submit(
            router.execute_with_relay, late_success, now_fn=lambda: NOW + 1, monotonic_fn=lambda: monotonic,
        )
        try:
            assert started.wait(timeout=5)
            monotonic = 2
            second = router.execute_with_relay(limited, now_fn=lambda: NOW + 86_400, monotonic_fn=lambda: monotonic)
            circuit = second["circuit_states"]["claude_code"]
            assert circuit["failures"] == 2
            assert circuit["tripped_until"] == NOW + 86_520
        finally:
            release.set()
        assert pending.result(timeout=5)["ok"]
    assert router.circuit_states(monotonic_fn=lambda: 3)["claude_code"] == circuit


def test_rate_limit_window_elapses_even_when_wall_clock_moves_back():
    router = ModelRelayRouter(CHAIN)

    def limited(provider, model, packet):
        if provider == "claude_code":
            raise RuntimeError("HTTP 429")
        return True

    router.execute_with_relay(limited, now_fn=lambda: NOW, monotonic_fn=lambda: 0)
    second = router.execute_with_relay(limited, now_fn=lambda: NOW - 86_400, monotonic_fn=lambda: 120)
    circuit = second["circuit_states"]["claude_code"]
    assert circuit["failures"] == 1
    assert circuit["tripped_until_iso"] is None


def test_router_applies_budget_to_callbacks_and_hard_stop_prevents_model_calls(tmp_path):
    router = ModelRelayRouter(CHAIN, governor=BudgetGovernor(tmp_path))
    policy = BudgetPolicy("capped", max_tokens_total=1000)

    def call(provider, model, packet, *, controls):
        assert controls["thinking"] is False
        assert controls["reasoning_effort"] == "low"
        assert controls["allow_new_tools"] is False
        assert controls["max_tokens"] == 120
        return "完整交付"

    landing = router.execute_with_relay(
        call, budget_policy=policy, now_fn=lambda: NOW,
        handoff_context={"budget_state": {"spent_tokens": 880, "provider_remaining_tokens": 1000}},
    )
    assert landing["ok"] is True
    assert landing["budget"]["stage"] == "LANDING"
    stop = router.execute_with_relay(
        lambda *args, **kwargs: pytest.fail("HARD_STOP 不得调用模型"),
        budget_policy=policy, now_fn=lambda: NOW,
        handoff_context={"budget_state": {"spent_tokens": 950, "provider_remaining_tokens": 1000}},
    )
    assert stop["error_kind"] == "budget_hard_stop"
    assert stop["checkpoint"]["spent_tokens"] == 950


def test_backup_keeps_the_session_cap_and_honors_its_live_quota(tmp_path):
    governor = BudgetGovernor(tmp_path)
    governor.save_quota_pool([QUOTA, ProviderQuota("codex_cli", cycle_total_tokens=80)])
    router = ModelRelayRouter(CHAIN, governor=governor)
    requests = []

    def call(provider, model, packet, *, controls):
        requests.append((provider, controls["max_tokens"]))
        if provider == "claude_code":
            raise RuntimeError("HTTP Error 429")
        return "complete"

    outcome = router.execute_with_relay(
        call, budget_policy=BudgetPolicy("capped", max_quota_ratio=0.20), now_fn=lambda: NOW,
        handoff_context={"budget_state": {"spent_tokens": 88_000}},
    )
    assert outcome["ok"]
    assert outcome["budget"]["effective_cap"] == 100_000
    assert outcome["budget"]["remaining_tokens"] == 12_000
    assert outcome["budget"]["stage"] == "LANDING"
    assert requests == [("claude_code", 12_000), ("codex_cli", 80)]


def test_relay_checkpoints_if_frozen_redlines_cannot_fit():
    router = ModelRelayRouter(CHAIN)
    calls = []

    def call(provider, model, packet):
        calls.append(provider)
        raise ConnectionError()

    outcome = router.execute_with_relay(
        call, now_fn=lambda: NOW, handoff_context={"frozen_redlines": ["硬约束" * 3000]},
    )
    assert calls == ["claude_code"]
    assert outcome["error_kind"] == "handoff_redlines_too_large"
    assert outcome["checkpoint_recommended"] is True
    assert outcome["handoff_events"] == []


@pytest.fixture
def api(monkeypatch, tmp_path):
    root = tmp_path / "new-data-root"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(root))
    app = FastAPI()
    register_budget_relay_routes(app)
    with TestClient(app) as client:
        yield app, client, root


def test_quota_store_does_not_write_on_read_and_round_trips(tmp_path):
    root = tmp_path / "unset"
    governor = BudgetGovernor(root)
    assert governor.load_quota_pool() == []
    assert not root.exists()
    governor.save_quota_pool([QUOTA])
    assert governor.load_quota_pool() == [QUOTA]
    assert json.loads(governor.relay_path.read_text()) == {
        "provider_chain": [], "provider_quotas": [asdict(QUOTA)],
    }
    assert not governor.quota_path.exists()


@pytest.mark.parametrize("interrupted_commit", [False, True])
def test_legacy_quota_fallback_is_read_only_and_ends_after_first_snapshot(tmp_path, interrupted_commit):
    governor = BudgetGovernor(tmp_path)
    rows = [asdict(QUOTA)]
    legacy = json.dumps(
        {"provider_quotas": [], "previous_quotas": rows, "relay_revision": "pending"}
        if interrupted_commit else {"provider_quotas": rows},
    )
    governor.quota_path.write_text(legacy)
    assert governor.load_relay_settings() == ([], [QUOTA])
    assert list(tmp_path.iterdir()) == [governor.quota_path]

    governor.save_relay_settings(CHAIN, [QUOTA])
    new_quota = ProviderQuota("claude_code", cycle_total_tokens=50)
    governor.save_quota_pool([new_quota])
    assert governor.load_relay_settings() == (CHAIN, [new_quota])
    assert governor.quota_path.read_text() == legacy
    governor.quota_path.write_text("{invalid")
    assert governor.load_relay_settings() == (CHAIN, [new_quota])


@pytest.mark.skipif(budget_governor.fcntl is None, reason="需要 POSIX 文件锁")
def test_concurrent_processes_serialize_snapshot_and_quota_updates(tmp_path, monkeypatch):
    governor = BudgetGovernor(tmp_path)
    replacement_chain = CHAIN[::-1]
    replacement_quota = ProviderQuota("codex_cli", cycle_total_tokens=60)
    governor.save_relay_settings(CHAIN, [QUOTA])
    before_replace, release = Event(), Event()
    write_snapshot = budget_governor.atomic_json_write

    def pause_before_full_commit(path, data):
        before_replace.set()
        assert release.wait(timeout=10)
        write_snapshot(path, data)

    monkeypatch.setattr(budget_governor, "atomic_json_write", pause_before_full_commit)
    quota_writer = """
import sys
from core.budget_governor import BudgetGovernor, ProviderQuota, fcntl

flock = fcntl.flock
def observe_lock(handle, flags):
    try:
        flock(handle, flags | fcntl.LOCK_NB)
    except BlockingIOError:
        print('waiting', flush=True)
        flock(handle, flags)
    else:
        raise AssertionError('另一个进程必须持有文件锁')

fcntl.flock = observe_lock
BudgetGovernor(sys.argv[1]).save_quota_pool([ProviderQuota('codex_cli', cycle_total_tokens=75)])
"""
    with ThreadPoolExecutor(max_workers=1) as executor:
        full_write = executor.submit(governor.save_relay_settings, replacement_chain, [replacement_quota])
        assert before_replace.wait(timeout=5)
        with subprocess.Popen(
            [sys.executable, "-c", quota_writer, str(tmp_path)], stdout=subprocess.PIPE, text=True,
        ) as process:
            try:
                try:
                    assert select.select([process.stdout], [], [], 5)[0]
                    assert process.stdout.readline().strip() == "waiting"
                    assert governor.load_relay_settings() == (CHAIN, [QUOTA])
                finally:
                    release.set()
                full_write.result(timeout=5)
                assert process.wait(timeout=5) == 0
            finally:
                if process.poll() is None:
                    process.kill()
    assert governor.load_relay_settings() == (replacement_chain, [ProviderQuota("codex_cli", cycle_total_tokens=75)])
    assert not governor.quota_path.exists()


@pytest.mark.parametrize(("filename", "data"), [
    ("relay_policy.json", b"{invalid"),
    ("relay_policy.json", b"\xff"),
    ("relay_policy.json", b"[" * 2000 + b"]" * 2000),
    ("relay_policy.json", b"{}"),
    ("relay_policy.json", b'{"provider_chain":[{"provider":"codex_cli","model":1}],"provider_quotas":[]}'),
    ("relay_policy.json", b'{"provider_chain":[],"provider_quotas":[{"provider":"codex_cli","label":[] }]}'),
    ("budget_quotas.json", b'{"provider_quotas":[null]}'),
    ("budget_quotas.json", b'{"provider_quotas":[{"provider":"codex_cli","cycle_total_tokens":true}]}'),
    ("budget_quotas.json", b'{"provider_quotas":[{"provider":"codex_cli","used_tokens":2.5}]}'),
    ("budget_quotas.json", b'{"provider_quotas":[{"provider":"codex_cli","cost_per_1m_input":1e999}]}'),
    ("budget_quotas.json", b'{"provider_quotas":[{"provider":"codex_cli","cost_per_1m_output":true}]}'),
    ("budget_quotas.json", None),  # 目录触发 OSError。
])
def test_corrupt_storage_allows_route_registration_and_returns_503(tmp_path, monkeypatch, filename, data):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    path = tmp_path / filename
    if data is None:
        path.mkdir()
    else:
        path.write_bytes(data)
    if filename == "relay_policy.json":
        # 损坏的权威文件必须报告错误，即使旧文件仍然可读。
        (tmp_path / "budget_quotas.json").write_text('{"provider_quotas": []}')
    with pytest.raises(StorageCorruptError, match=filename):
        BudgetGovernor(tmp_path).load_relay_settings()
    app = FastAPI()
    register_budget_relay_routes(app)
    assert app.state.budget_relay_router.provider_chain == []
    with TestClient(app) as client:
        for url in (POLICY_URL, STATUS_URL):
            response = client.get(url)
            assert response.status_code == 503
            assert response.json() == {"detail": "无法读取本地接力策略或额度池"}
        assert client.post(EVALUATE_URL, json={"policy": {}, "provider_kind": "codex_cli"}).status_code == 503


def test_policy_and_status_routes_persist_chain_and_pool(api):
    app, client, root = api
    assert client.get(POLICY_URL).json() == {"provider_chain": [], "circuit_states": {}, "provider_quotas": []}
    assert client.get(STATUS_URL).json()["health"] == {}
    assert not root.exists()
    write = client.put(POLICY_URL, json={"provider_chain": CHAIN, "provider_quotas": [asdict(QUOTA)]})
    assert write.status_code == 200
    assert not (root / "budget_quotas.json").exists()
    policy = json.loads((root / "relay_policy.json").read_text())
    assert policy["provider_chain"] == CHAIN
    assert policy["provider_quotas"] == [asdict(QUOTA)]
    assert client.get(POLICY_URL).json() == write.json()
    assert write.json()["provider_quotas"][0]["remaining_tokens"] == 500_000
    status = client.get(STATUS_URL).json()
    assert status["health"] == {
        "claude_code": {"quota_state": "available", "circuit_open": False},
        "codex_cli": {"quota_state": "unknown", "circuit_open": False},
    }
    assert app.state.budget_relay_router.provider_chain == CHAIN
    reloaded = FastAPI()
    register_budget_relay_routes(reloaded)
    assert reloaded.state.budget_relay_router.provider_chain == CHAIN
    with TestClient(reloaded) as fresh:
        assert fresh.get(POLICY_URL).json() == write.json()


def test_policy_and_status_expose_live_circuits(api):
    app, client, _ = api
    assert client.put(POLICY_URL, json={"provider_chain": CHAIN, "provider_quotas": []}).is_success

    def call(provider, model, packet):
        if provider == "claude_code":
            raise RuntimeError("HTTP 402")
        return True

    app.state.budget_relay_router.execute_with_relay(call)
    assert client.get(POLICY_URL).json()["circuit_states"]["claude_code"]["reason"] == "quota_exhausted"
    assert client.get(STATUS_URL).json()["health"]["claude_code"]["circuit_open"] is True


def test_policy_commit_failure_preserves_last_chain_and_live_quotas(api, monkeypatch):
    app, client, root = api
    assert client.put(POLICY_URL, json={"provider_chain": CHAIN, "provider_quotas": [asdict(QUOTA)]}).is_success
    current = ProviderQuota("claude_code", "Claude Code", 650_000, 200_000)
    BudgetGovernor(root).save_quota_pool([current])
    snapshot = (root / "relay_policy.json").read_bytes()
    writes = []
    with monkeypatch.context() as patch:
        def fail_commit(path, payload):
            writes.append(path.name)
            raise OSError("模拟提交失败")

        patch.setattr(budget_governor, "atomic_json_write", fail_commit)
        replacement = {"provider_chain": CHAIN[::-1], "provider_quotas": []}
        assert client.put(POLICY_URL, json=replacement).status_code == 503
        assert writes == ["relay_policy.json"]
        assert (root / "relay_policy.json").read_bytes() == snapshot
        assert client.get(POLICY_URL).json()["provider_chain"] == CHAIN
        assert BudgetGovernor(root).load_quota_pool() == [current]
        assert app.state.budget_relay_router.provider_chain == CHAIN
    assert client.put(POLICY_URL, json=replacement).status_code == 200
    assert BudgetGovernor(root).load_quota_pool() == []
    assert client.get(POLICY_URL).json()["provider_chain"] == CHAIN[::-1]


def test_budget_evaluate_route_uses_local_snapshot_and_validates_input(api):
    _, client, _ = api
    assert client.put(POLICY_URL, json={"provider_chain": CHAIN, "provider_quotas": [asdict(QUOTA)]}).is_success
    request = {
        "policy": {"mode": "capped", "max_tokens_total": 200_000, "max_quota_ratio": 0.2},
        "provider_kind": "claude_code", "spent_tokens": 88_000,
    }
    response = client.post(EVALUATE_URL, json=request)
    assert response.status_code == 200
    assert response.json()["effective_cap"] == 100_000
    assert response.json()["stage"] == "LANDING"
    assert response.json()["controls"]["thinking"] is False
    timed = client.post(EVALUATE_URL, json={
        "policy": {"mode": "deadline_explore", "deadline_iso": DEADLINE},
        "provider_kind": "openai", "spent_tokens": 1000, "provider_remaining_tokens": 10_000,
        "now_ts": NOW, "elapsed_s": 100, "stagnant_rounds": 2,
    }).json()
    assert timed["pacer"]["action"] == "accelerate_explore"
    assert timed["pacer"]["prune_branch"] is True
    assert client.post(EVALUATE_URL, json={**request, "policy": {"mode": "deadline_explore"}}).status_code == 422
    assert client.post(EVALUATE_URL, json={**request, "spent_tokens": -1}).status_code == 422
    assert client.post(EVALUATE_URL, json={
        **request, "policy": {"mode": "capped", "max_tokens_total": True},
    }).status_code == 422
    assert client.put(POLICY_URL, json={"provider_chain": CHAIN * 2, "provider_quotas": []}).status_code == 422
    assert client.put(POLICY_URL, json={"provider_chain": CHAIN, "provider_quotas": [asdict(QUOTA)] * 2}).status_code == 422


@pytest.mark.parametrize("value", [
    True, float("nan"), float("inf"), pytest.param(10**400, id="huge-int"), "0.3",
])
def test_core_ratios_and_quota_prices_reject_invalid_numbers(value):
    with pytest.raises(ValueError, match="max_quota_ratio"):
        BudgetPolicy(max_quota_ratio=value)
    with pytest.raises(ValueError, match="landing_reserve_ratio"):
        BudgetPolicy(landing_reserve_ratio=value)
    with pytest.raises(ValueError, match="单价"):
        ProviderQuota("codex_cli", cost_per_1m_input=value)


@pytest.mark.parametrize("raw", ["true", "1e999", "NaN"])
@pytest.mark.parametrize("field", [
    "max_quota_ratio", "landing_reserve_ratio", "max_tokens_total", "max_stagnant_rounds",
    "spent_tokens", "provider_remaining_tokens", "now_ts", "elapsed_s",
])
def test_evaluate_rejects_invalid_numbers_with_json_422(api, field, raw):
    _, client, _ = api
    if field.startswith("max_") or field == "landing_reserve_ratio":
        content = f'{{"policy":{{"{field}":{raw}}},"provider_kind":"codex_cli"}}'
    else:
        content = f'{{"policy":{{}},"provider_kind":"codex_cli","{field}":{raw}}}'
    response = client.post(EVALUATE_URL, content=content, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["detail"]


@pytest.mark.parametrize("raw", ["true", "1e999", "NaN"])
@pytest.mark.parametrize("field", ["cycle_total_tokens", "used_tokens", "cost_per_1m_input", "cost_per_1m_output"])
def test_policy_put_rejects_invalid_quota_numbers_with_json_422(api, field, raw):
    _, client, root = api
    content = f'{{"provider_chain":[],"provider_quotas":[{{"provider":"codex_cli","{field}":{raw}}}]}}'
    response = client.put(POLICY_URL, content=content, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["detail"]
    assert not root.exists()


def test_simulate_routes_are_dry_for_both_roles(api):
    app, client, root = api
    assert client.put(POLICY_URL, json={"provider_chain": CHAIN, "provider_quotas": []}).is_success
    files_before = {path.name: path.read_bytes() for path in root.iterdir()}
    request = {"status_code": 402, "handoff_context": {"exact_next_action": "生成交付稿"}}
    orchestrator = client.post(SIMULATE_URL, json={**request, "role": "orchestrator"})
    assert orchestrator.status_code == 200
    result = orchestrator.json()
    assert result["simulated"] and result["ok"]
    assert [call["provider"] for call in result["attempts"]] == ["claude_code", "codex_cli"]
    assert result["attempts"][1]["handoff_packet"]["exact_next_action"] == "生成交付稿"
    sut = client.post(SIMULATE_URL, json={**request, "role": "sut"})
    assert sut.status_code == 200
    assert sut.json()["paused_for_sut_integrity"] is True
    assert len(sut.json()["attempts"]) == 1
    assert sut.json()["handoff_events"] == []
    assert app.state.budget_relay_router.audit_log == []
    assert client.get(POLICY_URL).json()["circuit_states"] == {}
    assert {path.name: path.read_bytes() for path in root.iterdir()} == files_before
