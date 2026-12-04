import threading
from types import SimpleNamespace

import pytest

from app.backend import budget_relay_api, chat, config, llm_runtime
from core import cli_agents
from core.budget_governor import BudgetGovernor
from core.model_relay import ModelRelayRouter
from core.subagent_squads import SubagentSquadService, _execute_agent_call


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    settings = SimpleNamespace(
        provider="minimax_code", llm_model="primary-model",
        llm_base_url="", llm_api_key="", ollama_model="",
    )
    monkeypatch.setattr(config, "config", SimpleNamespace(llm=settings))
    governor = BudgetGovernor(tmp_path)
    router = ModelRelayRouter(
        [{"provider": "codex_cli", "model": "backup-model"}], governor=governor,
    )
    monkeypatch.setattr(budget_relay_api, "get_runtime_relay_router", lambda: (governor, router))
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/offline/cli")
    calls = []

    class Client:
        def __init__(self, provider, *, model, timeout=180):
            self.provider = provider
            self.model = model or cli_agents.CLI_AGENT_SPECS[provider]["default_model"]

        def chat_full(self, system, user, *, cancel_event, stream_control=None):
            calls.append((self.provider, system, user))
            if self.provider == "minimax_code":
                assert stream_control.stopped is cancel_event
                raise RuntimeError("HTTP 402: usageLimitExceeded")
            if self.provider == "codex_cli":
                return {"text": "接力回答", "reported_model": "reported-backup",
                        "usage": {"output_tokens": 7}}
            return {"text": "小队汇总" if "接力回答" in user else "独立回答"}

    monkeypatch.setattr(cli_agents, "CLIAgentClient", Client)
    service = SubagentSquadService(tmp_path / "squads.db")
    try:
        yield service, calls
    finally:
        service.close()


@pytest.mark.parametrize("primary_ready", [True, False])
def test_active_agent_records_relay_output(runtime, monkeypatch, primary_ready):
    service, calls = runtime
    if not primary_ready:
        config.config.llm.provider = "openai"
        monkeypatch.setattr(llm_runtime.LLMTarget, "build_client", lambda target: (None, "未配置"))
    agent = service.create_agent("分析员", "分析", model="agent-override")
    run = service.run_agent_sync(agent["agent_id"], "任务")
    assert (run["status"], run["final_output"]) == ("completed", "接力回答")
    message = service.get_run(run["run_id"])["messages"][-1]
    assert (message["provider"], message["model"]) == ("codex_cli", "reported-backup")
    assert message["usage"] == {"output_tokens": 7}
    assert [provider for provider, _, _ in calls] == (
        ["minimax_code", "codex_cli"] if primary_ready else ["codex_cli"]
    )


def test_squad_synthesizes_relayed_member_output(runtime):
    service, _ = runtime
    analyst = service.create_agent("分析员", "分析")
    lead = service.create_agent("队长", "汇总", provider="pi_cli")
    squad = service.create_squad(
        "小队", member_agent_ids=[analyst["agent_id"], lead["agent_id"]],
        leader_agent_id=lead["agent_id"],
    )
    run = service.run_squad_sync(squad["squad_id"], "协作任务")
    assert (run["status"], run["final_output"]) == ("completed", "小队汇总")
    messages = service.get_run(run["run_id"])["messages"]
    assert any(msg["provider"] == "codex_cli" and msg["content"] == "接力回答" for msg in messages)
    assert messages[-1]["phase"] == "synthesis"


@pytest.mark.parametrize("provider,mode,output", [
    ("pi_cli", "chat", "独立回答"),
    ("active", "workspace_ro", "工作区回答"),
])
def test_explicit_provider_and_workspace_bypass_governance(runtime, monkeypatch, tmp_path, provider, mode, output):
    def unexpected(**kwargs):
        pytest.fail("此调用不应装配接力客户端")

    def workspace(provider, task, **kwargs):
        assert provider == "minimax_code"
        assert kwargs["allow_write"] is False
        return {"output": "工作区回答"}

    monkeypatch.setattr(chat, "build_governed_llm_client", unexpected)
    monkeypatch.setattr(cli_agents, "run_agent_task", workspace)
    service, _ = runtime
    agent = service.create_agent("执行员", "执行", provider=provider, execution_mode=mode)
    run = service.run_agent_sync(agent["agent_id"], "任务", workdir=str(tmp_path))
    assert (run["status"], run["final_output"]) == ("completed", output)


def test_active_cancel_event_stops_candidate(runtime, monkeypatch):
    service, _ = runtime
    event = threading.Event()
    seen = []

    def cancel(self, system, user, *, cancel_event, stream_control):
        seen.append(self.provider)
        assert cancel_event is event
        cancel_event.set()
        stream_control.check()
        pytest.fail("取消后应抛出 StreamStopped")

    monkeypatch.setattr(cli_agents.CLIAgentClient, "chat_full", cancel)
    agent = service.create_agent("分析员", "分析")
    run = service.run_agent_sync(agent["agent_id"], "任务", cancel_event=event)
    assert (run["status"], run["final_output"], run["error"]) == ("cancelled", "", "")
    assert seen == ["minimax_code"]


def test_relay_from_is_in_call_result(runtime):
    service, _ = runtime
    agent = service.create_agent("分析员", "分析")
    with service._db() as db:
        saved_agent = service._agent(db, agent["agent_id"])
    result = _execute_agent_call(saved_agent, "任务", "", threading.Event())
    assert result["relay_from"] == "minimax_code"
    assert result["provider"] == "codex_cli"
