"""使用脚本化上游覆盖预算接力与科研工具循环的真实接口。"""

from copy import deepcopy
from urllib.error import HTTPError

import pytest

from app.backend import budget_relay_api, chat
from core import runtime_relay_client, usage_analytics
from core.budget_governor import BudgetGovernor, BudgetPolicy, ProviderQuota
from core.model_relay import ModelRelayRouter
from core.research_harness import ResearchTool, ResearchToolRegistry, run_research_harness_stream
from core.runtime_relay_client import BudgetHardStopError, RelayBudgetLLMClient, SutFailClosedError
from skills.router import ToolCallingUnavailable

SECRET = "fixture-private-primary-key"
SYSTEM = "Preserve the useful instruction."
QUESTION = "Find evidence."
ANSWER = "The evidence supports the conclusion."
CAPPED = BudgetPolicy(mode="capped", max_tokens_total=100)


def done(tokens, **fields):
    return {"done": True, "completion_observed": True, "usage": {"total_tokens": tokens}, **fields}


def tool_turn(protocol, tokens=10, call_id="lookup-1"):
    return done(tokens, stop_reason="tool_use" if protocol == "anthropic" else "tool_calls", tool_calls=[
        {"id": call_id, "name": "lookup", "arguments": {"query": call_id}},
    ])


def emit(script):
    for frame in script:
        if isinstance(frame, Exception):
            raise frame
        yield frame


class TextClient:
    provider = "primary"
    model = "fixture-model"
    api_key = SECRET

    def __init__(self, *text_turns):
        self.text_turns = iter(text_turns)
        self.text_calls = []

    def iter_chat_full(self, system, user, **options):
        self.text_calls.append((system, user, options))
        yield from emit(next(self.text_turns))


class NativeClient(TextClient):
    supports_tool_loop = True

    def __init__(self, protocol, *turns, text_turns=()):
        super().__init__(*text_turns)
        self.tool_protocol = protocol
        self.turns = iter(turns)
        self.calls = []

    def iter_turn_with_tools(self, system, messages, tools, **options):
        self.calls.append((system, deepcopy(messages), deepcopy(tools), options))
        yield from emit(next(self.turns))


class DynamicClient(TextClient):
    supports_dynamic_tools = True

    def iter_chat_full(self, system, user, *, dynamic_tools, tool_executor, **options):
        self.text_calls.append((system, user, dynamic_tools))
        event = {"tool": "lookup", "call_id": "dynamic-1"}
        arguments = {"query": "dynamic evidence"}
        yield {"reported_model": self.model}
        yield {"tool_event": {**event, "phase": "start", "arguments": arguments}}
        ok, output = tool_executor("lookup", arguments)
        assert ok and output == "evidence for dynamic evidence"
        yield {"tool_event": {**event, "phase": "end", "ok": ok}}
        yield {"text": ANSWER}
        yield done(13)


@pytest.fixture
def registry():
    calls = []

    def lookup(query):
        calls.append(query)
        return f"evidence for {query}"

    tools = ResearchToolRegistry([ResearchTool(
        "lookup", "查找依据", "查本地证据",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        lookup,
    )])
    return tools, calls


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("RA_RESEARCH_HARNESS", "1")
    monkeypatch.setattr(usage_analytics, "record_usage", lambda **event: None)
    governor = BudgetGovernor(tmp_path)
    governor.save_quota_pool([
        ProviderQuota(provider, cycle_total_tokens=1000) for provider in ("primary", "backup")
    ])
    return governor


def wrap(primary, governor, *, backup=None, policy=None, role="orchestrator"):
    chain = [{"provider": "backup", "model": "backup-model"}] if backup is not None else []
    router = ModelRelayRouter(chain, governor=governor)

    def build(provider, model):
        assert (provider, model) == ("backup", "backup-model")
        return backup

    return RelayBudgetLLMClient(
        primary, primary.provider, primary.model, router, governor,
        budget_policy=policy, role=role, client_factory=build,
    )


def harness(client, tools, **options):
    return run_research_harness_stream(client, SYSTEM, QUESTION, registry=tools, **options)


