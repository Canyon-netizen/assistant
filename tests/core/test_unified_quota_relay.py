"""统一配额遥测、ModelRelayRouter 熔断与 SuperAgent 接力控制面回归测试。"""
from __future__ import annotations

import json
import shlex
from datetime import datetime, timedelta, timezone
from threading import Event
from time import monotonic

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import budget_relay_api
from app.backend.config import LLMSettings, config
from core import quota_command_center as qcc
from core.budget_governor import BudgetGovernor, ProviderQuota
from core.model_relay import ModelRelayRouter
from core.superagent import PROVIDERS, SuperAgentKernel, WorkerRunOutput

NOW = 1_800_000_000.0


def _iso_after(seconds: float, base: float = NOW) -> str:
    return datetime.fromtimestamp(base + seconds, tz=timezone.utc).isoformat()


def _await_task(kernel: SuperAgentKernel, task_id: str, status: str) -> dict:
    deadline = monotonic() + 5
    pause = Event()
    while monotonic() < deadline:
        task = kernel.get_task(task_id)
        if task["status"] == status:
            return task
        pause.wait(0.01)
    pytest.fail(f"任务未进入 {status}，当前状态：{kernel.get_task(task_id)}")


def test_sync_external_exhaustion_trips_skips_in_relay_and_expires():
    chain = [
        {"provider": "codex_cli", "model": "gpt-6"},
        {"provider": "claude_code", "model": "claude-sonnet"},
    ]
    router = ModelRelayRouter(chain)
    now = NOW
    mono = 100.0

    reset_iso = _iso_after(1800, base=now)
    assert router.sync_external_exhaustion(
        "CODEX_CLI", reset_at_iso=reset_iso, reason="codex_weekly_quota_exhausted",
        now_fn=lambda: now, monotonic_fn=lambda: mono,
    ) is True
    assert router.is_circuit_open("codex_cli", monotonic_fn=lambda: mono) is True

    states = router.circuit_states(monotonic_fn=lambda: mono)
    assert states["codex_cli"]["tripped_until_iso"] == reset_iso
    assert states["codex_cli"]["reason"] == "codex_weekly_quota_exhausted"
    assert states["codex_cli"]["external"] is True

    # 外部耗尽熔断不受 replace_chain 影响
    router.replace_chain([])
    assert router.is_circuit_open("codex_cli", monotonic_fn=lambda: mono) is True
    router.replace_chain(chain)

    calls: list[str] = []

    def invoke(provider: str, model: str, packet):
        calls.append(provider)
        return f"ok:{provider}"

    first = router.execute_with_relay(invoke, now_fn=lambda: now, monotonic_fn=lambda: mono)
    assert first["ok"] is True
    assert first["active_provider"] == "claude_code"
    assert calls == ["claude_code"]
    assert first["handoff_events"][0]["from_provider"] == "codex_cli"
    assert first["handoff_events"][0]["reason"] == "codex_weekly_quota_exhausted"

    # 到达 reset 时间后自动恢复
    mono = 100.0 + 1800.0
    assert router.is_circuit_open("codex_cli", monotonic_fn=lambda: mono) is False
    second = router.execute_with_relay(invoke, now_fn=lambda: now + 1800.0, monotonic_fn=lambda: mono)
    assert second["ok"] is True
    assert second["active_provider"] == "codex_cli"


def test_sync_external_exhaustion_past_reset_and_clear_preserves_runtime_circuit():
    chain = [
        {"provider": "codex_cli", "model": "gpt-6"},
        {"provider": "claude_code", "model": "claude-sonnet"},
    ]
    router = ModelRelayRouter(chain)

    # 先触发一条外部熔断，再传已过期 reset_at_iso -> 清除并返回 False
    assert router.sync_external_exhaustion(
        "codex_cli", reset_at_iso=None, reason="manual_test",
        default_cooldown_s=600, now_fn=lambda: NOW, monotonic_fn=lambda: 10.0,
    ) is True
    assert router.is_circuit_open("codex_cli", monotonic_fn=lambda: 10.0) is True
    assert router.sync_external_exhaustion(
        "codex_cli", reset_at_iso=_iso_after(-10, base=NOW),
        now_fn=lambda: NOW, monotonic_fn=lambda: 11.0,
    ) is False
    assert router.is_circuit_open("codex_cli", monotonic_fn=lambda: 11.0) is False

    # 运行时 402 熔断不应被 clear_external_exhaustion 误删
    def fail_claude(provider, model, packet):
        if provider == "claude_code":
            raise RuntimeError("HTTP 402 insufficient_quota")
        return "ok"

    router.replace_chain([
        {"provider": "claude_code", "model": "claude-sonnet"},
        {"provider": "codex_cli", "model": "gpt-6"},
    ])
    res = router.execute_with_relay(fail_claude, now_fn=lambda: NOW, monotonic_fn=lambda: 20.0)
    assert res["ok"] is True
    assert router.is_circuit_open("claude_code", monotonic_fn=lambda: 20.0) is True
    assert router.clear_external_exhaustion("claude_code") is False
    assert router.is_circuit_open("claude_code", monotonic_fn=lambda: 20.0) is True


