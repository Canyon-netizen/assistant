"""M33 IM 引擎切换和子智能体快捷指令的离线回归。"""

import asyncio
import json
import sys
import threading
from types import SimpleNamespace

import pytest

from app.backend import chat, config, im_bot_gateway as bot, llm, llm_runtime, personal_memory, session
from core import cli_agents
from core.feishu_card_renderer import card_plain_text
from core.im_research_chat import run_im_research_turn


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "config", config.AppConfig())
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(config, "_loaded_llm_keys", config._loaded_llm_keys)
    config.config.llm.provider = "ollama"
    config.config.llm.ollama_model = "qwen3:32b"
    config.config.llm.llm_model = "old-override"
    config.config.llm.llm_base_url = config.config.llm.llm_api_key = ""
    calls = []
    monkeypatch.setattr(llm, "invalidate_llm_status_cache", lambda: calls.append("status"))
    monkeypatch.setattr(llm_runtime, "clear_observations", lambda: calls.append("observations"))
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: None)
    monkeypatch.setattr(cli_agents, "probe_agent", lambda provider: {"installed": True})
    gateway = bot.IMBotGateway()
    gateway.update_config({
        "feishu": {"enabled": True, "allowed_senders": ["owner"], "catchup_missed_messages": False},
        "telegram": {"enabled": True, "allowed_senders": ["42"], "bot_username": "ResearchBot"},
    })
    return gateway, calls


def feishu(text):
    return {
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_id": {"open_id": "owner"}},
            "message": {"chat_id": "room", "message_type": "text", "content": json.dumps({"text": text})},
        },
    }


def send(gateway, text):
    return gateway.handle_polled_update("feishu", feishu(text))


def markdown(reply):
    card = json.loads(reply["delivery"]["content"])
    assert card["schema"] == "2.0" and "header" not in card
    return card_plain_text(card)


def test_model_inventory(offline, monkeypatch):
    gateway, calls = offline
    agents = [
        {"label": "Antigravity CLI", "installed": True, "version": "1.2.3",
         "model_names": [f"gemini-{i}" for i in range(7)]},
        {"label": "Codex CLI", "installed": True, "version": "4.5.6", "model_names": ["codex-cli (本地默认)"]},
        {"label": "MiniMax Code", "installed": False},
        {"label": "Claude Code", "installed": False},
        {"label": "Pi Agent", "installed": False},
        {"label": "Hermes Agent", "installed": False},
    ]
    monkeypatch.setattr(cli_agents, "detect_local_agents", lambda: agents)
    reply = send(gateway, "模型")
    assert reply["status"] == "ok"
    card = reply["card"]
    elements = card["body"]["elements"]
    assert elements[0]["content"] == "**科研助手引擎与模型**"
    panel = elements[-3]
    assert panel["tag"] == "collapsible_panel" and panel["expanded"] is False
    assert panel["header"]["title"]["content"] == "**展开查看全部已发现模型（8 个）**"
    body = card_plain_text({"elements": elements[:-3]})
    assert "**当前生效**<br>Ollama · `qwen3:32b`" in body
    assert "🟢 **Antigravity CLI** · `1.2.3`<br>常用：`gemini-0`、`gemini-1`、`gemini-2`" in body
    assert "🟢 **Codex CLI** · `4.5.6`<br>默认：`codex-cli (本地默认)`" in body
    assert "⚪ 未安装：MiniMax Code、Claude Code、Pi Agent、Hermes Agent" in body
    assert "gemini-3" not in body and "| --- |" not in body
    assert all(f"`gemini-{i}`" in card_plain_text(panel) for i in range(7))
    for example in ("agy", "agy gemini-4-neon-high", "codex", "mcode", "pi", "hermes", "ollama qwen3:8b", "default"):
        assert f"`/model {example}`" in body
    assert not calls and not config.CONFIG_PATH.exists()