@pytest.mark.parametrize("candidate", ["openai", "anthropic", "dynamic"])
@pytest.mark.parametrize(("spent", "expected_stage"), [
    (0, "NORMAL"), (60, "CONSERVE"), (85, "LANDING"), (95, "HARD_STOP"),
])
def test_tool_capabilities_follow_candidate_and_budget(runtime, candidate, spent, expected_stage):
    client = DynamicClient() if candidate == "dynamic" else NativeClient(candidate)
    relay = wrap(client, runtime, policy=CAPPED)
    relay.spent_tokens = spent
    tools_allowed = expected_stage in {"NORMAL", "CONSERVE"}

    assert relay.supports_tool_loop is (tools_allowed and candidate != "dynamic")
    assert relay.supports_dynamic_tools is (tools_allowed and candidate == "dynamic")
    assert relay.tool_protocol == ("" if candidate == "dynamic" else candidate)


@pytest.mark.parametrize("client_type", ["native", "dynamic"])
def test_published_budget_controls_disable_tools_even_in_normal_stage(runtime, client_type):
    upstream = NativeClient("openai") if client_type == "native" else DynamicClient()
    relay = wrap(upstream, runtime)
    assert relay.supports_tool_loop or relay.supports_dynamic_tools
    relay.last_budget_decision = {"stage": "NORMAL", "controls": {"allow_new_tools": False}}
    assert relay.supports_tool_loop is False
    assert relay.supports_dynamic_tools is False


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
@pytest.mark.parametrize("tool_rounds", [1, 2])
def test_native_harness_returns_tool_results_and_accounts_per_turn(runtime, registry, protocol, tool_rounds):
    tools, calls = registry
    ids = [f"lookup-{i}" for i in range(1, tool_rounds + 1)]
    upstream = NativeClient(protocol, *([tool_turn(protocol, call_id=i)] for i in ids),
                            [{"text": ANSWER}, done(7, tool_calls=[])])
    relay = wrap(upstream, runtime)
    frames = []
    charged = []
    for frame in harness(relay, tools):
        frames.append(frame)
        if frame.get("usage"):
            quota = next(row for row in runtime.load_quota_pool() if row.provider == "primary")
            charged.append((relay.spent_tokens, quota.used_tokens))
            assert relay.stagnant_rounds == 0
    expected_totals = [10 * i for i in range(1, tool_rounds + 1)] + [10 * tool_rounds + 7]
    assert charged == [(total, total) for total in expected_totals]
    assert calls == ids
    assert [frame["tool_event"]["phase"] for frame in frames if "tool_event" in frame] == [
        "start", "end",
    ] * tool_rounds
    assert any(frame.get("text") == ANSWER for frame in frames)
    assert frames[-1]["done"] is True
    assert frames[-1]["usage"]["total_tokens"] == expected_totals[-1]
    assert frames[-1]["usage"]["confirmed_steps"] == tool_rounds + 1

    for call_id, (_, messages, specs, _) in zip(ids, upstream.calls[1:], strict=True):
        if protocol == "anthropic":
            assert specs == tools.anthropic_tools()
            assert messages[-2]["content"][-1]["type"] == "tool_use"
            assert messages[-1] == {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call_id, "content": f"evidence for {call_id}",
                 "is_error": False},
            ]}
        else:
            assert specs == tools.openai_tools()
            assert messages[-2]["tool_calls"][0]["id"] == call_id
            assert messages[-1] == {"role": "tool", "tool_call_id": call_id, "content": f"evidence for {call_id}"}


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_build_governed_client_keeps_native_tool_loop_with_backup(runtime, monkeypatch, protocol):
    upstream = NativeClient(protocol)
    router = ModelRelayRouter([{"provider": "backup", "model": "backup-model"}], governor=runtime)
    monkeypatch.setattr(budget_relay_api, "get_runtime_relay_router", lambda: (runtime, router))
    relay, reason = chat.build_governed_llm_client(_base_client=upstream)
    assert reason == ""
    assert isinstance(relay, RelayBudgetLLMClient)
    assert relay.supports_tool_loop is True
    assert relay.tool_protocol == protocol