def test_quota_telemetry_sync_trips_and_clears_codex_and_minimax(tmp_path):
    router = ModelRelayRouter([])
    now = datetime.now(timezone.utc)
    future_reset = (now + timedelta(hours=2)).isoformat()

    # 真实 probe_minimax_live 在 WAITING_FOR_RESET + quota_exhausted 时返回 reached=True
    (tmp_path / "STATE.json").write_text(
        json.dumps({
            "window_id": 7,
            "phase": "WAITING_FOR_RESET",
            "completion_reason": "quota_exhausted",
            "next_reset_at": future_reset,
        }),
        encoding="utf-8",
    )
    minimax_live = qcc.probe_minimax_live(tmp_path)
    assert minimax_live["available"] is True
    assert minimax_live["reached"] is True

    telemetry = {
        "minimax_5h": minimax_live,
        "codex_weekly": {
            "available": True,
            "used_pct": 100.0,
            "reached": True,
            "next_reset_at": future_reset,
        },
        "antigravity_gemini": {"source": "usage_analytics_db", "calls_7d": 5, "tokens_7d": 100},
    }
    actions = qcc.sync_telemetry_to_relay_router(telemetry, router=router)
    assert actions == {"minimax_code": "tripped", "codex_cli": "tripped"}
    assert router.is_circuit_open("minimax_code") is True
    assert router.is_circuit_open("codex_cli") is True

    # 遥测不可用（available=False）时不会误清外部熔断
    noop = qcc.sync_telemetry_to_relay_router(
        {"codex_weekly": {"available": False}, "minimax_5h": {"available": False}},
        router=router,
    )
    assert noop == {}
    assert router.is_circuit_open("codex_cli") is True

    # 池恢复后解除外部熔断
    recovered = qcc.sync_telemetry_to_relay_router(
        {
            "minimax_5h": {"available": True, "reached": False, "used_pct": 12.0},
            "codex_weekly": {"available": True, "reached": False, "used_pct": 25.0},
        },
        router=router,
    )
    assert recovered == {"minimax_code": "cleared", "codex_cli": "cleared"}
    assert router.is_circuit_open("minimax_code") is False
    assert router.is_circuit_open("codex_cli") is False


def test_resolve_codex_runner_configurable_detectable_and_safe(tmp_path, monkeypatch):
    script = tmp_path / "custom-codex-run.sh"
    script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")

    # 1. 环境变量显式指向存在的文件
    runner, available = qcc.resolve_codex_runner(env={"RA_CODEX_RUNNER": str(script)}, which=lambda _: None)
    assert runner == str(script.resolve())
    assert available is True

    monkeypatch.setenv("RA_CODEX_RUNNER", str(script))
    plan = qcc.build_flush_dispatch_plan("codex_weekly", qcc.default_state(), [])
    exe, _prompt = shlex.split(plan["dispatch_command"])
    assert exe == str(script.resolve())
    assert plan["codex_runner_available"] is True

    # 2. 注入非法换行 / NUL 时安全忽略并回退
    bad_runner, bad_avail = qcc.resolve_codex_runner(
        env={"RA_CODEX_RUNNER": "codex-run.sh\nrm -rf /"},
        which=lambda _: None,
    )
    assert bad_runner == "codex-run.sh"
    assert bad_avail is False

    # 3. PATH 探测成功
    detected, det_avail = qcc.resolve_codex_runner(env={}, which=lambda name: f"/usr/local/bin/{name}")
    assert detected == "/usr/local/bin/codex-run.sh"
    assert det_avail is True

    # 4. 既未配置也不在 PATH 中时返回占位名 + available=False
    fallback, fb_avail = qcc.resolve_codex_runner(env={}, which=lambda _: None)
    assert fallback == "codex-run.sh"
    assert fb_avail is False