@pytest.mark.parametrize(("command", "model", "effective"), [
    ("/model agy", "", "antigravity-cli (本地默认)"),
    ("切换模型 agy gemini-4-neon-high", "gemini-4-neon-high", "gemini-4-neon-high"),
    ("/model gemini-4-carbon-high", "gemini-4-carbon-high", "gemini-4-carbon-high"),
    ("/model default", "", "antigravity-cli (本地默认)"),
])
def test_model_switch_saves_updates_caches_and_footer(offline, command, model, effective):
    gateway, calls = offline
    if command in ("/model gemini-4-carbon-high", "/model default"):
        config.config.llm.provider = "antigravity_cli"
    reply = send(gateway, command)
    assert reply["status"] == "ok"
    assert f"`{effective}`" in markdown(reply)
    assert config.config.llm.provider == "antigravity_cli"
    assert config.config.llm.llm_model == model
    saved = json.loads(config.CONFIG_PATH.read_text())["llm"]
    assert (saved["provider"], saved["llm_model"], saved["ollama_model"]) == (
        "antigravity_cli", model, "qwen3:32b")
    assert calls == ["status", "observations"]
    assert f"Antigravity CLI · {effective}" in reply["footer"]
    assert effective in reply["card"]["body"]["elements"][-1]["content"]


def test_ollama_default_keeps_selected_model_and_cloud_requires_desktop_credentials(offline):
    gateway, _ = offline
    assert send(gateway, "/model ollama qwen3:8b")["status"] == "ok"
    assert send(gateway, "/model default")["status"] == "ok"
    assert config.config.llm.ollama_model == "qwen3:8b"
    config.config.llm.llm_base_url = "https://configured.invalid/v1"
    assert send(gateway, "/model openai gpt-test")["status"] == "unavailable"
    config.config.llm.llm_api_key = "desktop-secret"
    reply = send(gateway, "/model openai gpt-test")
    assert reply["status"] == "ok"
    assert config.config.llm.llm_base_url == "https://configured.invalid/v1"
    assert config.config.llm.llm_api_key == "desktop-secret"
    assert "desktop-secret" not in reply["text"]


def test_unavailable_simulated_and_failed_save_leave_config_unchanged(offline, monkeypatch):
    gateway, calls = offline
    original = config.config.llm
    monkeypatch.setattr(cli_agents, "probe_agent", lambda provider: {
        "installed": provider != "codex_cli", "message": "Codex CLI 未安装",
    })
    reply = send(gateway, "/model codex")
    assert reply["status"] == "unavailable" and "Codex CLI 未安装" in markdown(reply)
    for provider in ("openai", "anthropic", "llama_cpp"):
        reply = send(gateway, f"/model {provider} test-model")
        assert reply["status"] == "unavailable" and "桌面设置" in markdown(reply)
    reply = gateway.dispatch_command("owner", "/model agy demo", channel="feishu", simulate=True)
    assert reply["status"] == "ok" and "离线模拟" in markdown(reply)
    monkeypatch.setattr(config, "save_config", lambda candidate: False)
    assert send(gateway, "/model agy")["status"] == "unavailable"
    assert config.config.llm is original and original.provider == "ollama"
    assert not config.CONFIG_PATH.exists() and not calls


@pytest.mark.parametrize("argument", [
    "agy model\x00name", "agy model\nname", "a" * 201, "unknown model",
    "openai https://example.invalid", "anthropic sk-ant-example", "agy --help",
])
def test_invalid_model_arguments_do_not_save(offline, argument):
    _, calls = offline
    assert bot._model_command(argument)[0] == "invalid"
    assert config.config.llm.provider == "ollama"
    assert not config.CONFIG_PATH.exists() and not calls


class StubSubagentSquadService:
    def __init__(self):
        self.runs = []

    def list_agents(self):
        return [
            SimpleNamespace(agent_id="a-1", name="Paper Reviewer", role="审阅", provider="codex_cli", model="demo",
                            enabled=True),
            SimpleNamespace(agent_id="a-2", name="Disabled", enabled=False),
        ]

    def list_squads(self):
        return [{"squad_id": "s-1", "name": "Review Team", "mode": "parallel", "member_ids": ["a-1"]}]

    def run_agent_sync(self, agent_id, task, *, cancel_event):
        self.runs.append((agent_id, task, cancel_event))
        return {"run_id": "agent-run", "output": "## 审阅结果\n" + "发现需要复核的假设。\n" * 400}

    def run_squad_sync(self, squad_id, goal, *, cancel_event):
        self.runs.append((squad_id, goal, cancel_event))
        return SimpleNamespace(run_id="squad-run", synthesis="**小队综合结论**",
                               contributions=[{"agent_name": "Paper Reviewer", "summary": "核查了论文证据"}])