def test_dynamic_harness_delivers_tool_events_after_leading_metadata(runtime, registry):
    tools, calls = registry
    upstream = DynamicClient()
    relay = wrap(upstream, runtime)
    assert relay.supports_dynamic_tools is True
    frames = list(harness(relay, tools))
    assert upstream.text_calls[0][1:] == (QUESTION, tools.dynamic_tool_specs())
    assert calls == ["dynamic evidence"]
    assert frames[0]["reported_model"] == upstream.model
    events = [frame["tool_event"] for frame in frames[1:-2]]
    assert [(event["call_id"], event["phase"]) for event in events] == [
        ("dynamic-1", "start"), ("dynamic-1", "end"),
    ]
    assert all(event["label"] == "查找依据" and "arguments" not in event for event in events)
    assert events[-1]["ok"] is True
    assert frames[-2]["text"] == ANSWER
    assert frames[-1]["done"] is True
    assert relay.spent_tokens == 13


def failure(code):
    if code is None:
        return TimeoutError(f"timeout with {SECRET}")
    return HTTPError("https://upstream.example", code, f"failure with {SECRET}", {}, None)


@pytest.mark.parametrize("code", [429, 402, None], ids=["429", "402", "timeout"])
@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_zero_visible_output_relays_to_same_protocol_and_redacts(runtime, registry, code, protocol):
    tools, calls = registry
    error = failure(code)
    primary = NativeClient(protocol, [{"reported_model": "failed-model"}, error], [error])
    backup = NativeClient(protocol, [tool_turn(protocol)], [{"text": ANSWER}, done(7, tool_calls=[])])
    relay = wrap(primary, runtime, backup=backup)
    original_user = f"{QUESTION} account credential {SECRET}"
    frames = list(run_research_harness_stream(relay, f"{SYSTEM} {SECRET}", original_user, registry=tools))
    assert calls == ["lookup-1"]
    assert any(frame.get("text") == ANSWER for frame in frames)
    assert all(frame.get("reported_model") != "failed-model" for frame in frames)
    assert frames[-1]["done"] is True
    assert primary.calls[0][1][0]["content"] == original_user
    assert len(backup.calls) == 2
    for prompt, messages, _, _ in backup.calls:
        assert SYSTEM in prompt and SECRET not in prompt
        assert QUESTION in repr(messages) and SECRET not in repr(messages)
    assert relay.active_provider == "backup"
    assert relay.supports_tool_loop and relay.tool_protocol == protocol
    assert relay.relay_events
    assert all((event["from_provider"], event["to_provider"]) == ("primary", "backup")
               for event in relay.relay_events)
    assert SECRET not in repr(relay.relay_events)
    assert next(row for row in runtime.load_quota_pool() if row.provider == "backup").used_tokens == 17


@pytest.mark.parametrize("backup_protocol", [None, "anthropic"], ids=["text-only", "different-protocol"])
def test_incompatible_backup_synthesizes_text_without_tool_calls(runtime, registry, backup_protocol):
    tools, calls = registry
    text = [{"text": ANSWER}, done(5, tool_calls=[{"name": "unrequested"}])]
    backup = NativeClient(backup_protocol, text_turns=[text]) if backup_protocol else TextClient(text)
    relay = wrap(NativeClient("openai", [failure(429)]), runtime, backup=backup)
    frames = list(harness(relay, tools))
    assert calls == []
    assert len(backup.text_calls) == 1
    if backup_protocol:
        assert backup.calls == []
    assert any(frame.get("text") == ANSWER for frame in frames)
    assert frames[-1]["tool_calls"] == []
    assert relay.active_provider == "backup"
    assert relay.supports_tool_loop is (backup_protocol is not None)
    assert relay.tool_protocol == (backup_protocol or "")


