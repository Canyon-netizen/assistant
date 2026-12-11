"""M10 的预算存储与实际调用入口回归。"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from threading import Event
from time import monotonic, sleep
from urllib.error import HTTPError

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import agent_hub, budget_relay_api, chat, workflows_api
from core.budget_governor import BudgetGovernor, BudgetPolicy, ProviderQuota, StorageCorruptError
from core.generation_provenance import GenerationTrace
from core.model_relay import ModelRelayRouter
from core.runtime_relay_client import BudgetHardStopError, RelayBudgetLLMClient, SutFailClosedError

BUDGET = "/api/runtime/budget"
RELAY = "/api/runtime/relay-policy"
JOBS = "/api/cli-agents/jobs"


class Model:
    provider = "primary"
    model = "current"

    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = []

    def chat_full(self, system, user, **options):
        self.calls.append((system, user, options))
        result = next(self.replies)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, int):
            return {"text": user, "usage": {"total_tokens": result}}
        return result


def make_client(primary, governor, chain=(), **kwargs):
    router = ModelRelayRouter(chain, governor=governor)
    return RelayBudgetLLMClient(primary, "primary", "current", router, governor, **kwargs)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RA_DISABLE_USAGE_ANALYTICS", "1")
    app = FastAPI()
    budget_relay_api.register_budget_relay_routes(app)
    return app


def test_policy_roundtrip_preserves_legacy_quotas_and_chain(runtime):
    governor = runtime.state.budget_governor
    quota = ProviderQuota("primary", cycle_total_tokens=400)
    governor.quota_path.write_text(json.dumps({"provider_quotas": [asdict(quota)]}), encoding="utf-8")
    with TestClient(runtime) as api:
        assert api.get(f"{BUDGET}/policy").json()["active_budget_policy"] == asdict(BudgetPolicy())
        expected = asdict(BudgetPolicy(mode="capped", max_tokens_total=300, role="sut"))
        assert api.put(f"{BUDGET}/policy", json=expected).json() == {
            "status": "ok", "active_budget_policy": expected,
        }
        assert governor.load_quota_pool() == [quota]
        chain = [{"provider": "primary", "model": "current"}]
        assert api.put(RELAY, json={"provider_chain": chain, "provider_quotas": [asdict(quota)]}).is_success
        assert governor.record_provider_usage("PRIMARY", 26).used_tokens == 26
        report = api.get(f"{BUDGET}/status").json()
        assert report["active_budget_policy"] == expected
        assert report["provider_chain"] == chain
        assert report["provider_quotas"][0]["used_tokens"] == 26
        assert report["health"]["primary"] == {"quota_state": "available", "circuit_open": False}
        assert report["relay_audit"] == []
        assert BudgetGovernor(governor.relay_path.parent).load_budget_policy() == BudgetPolicy(**expected)


@pytest.mark.parametrize("body", [
    '{"max_tokens_total":true}',
    '{"max_tokens_total":10.0}',
    '{"max_stagnant_rounds":2.0}',
    '{"max_quota_ratio":true}',
    '{"max_quota_ratio":"0.2"}',
    '{"landing_reserve_ratio":1e999}',
    '{"mode":"capped"}',
    '{"role":"backup"}',
    '{"unexpected":1}',
    '[]',
])
def test_strict_budget_policy_put(runtime, body):
    with TestClient(runtime) as api:
        result = api.put(f"{BUDGET}/policy", content=body, headers={"Content-Type": "application/json"})
        assert result.status_code == 422
    assert not runtime.state.budget_governor.relay_path.exists()


def test_corrupt_saved_budget_is_reported_and_can_be_replaced(runtime):
    governor = runtime.state.budget_governor
    governor.relay_path.write_text(
        '{"provider_chain":[],"provider_quotas":[],"active_budget_policy":{"max_tokens_total":true}}',
        encoding="utf-8",
    )
    with pytest.raises(StorageCorruptError):
        governor.load_budget_policy()
    with TestClient(runtime) as api:
        assert api.get(f"{BUDGET}/policy").status_code == 503
        assert api.get(f"{BUDGET}/status").status_code == 503
        assert api.put(f"{BUDGET}/policy", json={}).is_success
    assert governor.load_budget_policy() == BudgetPolicy()


def test_quota_usage_updates_are_atomic_clamped_and_reset_aware(tmp_path):
    governor = BudgetGovernor(tmp_path / "local")
    governor.relay_path.parent.mkdir()
    assert governor.record_provider_usage("unknown", 10) is None
    assert list(governor.relay_path.parent.iterdir()) == []
    governor.save_quota_pool([
        ProviderQuota("primary", cycle_total_tokens=21),
        ProviderQuota("expired", cycle_total_tokens=100, reset_at_iso="2000-01-01T00:00:00Z"),
    ])
    policy = BudgetPolicy(mode="capped", max_tokens_total=250)
    with ThreadPoolExecutor(max_workers=8) as pool:
        saved = pool.submit(governor.save_budget_policy, policy)
        updates = list(pool.map(lambda _: governor.record_provider_usage("primary", 1), range(20)))
        assert saved.result() == policy
    assert sorted(row.used_tokens for row in updates) == list(range(1, 21))
    assert governor.record_provider_usage("primary", 10**100).used_tokens == 21
    assert governor.record_provider_usage("expired", 20, now_ts=1_700_000_000) is None
    assert governor.record_provider_usage("unknown", 20) is None
    assert governor.load_budget_policy() == policy


def test_caps_and_landing_apply_to_actual_requests_and_stop_even_when_primary_is_cooling(tmp_path):
    governor = BudgetGovernor(tmp_path)
    governor.save_quota_pool([ProviderQuota("primary", cycle_total_tokens=50_000)])
    model = Model(6100, 2500, 1000)
    events = []
    client = make_client(model, governor, [{"provider": "primary", "model": "current"}],
                         budget_policy=BudgetPolicy("capped", max_tokens_total=10_000), on_event=events.append)
    for index in range(3):
        assert client.chat("system", f"step {index}", thinking=True, max_tokens=8000) == f"step {index}"
    assert [options["max_tokens"] for _, _, options in model.calls] == [8000, 2400, 1400]
    assert model.calls[2][2]["thinking"] is False
    assert model.calls[2][2]["reasoning_effort"] == "low"
    assert "当前已进入预算收尾阶段" in model.calls[2][0]
    assert {event["budget_state"]["stage"] for event in events} == {"NORMAL", "CONSERVE", "LANDING"}

    def fail(*args):
        raise RuntimeError("HTTP 402")

    client.router.execute_with_relay(fail)
    with pytest.raises(BudgetHardStopError) as stopped:
        client.chat("system", "fourth step")
    assert stopped.value.budget_decision["stage"] == "HARD_STOP"
    assert len(model.calls) == 3
    assert client.snapshot()["spent_tokens"] == governor.load_quota_pool()[0].used_tokens == 9600
    assert events[-1]["budget_state"]["stage"] == "HARD_STOP"


@pytest.mark.parametrize(("failure", "kind"), [
    (RuntimeError("HTTP 402"), "quota_exhausted"),
    (RuntimeError("HTTP 429"), "rate_limited"),
    (TimeoutError("request timed out"), "transient"),
])
def test_runtime_relay_uses_settings_primary_and_shares_handoff_audit(runtime, failure, kind):
    governor = runtime.state.budget_governor
    router = runtime.state.budget_relay_router
    chain = [{"provider": "backup", "model": "backup-model"}, {"provider": "primary", "model": "old"}]
    governor.save_relay_settings(chain, [ProviderQuota("backup", cycle_total_tokens=100)])
    assert budget_relay_api.get_runtime_relay_router() == (governor, router)
    primary, backup = Model(failure), Model(27)
    client = RelayBudgetLLMClient(
        primary, "primary", "current", router, governor, client_factory=lambda provider, model: backup,
        handoff_context={"frozen_redlines": ["保留已核对引用"]},
    )
    assert client.chat_full("system", "research")["text"] == "research"
    assert primary.calls[0][0] == "system"
    prompt, _, options = backup.calls[0]
    assert prompt.startswith("# 模型接力")
    assert "保留已核对引用" in prompt and "research" in prompt and "system" in prompt
    assert options["max_tokens"] == 100
    assert router.provider_chain == chain
    snapshot = client.snapshot()
    assert snapshot["active_model"] == "backup-model"
    assert snapshot["relay_events"][0]["reason"] == kind
    with TestClient(runtime) as api:
        status = api.get(f"{BUDGET}/status").json()
    assert status["relay_audit"] == snapshot["relay_events"]
    assert status["provider_quotas"][0]["used_tokens"] == 27


def test_sut_stays_on_primary_when_chain_starts_elsewhere(tmp_path):
    primary = Model(RuntimeError("HTTP 429"), RuntimeError("HTTP 429"))
    client = make_client(
        primary, BudgetGovernor(tmp_path), [{"provider": "backup", "model": "b"}],
        budget_policy=BudgetPolicy(role="sut"), client_factory=lambda *_: pytest.fail("SUT 换了模型"),
    )
    for _ in range(3):
        with pytest.raises(SutFailClosedError) as exc:
            client.chat("system", "user")
        assert exc.value.relay_outcome["error_kind"] == "sut_fail_closed"
        assert exc.value.relay_outcome["active_model"] == "current"
    assert len(primary.calls) == 2
    assert client.snapshot()["relay_events"] == []
    assert client.router.circuit_states()["primary"]["tripped_until_iso"]


def test_paid_failed_attempt_can_exhaust_budget_before_backup(tmp_path):
    failure = RuntimeError("HTTP 503")
    failure.usage = {"total_tokens": 98}
    client = make_client(
        Model(failure), BudgetGovernor(tmp_path), [{"provider": "backup", "model": "b"}],
        budget_policy=BudgetPolicy("capped", max_tokens_total=100),
        client_factory=lambda *_: pytest.fail("预算硬停后创建了备用客户端"),
    )
    with pytest.raises(BudgetHardStopError):
        client.chat("system", "user")
    assert client.snapshot()["spent_tokens"] == 98


def test_runtime_skips_unconfigured_custom_candidate_and_builds_installed_cli(tmp_path, monkeypatch):
    from core import cli_agents

    builds = []

    class Cli(Model):
        def __init__(self, provider, model):
            super().__init__(8)
            builds.append((provider, model))

    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/fake/bin")
    monkeypatch.setattr(cli_agents, "CLIAgentClient", Cli)
    chain = [{"provider": "unconfigured", "model": "secretless"}, {"provider": "codex_cli", "model": "custom"}]
    client = make_client(Model(RuntimeError("HTTP 429")), BudgetGovernor(tmp_path), chain)
    assert client.chat("system", "user") == "user"
    assert builds == [("codex_cli", "custom")]
    assert client.snapshot()["active_provider"] == "codex_cli"


def test_reports_sanitized_error_and_keeps_exact_and_estimated_usage(tmp_path, monkeypatch):
    from core import usage_analytics

    ledger = []
    monkeypatch.setattr(usage_analytics, "record_usage", lambda **event: ledger.append(event))
    governor = BudgetGovernor(tmp_path)
    governor.save_quota_pool([ProviderQuota("primary", cycle_total_tokens=400)])
    model = Model({"text": "中文"}, {"text": "ok", "usage": {
        "prompt_tokens": 8, "completion_tokens": 7, "completion_tokens_details": {"reasoning_tokens": 3},
    }}, RuntimeError("failure disclosing sk-12345678901234567890"))
    client = make_client(model, governor)
    assert client.chat("1234", "5678") == "中文"
    assert client.chat("system", "test") == "ok"
    with pytest.raises(RuntimeError, match="模型调用失败") as exc:
        client.chat("system", "test")
    assert "sk-" not in str(exc.value)
    assert [item["usage_source"] for item in ledger] == ["estimated", "exact_api", "estimated"]
    assert [item["thinking_tokens"] for item in ledger] == [0, 3, 0]
    assert ledger[-1]["status"] == "error"
    assert client.snapshot()["spent_tokens"] == governor.load_quota_pool()[0].used_tokens == 19


def test_stream_never_splices_backup_after_first_visible_delta(tmp_path, monkeypatch):
    from core import usage_analytics

    entries = []
    monkeypatch.setattr(usage_analytics, "record_usage", lambda **event: entries.append(event))

    class BrokenStreaming(Model):
        def iter_chat_full(self, system, user, **options):
            yield {"text": "partial"}
            raise RuntimeError("HTTP 429")

    client = make_client(
        BrokenStreaming(), BudgetGovernor(tmp_path), [{"provider": "backup", "model": "b"}],
        client_factory=lambda *_: pytest.fail("流式输出可见后又接力"),
    )
    stream = client.stream("system", "user")
    assert next(stream)["text"] == "partial"
    with pytest.raises(RuntimeError, match="触发限流"):
        next(stream)
    assert client.snapshot()["spent_tokens"] > 0
    row, = entries
    assert row["status"] == "error" and row["output_tokens"] > 0


def test_chat_stream_routes_real_http_429_before_output(runtime, monkeypatch):
    from core import cli_agents
    from skills.router import LLMClient

    class Backup(Model):
        def __init__(self, *, provider, model):
            super().__init__()
            self._runtime_provider = provider
            self.model = model

        def iter_chat_full(self, system, user, *, max_tokens, track_usage, **kwargs):
            assert system.startswith("# 模型接力")
            assert max_tokens > 0 and track_usage is False
            yield {"text": "接手完成", "reported_model": self.model}
            yield {"done": True, "usage": {"total_tokens": 12}}

    def rate_limit(request, **kwargs):
        raise HTTPError(request.full_url, 429, "too many requests", None, None)

    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", rate_limit)
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/fake/bin")
    monkeypatch.setattr(cli_agents, "CLIAgentClient", Backup)
    primary = LLMClient(base_url="https://primary.invalid/v1", api_key="placeholder", model="live")
    primary._runtime_provider = "openai"
    monkeypatch.setattr(chat, "build_llm_client", lambda: (primary, ""))
    runtime.state.budget_governor.save_relay_settings([
        {"provider": "codex_cli", "model": "backup"},
    ], [])
    trace = GenerationTrace()
    events = list(chat.iter_reply_deltas([{"role": "user", "content": "summarize"}], provenance=trace))
    assert events[0]["text"] == "接手完成"
    assert events[-1]["usage"]["total_tokens"] == 12
    assert [(a["provider"], a["status"]) for a in trace.snapshot()["attempts"]] == [
        ("openai", "failed"), ("codex_cli", "complete"),
    ]
    assert runtime.state.budget_relay_router.audit_log[-1]["reason"] == "rate_limited"


def test_chat_settings_are_opt_in_and_saved_sut_fails_closed(runtime, monkeypatch):
    model = Model(RuntimeError("HTTP 429"))
    monkeypatch.setattr(chat, "build_llm_client", lambda: (model, ""))
    assert chat.build_governed_llm_client() == (model, "")
    governor = runtime.state.budget_governor
    governor.save_budget_policy(BudgetPolicy(role="sut"))
    wrapped, _ = chat.build_governed_llm_client()
    assert wrapped.role == "sut"
    _, failure, _ = chat.generate_reply_full([{"role": "user", "content": "request"}])
    assert failure.summary["code"] == "sut_fail_closed"
    assert len(model.calls) == 1


def _workflow_app(runtime, tmp_path, monkeypatch, model, steps):
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "probe.yaml").write_text(
        "name: probe\nsteps:\n" + "".join(f"  - id: step{n}\n    prompt: round{n}\n" for n in range(steps)),
        encoding="utf-8",
    )
    monkeypatch.setattr(workflows_api, "_templates_dir", lambda: templates)
    monkeypatch.setattr(workflows_api, "_registry", lambda: None)
    monkeypatch.setattr(workflows_api, "_hub", lambda: None)
    monkeypatch.setattr(workflows_api, "_llm", lambda: model)
    for name in ("_RUN_PROGRESS", "_RUN_T0", "_RUN_TASK_T0"):
        monkeypatch.setattr(workflows_api, name, {})
    monkeypatch.setattr(workflows_api, "_RUN_ORDER", [])
    workflows_api.register_workflow_routes(runtime)
    return TestClient(runtime)


def test_real_workflow_progress_shows_hard_stop_and_step_failure(runtime, tmp_path, monkeypatch):
    model = Model(610, 250, 100)
    with _workflow_app(runtime, tmp_path, monkeypatch, model, steps=4) as api:
        response = api.post("/api/workflows/probe/run", json={
            "run_id": "paid-run", "budget_policy": {"mode": "capped", "max_tokens_total": 1000},
        })
        assert response.is_success
        report = api.get("/api/workflows/runs/paid-run").json()
    assert report["budget_state"]["stage"] == "HARD_STOP"
    assert report["active_provider"] == "primary" and report["active_model"] == "current"
    assert report["relay_events"] == []
    assert [step["status"] for step in report["steps"]] == ["ok", "ok", "ok", "failed"]
    assert "预算" in report["steps"][3]["error"]
    assert [options["max_tokens"] for _, _, options in model.calls] == [850, 240, 140]


def test_workflow_validates_budget_and_role_and_preserves_plain_status(runtime, tmp_path, monkeypatch):
    model = Model(10)
    with _workflow_app(runtime, tmp_path, monkeypatch, model, steps=1) as api:
        for body in ({"role": "bad"}, {"role": None}, {"budget_policy": []},
                     {"budget_policy": {"max_tokens_total": 5.0}}):
            assert api.post("/api/workflows/probe/run", json=body).status_code == 422
        response = api.post("/api/workflows/probe/run", json={"run_id": "plain-run"})
        assert response.is_success
        status = api.get("/api/workflows/runs/plain-run").json()
    assert not {"budget_state", "relay_events", "active_provider", "active_model"}.intersection(status)
    assert len(model.calls) == 1


def test_workflow_saved_budget_applies_without_request_options(runtime, tmp_path, monkeypatch):
    runtime.state.budget_governor.save_budget_policy(BudgetPolicy("capped", max_tokens_total=100))
    model = Model(97)
    with _workflow_app(runtime, tmp_path, monkeypatch, model, steps=2) as api:
        assert api.post("/api/workflows/probe/run", json={"run_id": "saved-run"}).is_success
        report = api.get("/api/workflows/runs/saved-run").json()
    assert len(model.calls) == 1
    assert report["budget_state"]["stage"] == "HARD_STOP"


def test_async_workflow_publishes_relay_while_backup_is_running(runtime, tmp_path, monkeypatch):
    from core import cli_agents

    entered, release = Event(), Event()

    class Backup(Model):
        def __init__(self, **kwargs):
            super().__init__(7)

        def chat_full(self, system, user, **kwargs):
            entered.set()
            assert release.wait(3)
            assert "# 模型接力" in system
            return super().chat_full(system, user, **kwargs)

    monkeypatch.setattr(cli_agents, "CLIAgentClient", Backup)
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/mock/agent")
    runtime.state.budget_governor.save_relay_settings([
        {"provider": "codex_cli", "model": "backup"},
    ], [])
    model = Model(RuntimeError("HTTP 402"))
    with _workflow_app(runtime, tmp_path, monkeypatch, model, steps=1) as api:
        try:
            response = api.post("/api/workflows/probe/run", json={"run_id": "live-relay", "async": True})
            assert response.json()["status"] == "accepted"
            assert entered.wait(3)
            report = api.get("/api/workflows/runs/live-relay").json()
            assert report["active_provider"] == "codex_cli"
            assert report["active_model"] == "backup"
            assert report["relay_events"][0]["error_kind"] == "quota_exhausted"
        finally:
            release.set()
        deadline = monotonic() + 3
        while monotonic() < deadline:
            report = api.get("/api/workflows/runs/live-relay").json()
            if report["status"] not in ("pending", "running"):
                break
            sleep(0.01)
        assert report["steps"][0]["status"] == "ok"
        assert len(report["relay_events"]) == 1


def _finished(api, key):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        job = api.get(f"{JOBS}/{key}").json()["job"]
        if job["status"] not in ("running", "cancelling"):
            return job
        sleep(0.01)
    pytest.fail("Agent 后台任务超时")


@pytest.mark.parametrize("role", ["orchestrator", "sut"])
def test_cli_job_auto_relay_reuses_full_slot_and_records_quota(runtime, tmp_path, monkeypatch, role):
    governor = runtime.state.budget_governor
    chain = [{"provider": "codex_cli", "model": "codex"},
             {"provider": "minimax_code", "model": "missing"},
             {"provider": "claude_code", "model": "claude-custom"}]
    governor.save_relay_settings(chain, [
        ProviderQuota("codex_cli", cycle_total_tokens=100), ProviderQuota("claude_code", cycle_total_tokens=200),
    ])
    calls = []

    def run(agent, prompt, **options):
        calls.append((agent, prompt, options))
        if agent == "codex_cli":
            return {"ok": False, "output": "private stdout id_token=private-id",
                    "stderr": "HTTP 429 private stderr session_token=private-session", "usage": {"total_tokens": 33}}
        return {"ok": True, "output": "finished", "usage": {"total_tokens": 21}}

    monkeypatch.setattr(agent_hub, "run_agent_task", run)
    monkeypatch.setattr(agent_hub, "find_agent_binary", lambda agent: agent != "minimax_code")
    monkeypatch.setattr(agent_hub, "_collect_git_receipt", lambda path: {
        "changed_files": ["results.md"], "diff_stat": "raw diff metadata",
    })
    monkeypatch.setattr(agent_hub._AgentJobManager, "MAX_ACTIVE_JOBS", 1)
    agent_hub.register_agent_hub_routes(runtime)
    with TestClient(runtime) as api:
        started = api.post(JOBS, json={
            "agent": "codex_cli", "task": 'original task refresh_token="private refresh" client_secret=private-client',
            "workdir": str(tmp_path),
            "auto_relay": True, "role": role,
        }).json()["job"]
        primary = _finished(api, started["job_id"])
        assert primary["status"] == "failed"
        assert "private-id" not in primary["output"] and "private-session" not in primary["stderr"]
        if role == "sut":
            assert primary["relay_status"] == "sut_fail_closed"
            assert "relayed_to_job_id" not in primary
            assert len(calls) == 1
        else:
            backup = _finished(api, primary["relayed_to_job_id"])
            assert backup["status"] == "done"
            assert backup["handoff_from_job_id"] == primary["job_id"]
            assert backup["relay_depth"] == 1 and backup["tried_agents"] == ["codex_cli", "claude_code"]
            assert primary["relay_events"][0]["reason"] == "rate_limited"
            agent, prompt, options = calls[1]
            assert agent == "claude_code" and options["model"] == "claude-custom"
            assert all(value in prompt for value in ("# 模型接力", "results.md", "rate_limited", "original task"))
            assert all(value not in prompt for value in (
                "private refresh", "private-client", "private stdout", "private stderr", "raw diff metadata",
            ))
            assert options["workdir"] == str(tmp_path) and options["allow_write"] is False
        assert api.get(JOBS).json()["active_count"] == 0
    assert [quota.used_tokens for quota in governor.load_quota_pool()] == [33, 0 if role == "sut" else 21]


def test_manual_sut_handoff_pins_agent_model_and_role(runtime, tmp_path, monkeypatch):
    calls = []

    def run(agent, prompt, **options):
        calls.append((agent, options["model"]))
        return {"ok": True, "output": "done"}

    monkeypatch.setattr(agent_hub, "run_agent_task", run)
    monkeypatch.setattr(agent_hub, "find_agent_binary", lambda agent: "/fake/bin")
    monkeypatch.setattr(agent_hub, "_collect_git_receipt", lambda path: {})
    agent_hub.register_agent_hub_routes(runtime)
    with TestClient(runtime) as api:
        source = api.post(JOBS, json={
            "agent": "codex_cli", "task": "research", "workdir": str(tmp_path), "role": "sut", "model": "pinned",
        }).json()["job"]
        _finished(api, source["job_id"])
        handoff = f"{JOBS}/{source['job_id']}/handoff"
        for body in (
            {"target_agent": "claude_code", "model": "pinned"},
            {"target_agent": "codex_cli", "model": "replacement"},
        ):
            refused = api.post(handoff, json=body)
            assert refused.status_code == 409
            assert "科研被测模型" in refused.json()["detail"]
        assert calls == [("codex_cli", "pinned")]
        for body in ({"target_agent": "codex_cli", "model": "pinned"}, {"target_agent": " CODEX_CLI "}):
            response = api.post(handoff, json=body)
            assert response.is_success
            continued = _finished(api, response.json()["job"]["job_id"])
            assert (continued["agent"], continued["model"], continued["role"]) == ("codex_cli", "pinned", "sut")
        assert calls == [("codex_cli", "pinned")] * 3


def test_redact_backup_context_before_packet_construction(tmp_path, monkeypatch):
    from core import model_relay

    primary = Model(RuntimeError("HTTP 429 confidential unfowarded diagnostic"))
    # 非标准格式的配置密钥也必须从接力清除。
    primary.api_key = "opaque-config-credential"
    backup = Model(9)
    contexts = []
    original_packet = model_relay.build_handoff_packet

    def capture_packet(**fields):
        contexts.append(fields)
        return original_packet(**fields)

    monkeypatch.setattr(model_relay, "build_handoff_packet", capture_packet)
    context = {
        "goal": "analysis api_key=goal-value",
        "frozen_redlines": ["keep checks Bearer redline-token"],
        "completed_facts": ['verified "refresh_token":"long refresh value"'],
        "failed_attempts": ["error access_token=attempt-value"],
        "open_queue": ["review id_token=queue-value"],
        "exact_next_action": "continue password='next step value'",
    }
    client = make_client(primary, BudgetGovernor(tmp_path), [{"provider": "backup", "model": "b"}],
                         client_factory=lambda *_: backup, handoff_context=context)
    system = "system sk-abcdef98765 and opaque-config-credential"
    user = "user session_token=user-value and client_secret=\"new value\""
    client.chat(system, user)
    assert primary.calls[0][:2] == (system, user)
    packet_context = json.dumps(contexts[0])
    forwarded = "\n".join(backup.calls[0][:2])
    for value in (
        "goal-value", "redline-token", "long refresh value", "attempt-value", "queue-value",
        "next step value", "sk-abcdef98765", "opaque-config-credential", "user-value", "new value",
        "unfowarded diagnostic",
    ):
        assert value not in packet_context and value not in forwarded
    assert contexts[0]["reason"] == "rate_limited"
    assert contexts[0]["goal"] == "analysis [REDACTED]"
    assert "keep checks [REDACTED]" in forwarded and "user [REDACTED]" in forwarded


@pytest.mark.parametrize("bad_value", [
    "2026-99-99T00:00:00 refresh_token=secret-date-value",
    "2027-01-15T08:01:40ZZ",
    "2027-01-15T08:01:40+00:00Z",
    "2027-01-15T08:01:40Z+00:00",
])
def test_invalid_dates_never_echo_request_values(runtime, tmp_path, monkeypatch, bad_value):
    policy = {"mode": "deadline_explore", "deadline_iso": bad_value}
    with pytest.raises(ValueError, match="须为有效的 ISO-8601") as error:
        BudgetPolicy("deadline_explore", deadline_iso=bad_value)
    assert bad_value not in str(error.value)
    with _workflow_app(runtime, tmp_path, monkeypatch, Model(), steps=1) as api:
        for response in (
            api.put(f"{BUDGET}/policy", json=policy),
            api.post("/api/workflows/probe/run", json={"budget_policy": policy}),
            api.put(RELAY, json={"provider_chain": [], "provider_quotas": [
                {"provider": "primary", "reset_at_iso": bad_value},
            ]}),
        ):
            assert response.status_code == 422
            assert "secret-date-value" not in response.text
            assert "须为有效的 ISO-8601" in response.text


@pytest.mark.parametrize("missing", ["cli", "model"])
def test_missing_primary_relays_from_chat_and_workflow_but_sut_degrades(runtime, tmp_path, monkeypatch, missing):
    from app.backend import config as cfg_mod
    from core import cli_agents

    calls = []

    class Backup(Model):
        def __init__(self, **kwargs):
            super().__init__(8)

        def chat_full(self, system, user, **options):
            calls.append(system)
            return super().chat_full(system, user, **options)

    settings = cfg_mod.config.llm
    monkeypatch.setattr(settings, "provider", "claude_code" if missing == "cli" else "ollama")
    monkeypatch.setattr(settings, "ollama_model", "")
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/fake/bin" if provider == "codex_cli" else None)
    monkeypatch.setattr(cli_agents, "CLIAgentClient", Backup)
    assert chat.build_llm_client()[0] is None

    governor = runtime.state.budget_governor
    governor.save_relay_settings([{"provider": "codex_cli", "model": "backup"}], [])
    wrapped, _ = chat.build_governed_llm_client()
    assert wrapped.chat("system", "chat fallback") == "chat fallback"
    assert wrapped.snapshot()["active_provider"] == "codex_cli"
    assert chat.build_governed_llm_client(role="sut")[0] is None
    governor.save_budget_policy(BudgetPolicy(role="sut"))
    assert chat.build_governed_llm_client()[0] is None
    governor.save_budget_policy(BudgetPolicy())
    with _workflow_app(runtime, tmp_path, monkeypatch, None, steps=1) as api:
        assert api.post("/api/workflows/probe/run", json={"run_id": "missing-primary"}).is_success
        active = api.get("/api/workflows/runs/missing-primary").json()
        assert active["steps"][0]["status"] == "ok" and active["active_provider"] == "codex_cli"
        assert api.post("/api/workflows/probe/run", json={"run_id": "missing-sut", "role": "sut"}).is_success
        sut = api.get("/api/workflows/runs/missing-sut").json()
        assert sut["steps"][0]["status"] == "failed" and "relay_events" not in sut
    assert len(calls) == 2 and all("# 模型接力" in system for system in calls)
    governor.save_relay_settings([], [])
    assert chat.build_governed_llm_client()[0] is None


@pytest.mark.parametrize("backup_available", [False, True])
@pytest.mark.parametrize("streaming", [False, True])
def test_landing_skips_cli_or_stops_for_checkpoint(tmp_path, monkeypatch, backup_available, streaming):
    from core import cli_agents

    class UnboundedCLI(Model):
        pass

    monkeypatch.setattr(cli_agents, "CLIAgentClient", UnboundedCLI)
    primary = UnboundedCLI()
    backup = Model(5)
    chain = [{"provider": "backup", "model": "b"}] if backup_available else []
    client = make_client(primary, BudgetGovernor(tmp_path), chain,
                         budget_policy=BudgetPolicy("capped", max_tokens_total=100),
                         client_factory=lambda *_: backup)
    client.spent_tokens = 88

    def call():
        kwargs = {"thinking": True, "max_tokens": 80}
        if streaming:
            return list(client.iter_chat_full("system", "task", **kwargs))[-1]["text"]
        return client.chat("system", "task", **kwargs)

    if backup_available:
        assert call() == "task"
        system, _, opts = backup.calls[0]
        assert "当前已进入预算收尾阶段" in system
        assert opts["thinking"] is False and opts["max_tokens"] == 12
        assert client.snapshot()["active_provider"] == "backup"
    else:
        with pytest.raises(BudgetHardStopError, match="请保存检查点") as stopped:
            call()
        assert stopped.value.budget_decision["stage"] == "HARD_STOP"
        assert stopped.value.budget_decision["controls"]["allow_call"] is False
    assert primary.calls == []
    assert "primary" not in client.router.circuit_states()


def test_landing_respects_capability_override(tmp_path):
    primary = Model()
    primary.supports_budget_controls = False
    client = make_client(primary, BudgetGovernor(tmp_path), budget_policy=BudgetPolicy("capped", max_tokens_total=100))
    client.spent_tokens = 88
    with pytest.raises(BudgetHardStopError, match="请保存检查点"):
        client.chat("system", "task")
    assert not primary.calls


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_real_sync_clients_preserve_exact_usage_with_nested_reasoning(runtime, monkeypatch, provider):
    import io
    import urllib.request

    from core import usage_analytics
    from skills.router import AnthropicClient, LLMClient

    if provider == "openai":
        usage = {
            "prompt_tokens": 23, "completion_tokens": 11, "total_tokens": 34,
            "completion_tokens_details": {"reasoning_tokens": 4},
        }
        response_json = {"choices": [{"message": {"content": "ok"}}], "usage": usage}
        model = LLMClient(base_url="https://primary.invalid/v1", api_key="fixture", model="current")
    else:
        usage = {
            "input_tokens": 23, "output_tokens": 11, "total_tokens": 34,
            "output_tokens_details": {"reasoning_tokens": 4},
        }
        response_json = {"content": [{"type": "text", "text": "ok"}], "usage": usage}
        model = AnthropicClient(base_url="https://primary.invalid", api_key="fixture", model="current")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(json.dumps(response_json).encode()))
    ledger = []
    monkeypatch.setattr(usage_analytics, "record_usage", lambda **event: ledger.append(event))
    governor = runtime.state.budget_governor
    governor.save_quota_pool([ProviderQuota("primary", cycle_total_tokens=100)])
    client = make_client(model, governor)
    assert client.chat_full("system", "user")["usage"] == usage
    assert client.snapshot()["spent_tokens"] == governor.load_quota_pool()[0].used_tokens == 34
    row, = ledger
    assert (row["input_tokens"], row["output_tokens"], row["thinking_tokens"]) == (23, 7, 4)
    assert row["usage_source"] == "exact_api"


def test_runtime_reads_call_scoped_usage_attribute_without_reusing_it(tmp_path):
    class UsageAttribute(Model):
        def chat_full(self, system, user, **options):
            result = super().chat_full(system, user, **options)
            if user == "first":
                self._last_usage = {"total_tokens": 32}
            return result

    client = make_client(UsageAttribute({"text": "ok"}, {"text": "ok"}), BudgetGovernor(tmp_path))
    assert client.chat_full("sys", "first")["usage"] == {"total_tokens": 32}
    assert "usage" not in client.chat_full("sys", "next")
    assert client.snapshot()["spent_tokens"] == 35


def test_partial_provider_usage_does_not_invent_unreported_counts(tmp_path, monkeypatch):
    from core import usage_analytics

    entries = []
    monkeypatch.setattr(usage_analytics, "record_usage", lambda **event: entries.append(event))
    primary = Model({"text": "answer", "usage": {"output_tokens": 5}})
    client = make_client(primary, BudgetGovernor(tmp_path))
    client.chat("system", "long user prompt")
    row, = entries
    assert (row["input_tokens"], row["output_tokens"], row["usage_source"]) == (0, 5, "exact_api")
    assert client.snapshot()["spent_tokens"] == 5


@pytest.mark.parametrize("streaming", [False, True])
def test_failed_attempt_without_usage_is_logged_once_at_zero_cost(runtime, monkeypatch, streaming):
    from core import usage_analytics

    class FailingStream(Model):
        def iter_chat_full(self, system, user, **options):
            yield {"reported_model": self.model}
            raise RuntimeError("HTTP 429")

    entries = []
    monkeypatch.setattr(usage_analytics, "record_usage", lambda **event: entries.append(event))
    governor = runtime.state.budget_governor
    governor.save_quota_pool([
        ProviderQuota("primary", cycle_total_tokens=100),
        ProviderQuota("backup", cycle_total_tokens=100),
    ])
    primary = FailingStream() if streaming else Model(RuntimeError("HTTP 429"))
    client = make_client(primary, governor, [{"provider": "backup", "model": "b"}], client_factory=lambda *_: Model(7))
    if streaming:
        assert list(client.stream("system", "user"))[-1]["text"] == "user"
    else:
        assert client.chat("system", "user") == "user"
    assert [(entry["software_runtime"], entry["status"]) for entry in entries] == [
        ("primary", "error"), ("backup", "ok"),
    ]
    assert all(entries[0][key] == 0 for key in ("input_tokens", "output_tokens", "thinking_tokens"))
    assert [quota.used_tokens for quota in governor.load_quota_pool()] == [0, 7]
    assert client.snapshot()["spent_tokens"] == 7