def test_agent_squad_list_preview_execute_and_split(offline, monkeypatch):
    gateway, _ = offline
    service = StubSubagentSquadService()
    monkeypatch.setattr(bot, "_subagent_squads_service", lambda: service)
    agents = markdown(send(gateway, "智能体"))
    assert all(token in agents for token in ("Paper Reviewer", "审阅", "codex_cli", "demo", "/agent"))
    assert "Disabled" not in agents
    squads = markdown(send(gateway, "小队"))
    assert all(token in squads for token in ("Review Team", "parallel", "Paper Reviewer", "/squad"))
    assert send(gateway, "/agent a-2 test")["status"] == "invalid"
    assert send(gateway, "/squad Review Team")["status"] == "invalid"
    for command in ("/agent a-1 preview", "/squad s-1 preview"):
        assert "离线模拟" in gateway.dispatch_command("owner", command, channel="feishu", simulate=True)["text"]
    assert not service.runs

    cancel = threading.Event()
    token = bot._IM_CANCEL_EVENT.set(cancel)
    try:
        agent = send(gateway, "子智能体 paper reviewer 核查假设")
        squad = send(gateway, "/squad s-1 验证方法")
    finally:
        bot._IM_CANCEL_EVENT.reset(token)
    assert agent["status"] == squad["status"] == "ok"
    assert "agent-run" in markdown(agent)
    assert len(agent["deliveries"]) > 1
    assert sum(markdown(part).count("发现需要复核的假设。") for part in agent["deliveries"]) == 400
    elements = squad["card"]["body"]["elements"]
    body = card_plain_text({"elements": elements[:-3]})
    assert "squad-run" in body and "**小队综合结论**" in body
    assert "核查了论文证据" not in body
    panel = elements[-3]
    assert panel["tag"] == "collapsible_panel" and panel["expanded"] is False
    assert panel["header"]["title"]["content"] == "**查看各成员贡献（1 位）**"
    assert "核查了论文证据" in card_plain_text(panel)
    assert "**成员贡献**" in squad["text"] and "核查了论文证据" in squad["text"]
    assert service.runs == [("a-1", "核查假设", cancel), ("s-1", "验证方法", cancel)]


def test_agent_squad_optional_service_absent(offline, monkeypatch):
    gateway, _ = offline
    monkeypatch.setitem(sys.modules, "core.subagent_squads", None)
    for command, message in (("/agent", "子智能体服务暂未启用。"), ("/squad", "智能体小队服务暂未启用。")):
        reply = send(gateway, command)
        assert reply["status"] == "unavailable"
        assert reply["card"]["body"]["elements"][1]["content"] == message


def test_telegram_commands_run_off_event_loop(offline, monkeypatch):
    gateway, _ = offline
    service = StubSubagentSquadService()
    monkeypatch.setattr(bot, "_subagent_squads_service", lambda: service)
    manager = bot.IMConnectorManager(gateway)
    caller = threading.get_ident()

    def inventory():
        assert threading.get_ident() != caller
        return []

    monkeypatch.setattr(cli_agents, "detect_local_agents", inventory)
    run = bot._ConnectorRun(credentials=("offline-token",))
    sent = []

    async def api(_endpoint, method, *, query=None, payload=None):
        if method == "getUpdates":
            if query["offset"] != 0:
                await asyncio.Event().wait()
            texts = ("/model@ResearchBot", "/agent a-1 检查", "/squad s-1 综合")
            return [
                {"update_id": i, "message": {"from": {"id": 42}, "chat": {"id": -100}, "text": body}}
                for i, body in enumerate(texts, start=1)
            ]
        assert method == "sendMessage"
        sent.append(payload["text"])
        if "小队综合结论" in sent[-1]:
            run.stop.set()

    monkeypatch.setattr(manager, "_telegram_api", api)

    async def exercise():
        await asyncio.wait_for(manager._until_stopped(run.stop, manager._telegram_loop(run)), 3)

    asyncio.run(exercise())
    assert "**当前生效**\nOllama · `qwen3:32b`" in sent[0]
    assert "成员贡献" in sent[-1] and "核查了论文证据" in sent[-1]
    assert len([text for text in sent if text.startswith("子智能体 (")]) > 1
    assert run.next_offset == 4
    assert all(cancel is not None for _, _, cancel in service.runs)