@pytest.mark.parametrize("visible", [{"text": "partial answer"}, {"thinking": "partial reasoning"}])
def test_visible_delta_prevents_failover_and_error_is_sanitized(runtime, registry, visible):
    tools, _ = registry
    backup = NativeClient("openai")
    relay = wrap(NativeClient("openai", [visible, failure(429)]), runtime, backup=backup)
    stream = relay.iter_turn_with_tools(SYSTEM, [{"role": "user", "content": QUESTION}], tools.openai_tools())
    assert next(stream) == visible
    with pytest.raises(RuntimeError) as caught:
        next(stream)
    assert SECRET not in str(caught.value)
    assert caught.value.__suppress_context__
    assert backup.calls == []
    assert relay.active_provider == "primary"
    assert relay.relay_events == []


def test_sut_failure_stays_on_primary(runtime, registry):
    tools, calls = registry
    backup = NativeClient("openai")
    relay = wrap(NativeClient("openai", [failure(429)]), runtime, backup=backup, role="sut")
    with pytest.raises(SutFailClosedError) as caught:
        list(harness(relay, tools))
    assert caught.value.relay_outcome["error_kind"] == "sut_fail_closed"
    assert SECRET not in str(caught.value)
    assert backup.calls == backup.text_calls == calls == []
    assert relay.active_provider == "primary"
    assert relay.relay_events == []


def test_mid_loop_landing_restricts_reasoning_and_discards_new_calls(runtime, registry):
    tools, calls = registry
    primary = NativeClient("openai", [tool_turn("openai", 86)],
                           [{"text": ANSWER}, tool_turn("openai", 5, "disallowed")])
    relay = wrap(primary, runtime, policy=CAPPED)
    frames = list(harness(relay, tools, thinking=True, reasoning_effort="high"))
    assert calls == ["lookup-1"]
    assert len(primary.calls) == 2
    prompt, messages, _, options = primary.calls[1]
    assert prompt.endswith(runtime_relay_client._LANDING_PROMPT)
    assert messages[-1]["content"] == "evidence for lookup-1"
    assert options["thinking"] is False
    assert options["reasoning_effort"] == "low"
    assert options["max_tokens"] <= 14
    assert any(frame.get("text") == ANSWER for frame in frames)
    assert frames[-1]["done"] is True
    assert frames[-1]["tool_calls"] == []
    assert frames[-1]["stop_reason"] == "budget_landing"
    assert relay.last_budget_decision["stage"] == "LANDING"
    assert relay.spent_tokens == 91


def test_mid_loop_hard_stop_never_calls_model_again(runtime, registry):
    tools, calls = registry
    primary = NativeClient("openai", [tool_turn("openai", 96)])
    relay = wrap(primary, runtime, policy=CAPPED)
    with pytest.raises(BudgetHardStopError):
        list(harness(relay, tools))
    assert calls == ["lookup-1"]
    assert len(primary.calls) == 1
    assert relay.last_budget_decision["stage"] == "HARD_STOP"
    assert relay.spent_tokens == 96


def test_tool_calling_unavailable_is_preserved_and_harness_falls_back(runtime, registry):
    tools, calls = registry
    unavailable = ToolCallingUnavailable("fixture endpoint does not accept tools")
    upstream = NativeClient("openai", [unavailable], [unavailable],
                            text_turns=[[{"text": ANSWER}, done(9)]])
    backup = NativeClient("openai")
    relay = wrap(upstream, runtime, backup=backup)
    with pytest.raises(ToolCallingUnavailable) as caught:
        list(relay.iter_turn_with_tools(SYSTEM, [{"role": "user", "content": QUESTION}], tools.openai_tools()))
    assert caught.value is unavailable
    frames = list(harness(relay, tools))
    assert len(upstream.calls) == 2
    assert calls == backup.calls == backup.text_calls == []
    assert len(upstream.text_calls) == 1
    assert upstream.text_calls[0][:2] == (SYSTEM, QUESTION)
    assert frames[0]["tool_fallback"]["state"] == "degraded"
    assert frames[-2]["text"] == ANSWER
    assert frames[-1]["done"] is True
    assert frames[-1]["tool_fallback"] == frames[0]["tool_fallback"]
    assert relay.spent_tokens == 9
    assert relay.relay_events == []