def test_superagent_next_provider_unifies_relay_chain_quotas_and_circuits(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RA_DISABLE_USAGE_ANALYTICS", "1")
    monkeypatch.setattr(config, "llm", LLMSettings(provider="ollama"))

    governor, router = budget_relay_api.get_runtime_relay_router()
    kernel = SuperAgentKernel(worker_executor=lambda *a: WorkerRunOutput("ok"))
    try:
        # 1. 未配置接力链时回落默认顺序 PROVIDERS
        task = {"provider": "minimax_code", "attempt": 0, "max_recoveries": 2}
        assert kernel._next_provider(task) == PROVIDERS[1]  # claude_code

        # 外部耗尽 claude_code 时，即使无接力链也跳过已熔断通道
        future_reset = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        router.sync_external_exhaustion("claude_code", reset_at_iso=future_reset, reason="external")
        assert kernel._next_provider(task) == "codex_cli"
        router.clear_external_exhaustion("claude_code")

        # 2. 配置接力链后优先走 BudgetGovernor 接力链顺序
        governor.save_relay_settings(
            [
                {"provider": "openai", "model": "gpt-4o"},  # 当前未配置此 HTTP 提供方
                {"provider": "codex_cli", "model": "gpt-6"},
                {"provider": "antigravity_cli", "model": "gemini-pro"},
                {"provider": "ollama", "model": "qwen3:8b"},
            ],
            [],
        )
        assert kernel._next_provider(task) == "codex_cli"

        # 3. 通过 quota_command_center 同步 codex_weekly 耗尽状态 -> 自动跳过 codex_cli 选 antigravity_cli
        qcc.sync_telemetry_to_relay_router(
            {"codex_weekly": {"available": True, "reached": True, "used_pct": 100.0, "next_reset_at": future_reset}},
        )
        assert kernel._next_provider(task) == "antigravity_cli"

        # budget/status 也能反映外部熔断状态
        app = FastAPI()
        budget_relay_api.register_budget_relay_routes(app)
        status = TestClient(app).get("/api/runtime/budget/status").json()
        assert status["health"]["codex_cli"]["circuit_open"] is True

        # 4. antigravity_cli 在 ProviderQuota 中额度归零 -> 继续跳过选 ollama
        governor.save_relay_settings(
            [
                {"provider": "codex_cli", "model": "gpt-6"},
                {"provider": "antigravity_cli", "model": "gemini-pro"},
                {"provider": "ollama", "model": "qwen3:8b"},
            ],
            [ProviderQuota("antigravity_cli", "Gemini", cycle_total_tokens=1000, used_tokens=1000)],
        )
        assert kernel._next_provider(task) == "ollama"

        # 5. 接力链仅含未配置的 HTTP 提供方时回落默认顺序
        governor.save_relay_settings([{"provider": "openai", "model": "gpt-4o"}], [])
        assert kernel._next_provider(task) == "claude_code"
    finally:
        kernel.close()


@pytest.mark.parametrize("provider", ["openai", "anthropic", "llama_cpp"])
def test_superagent_admits_active_http_provider_and_preserves_relay_order(tmp_path, monkeypatch, provider):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "direct"))
    monkeypatch.setattr(config, "llm", LLMSettings(
        provider=provider, llm_base_url="http://127.0.0.1:11487",
        llm_api_key="loopback-fixture", llm_model="fixture-model",
    ))
    governor, _ = budget_relay_api.get_runtime_relay_router()
    kernel = SuperAgentKernel()
    try:
        assert kernel._initial_provider() == provider
        governor.save_relay_settings([
            {"provider": "codex_cli", "model": "cli-model"},
            {"provider": provider, "model": "fixture-model"},
            {"provider": "ollama", "model": "local-model"},
        ], [])
        task = {"provider": "codex_cli", "attempt": 0, "max_recoveries": 2}
        assert kernel._initial_provider() == "codex_cli"
        assert kernel._next_provider(task, skip_unavailable=True) == provider

        monkeypatch.setattr(config, "llm", LLMSettings(provider="ollama"))
        assert kernel._next_provider(task, skip_unavailable=True) == "ollama"
    finally:
        kernel.close()


def test_superagent_end_to_end_failover_skips_externally_exhausted_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "e2e"))
    monkeypatch.setenv("RA_DISABLE_USAGE_ANALYTICS", "1")

    future_reset = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    _, router = budget_relay_api.get_runtime_relay_router()
    # 预先通过外部熔断屏蔽 claude_code
    router.sync_external_exhaustion("claude_code", reset_at_iso=future_reset, reason="external_quota_exhausted")

    attempted_providers: list[str] = []

    def executor(task, workspace, heartbeat, cancel):
        attempted_providers.append(task.provider)
        if task.provider == "minimax_code":
            raise RuntimeError("HTTP 402 insufficient_quota")
        return WorkerRunOutput("接力完成", "# 接力交付")

    kernel = SuperAgentKernel(worker_executor=executor, max_recoveries=2)
    try:
        task_id, = kernel.dispatch("调研扩散模型进展", auto_split=False)["task_ids"]
        done = _await_task(kernel, task_id, "completed")
        # 跳过已熔断的 claude_code，直接由 codex_cli 接手完成
        assert attempted_providers == ["minimax_code", "codex_cli"]
        assert done["provider"] == "codex_cli"
        # 且 minimax_code 的 402 耗尽已同步写回共享熔断器
        assert router.is_circuit_open("minimax_code") is True
    finally:
        kernel.close()