def test_feishu_websocket_stays_responsive_during_model_probe(offline, monkeypatch):
    gateway, _ = offline
    manager = bot.IMConnectorManager(gateway)
    run = bot._ConnectorRun(credentials=("app-id", "app-secret"))
    status_sent = threading.Event()
    cards = []

    def inventory():
        assert status_sent.wait(1), "模型探测期间应能投递其他指令的回复"
        return []

    monkeypatch.setattr(cli_agents, "detect_local_agents", inventory)

    async def exercise():
        delivered = asyncio.Event()

        class Client:
            def __init__(self, *_args, event_handler, **_kwargs):
                self.handler = event_handler

            async def _connect(self):
                asyncio.create_task(self._receive_message_loop())

            async def _receive_message_loop(self):
                for command in ("/model", "/status"):
                    assert self.handler._do_without_validation(json.dumps(feishu(command))) is None
                await delivered.wait()

            async def _ping_loop(self):
                await asyncio.Event().wait()

            async def _disconnect(self):
                pass

        async def discover(url, **kwargs):
            return {"code": 0, "data": {"URL": "wss://offline.invalid"}}

        async def send_card(_run, delivery):
            card = json.loads(delivery["content"])
            cards.append(card)
            if card["body"]["elements"][0]["content"] == "**科研状态**":
                status_sent.set()
            if len(cards) == 2:
                delivered.set()

        monkeypatch.setattr(manager, "_http_fn", discover)
        monkeypatch.setattr(manager, "_feishu_reply", send_card)
        sdk = SimpleNamespace(ws=SimpleNamespace(Client=Client), LogLevel=SimpleNamespace(CRITICAL=50))
        await asyncio.wait_for(manager._feishu_session(run, sdk, SimpleNamespace()), 3)

    asyncio.run(exercise())
    assert len(cards) == 2
    assert cards[0]["body"]["elements"][0]["content"] == "**科研状态**"
    assert cards[1]["schema"] == "2.0"
    assert "**当前生效**" in card_plain_text(cards[1])


def test_im_turn_has_commands_and_live_config_without_probing(offline, monkeypatch, tmp_path):
    config.config.llm.provider = "antigravity_cli"
    config.config.llm.llm_model = "gemini-4-neon-high"
    monkeypatch.setattr(session, "_store", session.SessionStore(tmp_path / "sessions"))
    monkeypatch.setattr(chat, "resolve_web_search", lambda flag: False)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *args, **kwargs: ([], {"state": "ok"}))
    monkeypatch.setattr(personal_memory, "personal_context", lambda: ("", {"state": "unused"}))

    def no_probe(*args):
        pytest.fail("IM 对话上下文无需探测本地 CLI")

    for name in ("detect_local_agents", "probe_agent", "find_agent_binary"):
        monkeypatch.setattr(cli_agents, name, no_probe)
    seen = []

    def stream(messages, **kwargs):
        seen.append(kwargs["context_text"])
        yield {"text": "可通过 /model 查看当前引擎。"}

    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    turn = run_im_research_turn("有哪些引擎和快捷指令？", channel="feishu", chat_id="room", sender_id="owner")
    assert turn["status"] == "ok"
    assert all(token in seen[0] for token in (
        "/model [引擎/模型]", "/agent [名称] [任务]", "/squad [名称] [目标]", "Antigravity CLI (agy)",
        "antigravity_cli）/ gemini-4-neon-high", "桌面设置 → LLM",
    ))


def test_im_agent_and_squad_commands_integrate_with_real_subagent_service(offline, monkeypatch, tmp_path):
    from core import subagent_squads

    gateway, _ = offline
    service = subagent_squads.SubagentSquadService(tmp_path / "subagents.db")
    try:
        a1 = service.create_agent("文献侦察员", "检索相关论文", provider="antigravity_cli", model="gemini-4-neon-high")
        a2 = service.create_agent("方法审稿人", "审视实验漏洞", provider="codex_cli", model="gpt-5.4")
        service.create_squad(
            "审稿小队",
            description="协同评审",
            coordination_mode="parallel_synthesize",
            member_agent_ids=[a1["agent_id"], a2["agent_id"]],
            leader_agent_id=a2["agent_id"],
        )

        def fake_call(agent, prompt, workdir, event, *, timeout=240):
            return {
                "status": "ok",
                "error": "",
                "text": f"[{agent['name']}] 结论：已完成分析",
                "thinking": "",
                "provider": agent["provider"],
                "model": agent["model"],
                "usage": {"total_tokens": 42},
                "elapsed_ms": 15,
            }

        monkeypatch.setattr(subagent_squads, "_execute_agent_call", fake_call)
        monkeypatch.setattr(bot, "_subagent_squads_service", lambda: service)

        listed_squads = send(gateway, "/squad")
        assert listed_squads["status"] == "ok"
        assert "审稿小队" in markdown(listed_squads)
        assert "parallel_synthesize" in markdown(listed_squads)

        agent_reply = send(gateway, "/agent 文献侦察员 梳理近三年评测")
        assert agent_reply["status"] == "ok"
        assert "[文献侦察员] 结论：已完成分析" in markdown(agent_reply)

        squad_reply = send(gateway, "/squad 审稿小队 检查基线对比")
        assert squad_reply["status"] == "ok"
        body = markdown(squad_reply)
        assert "[方法审稿人] 结论：已完成分析" in body
        assert "成员贡献" in body
        assert "文献侦察员" in body
    finally:
        service.close()


@pytest.mark.parametrize(("alias", "provider", "label"), [
    ("pi", "pi_cli", "Pi Agent"), ("pi_cli", "pi_cli", "Pi Agent"),
    ("hermes", "hermes_cli", "Hermes Agent"), ("hermes_cli", "hermes_cli", "Hermes Agent"),
])
def test_model_switch_new_cli_aliases(offline, alias, provider, label):
    gateway, calls = offline
    reply = send(gateway, f"/model {alias} provider/model")
    assert reply["status"] == "ok"
    assert label in markdown(reply)
    saved = json.loads(config.CONFIG_PATH.read_text())["llm"]
    assert (saved["provider"], saved["llm_model"]) == (provider, "provider/model")
    assert calls


def test_model_order_command_persists_relay_chain_and_syncs_primary(offline, monkeypatch):
    from app.backend.budget_relay_api import get_runtime_relay_router

    gateway, _ = offline
    reply = send(gateway, "/model order mcode codex agy")
    assert reply["status"] == "ok"
    body = markdown(reply)
    assert "MiniMax Code" in body and "Codex CLI" in body and "Antigravity CLI" in body

    _, router = get_runtime_relay_router()
    assert [c["provider"] for c in router.provider_chain] == ["minimax_code", "codex_cli", "antigravity_cli"]
    assert config.config.llm.provider == "minimax_code"

    listed = send(gateway, "接力顺序")
    assert listed["status"] == "ok"
    assert "1. **MiniMax Code" in markdown(listed)
    assert "2. **Codex CLI**" in markdown(listed)
    assert "3. **Antigravity CLI**" in markdown(listed)

    monkeypatch.setattr(cli_agents, "detect_local_agents", lambda: [])
    inv = send(gateway, "/model")
    assert "自动接力顺序" in markdown(inv)

    cleared = send(gateway, "/model order off")
    assert cleared["status"] == "ok"
    _, router = get_runtime_relay_router()
    assert router.provider_chain == []


def test_feishu_chat_auto_fails_over_mcode_codex_agy_and_updates_footer(offline, monkeypatch, tmp_path):
    from core.budget_governor import BudgetGovernor
    from core.model_relay import ModelRelayRouter
    from core.runtime_relay_client import RelayBudgetLLMClient

    gateway, _ = offline
    monkeypatch.setattr(session, "_store", session.SessionStore(tmp_path / "sessions"))
    monkeypatch.setattr(chat, "resolve_web_search", lambda flag: False)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *args, **kwargs: ([], {"state": "ok"}))
    monkeypatch.setattr(personal_memory, "personal_context", lambda: ("", {"state": "unused"}))
    monkeypatch.setattr(chat, "research_harness_enabled", lambda: False)

    chain = [
        {"provider": "minimax_code", "model": "minimax-code (本地默认)"},
        {"provider": "codex_cli", "model": "codex-cli (本地默认)"},
        {"provider": "antigravity_cli", "model": "antigravity-cli (本地默认)"},
    ]
    governor = BudgetGovernor(tmp_path / "relay_policy.json")
    governor.save_relay_settings(chain, [])
    router = ModelRelayRouter(chain, governor=governor)

    class _FakeClient:
        supports_stream_control = True

        def __init__(self, provider, model, *, fail_msg=""):
            self._runtime_provider = provider
            self.provider = provider
            self.model = model
            self.base_url = f"cli://{provider}"
            self._fail_msg = fail_msg

        def iter_chat_full(self, system, user, **kwargs):
            if self._fail_msg:
                raise RuntimeError(self._fail_msg)
            yield {"text": f"由 {self.provider} 完成回答", "thinking": "", "done": False}
            yield {"text": "", "thinking": "", "done": True, "completion_observed": True}

    config.config.llm.provider = "minimax_code"
    config.config.llm.llm_model = ""

    # 场景 1：mcode 中文额度耗尽 -> 自动接力到 codex_cli
    clients_1 = {
        "minimax_code": _FakeClient("minimax_code", "minimax-code (本地默认)", fail_msg="模型服务额度已用尽"),
        "codex_cli": _FakeClient("codex_cli", "codex-cli (本地默认)"),
        "antigravity_cli": _FakeClient("antigravity_cli", "antigravity-cli (本地默认)"),
    }
    relay_1 = RelayBudgetLLMClient(
        clients_1["minimax_code"], "minimax_code", "minimax-code (本地默认)",
        router, governor, client_factory=lambda p, m: clients_1[p],
    )
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **kw: (relay_1, ""))
    reply_1 = send(gateway, "请帮我清理归档任务")
    assert reply_1["status"] == "ok"
    assert "由 codex_cli 完成回答" in markdown(reply_1)
    assert "Codex CLI" in reply_1["footer"]
    assert "由 MiniMax Code (mcode CLI) 自动接力" in reply_1["footer"]

    # 场景 2：mcode 冷却跳过 + codex_cli 也触发额度上限 -> 自动顺延到第 3 位 antigravity_cli
    clients_2 = {
        "minimax_code": _FakeClient("minimax_code", "minimax-code (本地默认)", fail_msg="不应该再调 mcode"),
        "codex_cli": _FakeClient("codex_cli", "codex-cli (本地默认)", fail_msg="You hit your usage limit"),
        "antigravity_cli": _FakeClient("antigravity_cli", "antigravity-cli (本地默认)"),
    }
    relay_2 = RelayBudgetLLMClient(
        clients_2["minimax_code"], "minimax_code", "minimax-code (本地默认)",
        router, governor, client_factory=lambda p, m: clients_2[p],
    )
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **kw: (relay_2, ""))
    reply_2 = send(gateway, "继续处理下一步")
    assert reply_2["status"] == "ok"
    assert "由 antigravity_cli 完成回答" in markdown(reply_2)
    assert "Antigravity CLI" in reply_2["footer"]
    assert "由 MiniMax Code (mcode CLI) 自动接力" in reply_2["footer"]
