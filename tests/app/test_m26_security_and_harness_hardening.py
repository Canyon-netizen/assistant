"""M26 后端安全边界、工具流回执与取消的跨层回归。"""
import asyncio
import io
import json
import sqlite3
import subprocess
import sys
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.backend import chat, config, library
from app.backend.server import create_app
from app.backend.session import SessionStore
from core import research_harness as harness
from core.async_stream import StreamControl, StreamStopped
from skills.router import AnthropicClient, ToolCallingUnavailable

SAVED_URL = "https://original.example/v1"
OTHER_URL = "https://different.example/v1"
SAVED_KEY = "synthetic-old-key"
QUESTION = "请检索本地论文库的 RAG 证据"
FALLBACK = {"state": "degraded", "reason": "当前端点不支持工具调用，已回落普通问答"}


@pytest.fixture
def settings_api(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(config, "config", config.AppConfig())
    config.apply_flat_updates({"provider": "openai", "llm_base_url": SAVED_URL, "llm_api_key": SAVED_KEY})
    return TestClient(create_app())


@pytest.mark.parametrize("route", ["flat", "llm", "budget", "import", "single-url", "single-provider"])
@pytest.mark.parametrize("key", [{}, {"llm_api_key": "***"}], ids=["omitted", "masked"])
def test_settings_routes_reject_origin_change_without_touching_memory_or_disk(settings_api, route, key, monkeypatch):
    snapshot = config._config_snapshot()
    on_disk = config.CONFIG_PATH.read_bytes()
    save = Mock(side_effect=AssertionError("来源校验失败时不应落盘"))
    monkeypatch.setattr(config, "save_config", save)
    changed = {"llm_base_url": OTHER_URL, "temperature": 0.42, **key}
    if route == "flat":
        response = settings_api.post("/settings", json=changed)
    elif route == "import":
        response = settings_api.post("/api/settings/import", json={"general": {"theme": "dark"}, "llm": changed})
    elif route == "single-url":
        response = settings_api.put("/api/settings/llm/llm_base_url", json={"value": OTHER_URL, **key})
    elif route == "single-provider":
        response = settings_api.put("/api/settings/llm/provider", json={"value": "anthropic", **key})
    else:
        if route == "budget":
            changed["paper_reasoning_budget_tokens"] = 1536
        response = settings_api.put("/api/settings/llm", json=changed)
    assert response.status_code == 400
    assert "服务地址或来源已改变" in response.text
    assert SAVED_KEY not in response.text
    assert config._config_snapshot() == snapshot
    assert config.config.llm.llm_api_key == SAVED_KEY
    assert config.CONFIG_PATH.read_bytes() == on_disk
    save.assert_not_called()


@pytest.mark.parametrize("provider", ["openai", "anthropic", "llama_cpp", " OPENAI ", "compatible"])
def test_saved_key_guard_covers_every_http_provider(settings_api, provider):
    response = settings_api.post("/settings", json={"provider": provider, "llm_base_url": OTHER_URL})
    assert response.status_code == 400
    assert config.config.llm.provider == "openai" and config.config.llm.llm_base_url == SAVED_URL


@pytest.mark.parametrize("local", ["ollama", "codex_cli", "minimax_code", "claude_code"])
def test_holding_old_key_across_local_switch_does_not_allow_reuse(settings_api, local):
    assert settings_api.put("/api/settings/llm/provider", json={"value": local}).status_code == 200
    assert config.config.llm.llm_api_key == SAVED_KEY
    assert settings_api.put("/api/settings/llm/provider", json={"value": "openai"}).status_code == 400
    assert config.load_config().llm.provider == local


@pytest.mark.parametrize("key", ["", "new-synthetic-key"])
def test_llm_settings_accept_same_origin_and_explicit_key_update(settings_api, key):
    current = settings_api.put("/api/settings/llm", json={
        "llm_base_url": SAVED_URL + "/", "llm_model": "other-model", "temperature": 0.1,
        "reasoning_mode": "medium", "llm_api_key": "***",
    })
    assert current.status_code == 200 and config.config.llm.llm_api_key == SAVED_KEY
    assert config.config.llm.llm_model == "other-model" and config.config.llm.reasoning_mode == "medium"
    previous = config.config.llm
    replacement = settings_api.put("/api/settings/llm", json={
        "provider": "anthropic", "llm_base_url": OTHER_URL, "llm_api_key": key,
    })
    assert replacement.status_code == 200
    assert (previous.provider, previous.llm_base_url, previous.llm_api_key) == ("openai", SAVED_URL + "/", SAVED_KEY)
    saved = config.load_config().llm
    assert (saved.provider, saved.llm_base_url, saved.llm_api_key) == ("anthropic", OTHER_URL, key)
    if not key:
        assert settings_api.post("/settings", json={"provider": "llama_cpp", "llm_base_url": SAVED_URL}).status_code == 200
        assert settings_api.put("/api/settings/llm/llm_base_url", json={"value": OTHER_URL}).status_code == 200


@pytest.fixture
def scoped_db(monkeypatch, tmp_path):
    path = tmp_path / "papers.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT);
            INSERT INTO papers VALUES ('p1', '当前论文'), ('p2', '外部论文');
            CREATE TABLE chunks (paper_id TEXT, seq INTEGER, text TEXT, section TEXT);
            INSERT INTO chunks VALUES ('p1', 0, '方法节证据。', 'Methods'),
                ('p1', 1, '结果节正文。', 'Results'),
                ('p1', 2, '另一小节正文。', 'Extended Methods'),
                ('p2', 0, '外部论文正文。', 'Methods');
        """)
    monkeypatch.setattr(library, "db_path", lambda: path)
    return path


def test_locked_paper_filters_library_tool_and_blocks_cross_paper_and_retrieval_skills(scoped_db, monkeypatch):
    listing = Mock(return_value={"status": "ok", "papers": [
        {"id": "p2", "abstract": "外部论文正文。"}, {"id": "p1", "abstract": "当前论文证据。"},
    ], "total": 27})
    monkeypatch.setattr(library, "list_papers", listing)
    context = {"scoped_paper": "p1", "web_search_enabled": True, "allow_coding_delegate": True}
    registry = harness.build_default_research_tools(context)
    tools = {spec["name"]: spec for spec in registry.dynamic_tool_specs()}
    assert not {"search_academic_web", "verify_citation", "delegate_coding_agent"} & tools.keys()
    spec = tools["run_research_skill"]["inputSchema"]["properties"]["skill_name"]
    assert set(spec["enum"]) == {"citation_check", "paper_review", "paper_evidence_audit", "bibtex_manager", "sympy_solve"}
    for skill in {"local_literature", "arxiv_search", "semantic_scholar", "scoop_audit"}:
        assert not registry.execute("run_research_skill", {"skill_name": skill, "text": "图模型"})[0]
        assert not harness._run_skill(context, skill, "图模型").ok  # 直接执行也有边界
    assert registry.execute("run_research_skill", {"skill_name": "citation_check", "text": "DOI: 10.1234/example"})[0]
    assert registry.execute("read_paper_section", {"paper_id": "p2"})[1] == "本轮已限定精读当前论文，不能跨篇读取其他论文"
    assert "结果节正文" in registry.execute("read_paper_section", {"paper_id": "p1"})[1]
    ok, output, _ = registry.execute("search_local_papers", {"query": "图模型", "limit": 1})
    assert ok and "外部论文" not in output
    assert [paper["paper_id"] for paper in json.loads(output)["papers"]] == ["p1"]
    listing.return_value["papers"].pop()
    assert json.loads(registry.execute("search_local_papers", {"query": "图模型"})[1])["papers"] == []


@pytest.mark.parametrize("requested", [None, "", "  ", "  mEtHoDs  "])
def test_locked_section_reads_only_requested_section(scoped_db, requested):
    registry = harness.build_default_research_tools({"scoped_paper": "p1", "scoped_section": " Methods "})
    assert "search_local_papers" not in {spec["name"] for spec in registry.dynamic_tool_specs()}
    assert not registry.execute("search_local_papers", {"query": "图模型"})[0]
    args = {"paper_id": "p1"}
    if requested is not None:
        args["section_query"] = requested
    ok, output, _ = registry.execute("read_paper_section", args)
    assert ok and json.loads(output)["text"] == "方法节证据。"
    assert registry.execute("read_paper_section", dict(args, section_query="Results"))[1] == "本轮已限定精读指定小节，不能读取其他小节"
    assert not registry.execute("read_paper_section", dict(args, paper_id="p2"))[0]


def test_locked_section_missing_never_matches_substrings(scoped_db):
    registry = harness.build_default_research_tools({"scoped_paper": "p1", "scoped_section": "Method"})
    ok, output, _ = registry.execute("read_paper_section", {"paper_id": "p1"})
    assert not ok and json.loads(output)["status"] == "section_missing"
    assert "证据" not in output and "正文" not in output


@pytest.fixture
def session(monkeypatch, tmp_path):
    store = SessionStore(tmp_path / "sessions")
    session_id = store.create()["id"]
    monkeypatch.setenv("RA_RESEARCH_HARNESS", "1")
    monkeypatch.setattr(chat, "get_store", lambda: store)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *_, **__: ([], {"state": chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat, "_record_llm_call", Mock())
    monkeypatch.setattr(chat, "search_web", Mock(side_effect=AssertionError("测试不联网")))
    return store, session_id


def decode(frame):
    return json.loads(frame.removeprefix(b"data: "))


@pytest.mark.parametrize("explicit_paper", ["", "p2"])
def test_chat_tool_reads_follow_inferred_or_explicit_paper_scope(session, scoped_db, monkeypatch, explicit_paper):
    _, session_id = session
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *_, **__: ([], {
        "state": chat.RETR_OK, "scoped": True, "scoped_paper": " p1 ",
        "method_lookup": {"state": "unavailable"},
    }))
    allowed, rejected = ("p2", "p1") if explicit_paper else ("p1", "p2")
    expected_text = "外部论文正文。" if explicit_paper else "结果节正文。"
    tool_results = []

    def native(_system, messages, tools, **_):
        if len(messages) == 1:
            yield {"done": True, "stop_reason": "tool_calls", "tool_calls": [
                {"id": "other", "name": "read_paper_section", "arguments": {"paper_id": rejected}},
                {"id": "current", "name": "read_paper_section", "arguments": {
                    "paper_id": allowed, "section_query": "Methods" if explicit_paper else "Results",
                }},
            ]}
        else:
            tool_results.extend(messages[-2:])
            yield {"text": "已读取当前论文。", "done": True, "stop_reason": "stop"}

    client = SimpleNamespace(supports_tool_loop=True, iter_turn_with_tools=native)
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))

    async def run():
        return [decode(frame) async for frame in chat.stream_chat_response(
            session_id, "请解释《当前论文》的方法。", paper_id=explicit_paper, section=" Methods ",
        )]

    frames = asyncio.run(run())
    assert frames[-1]["error"] is None
    blocked, read = tool_results
    assert blocked["content"] == "本轮已限定精读当前论文，不能跨篇读取其他论文"
    assert json.loads(read["content"])["text"] == expected_text


def test_anthropic_tool_rejection_falls_back_to_real_chat_full_and_persists_marker(session, monkeypatch):
    store, session_id = session
    client = AnthropicClient(base_url="https://example.test", api_key="synthetic-key", model="requested")
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))
    requests = []
    receipt = {"input_tokens": 41, "output_tokens": 9}

    def fake_urlopen(req, **_):
        body = json.loads(req.data)
        requests.append(body)
        if len(requests) == 1:
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {},
                                         io.BytesIO(b'{"error":{"message":"This model does not support tools"}}'))
        return io.BytesIO(json.dumps({
            "model": "reported", "stop_reason": "end_turn", "usage": receipt, "content": [
                {"type": "thinking", "thinking": "测试思考"}, {"type": "text", "text": "普通回答。"},
            ],
        }).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    async def run():
        return [decode(frame) async for frame in chat.stream_chat_response(session_id, QUESTION, web_search=False)]

    frames = asyncio.run(run())
    assert any(frame == {"type": "thinking_delta", "text": "测试思考"} for frame in frames)
    done = frames[-1]
    assert done["type"] == "done" and done["error"] is None and done["reply"] == "普通回答。"
    assert done["tool_fallback"] == FALLBACK
    assert done["generation_provenance"]["attempts"][-1]["reported_models"] == ["reported"]
    assert store.load(session_id)["messages"][-1]["tool_fallback"] == FALLBACK
    assert len(requests) == 2 and "tools" in requests[0] and "tools" not in requests[1]
    assert "简单概念" not in requests[1]["system"]
    assert chat._record_llm_call.call_args.kwargs["usage"] == receipt


@pytest.mark.parametrize("streaming", [False, True], ids=["blocking", "streaming"])
def test_stop_at_first_fallback_delta_persists_downgrade(session, monkeypatch, streaming):
    store, session_id = session

    def unsupported(*_, **__):
        raise ToolCallingUnavailable("不支持工具")

    client = SimpleNamespace(supports_tool_loop=True, iter_turn_with_tools=unsupported)
    if streaming:
        client.iter_chat_full = lambda *_, **__: iter([
            {"text": "回落片段。", "done": False}, {"text": "", "done": True},
        ])
    else:
        client.chat_full = lambda *_, **__: {"text": "回落片段。"}
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))

    async def run():
        stream = chat.stream_chat_response(session_id, QUESTION, web_search=False)
        async for frame in stream:
            if decode(frame)["type"] == "delta":
                await stream.aclose()
                await asyncio.gather(*chat._INTERRUPTED_SAVES)
                return
        pytest.fail("未收到普通问答回落片段")

    asyncio.run(run())
    saved = store.load(session_id)["messages"][-1]
    assert saved["generation_status"] == "stopped"
    assert saved["content"] == "回落片段。"
    assert saved["tool_fallback"] == FALLBACK


def test_blocking_fallback_passes_only_supported_options_and_keeps_terminal_receipt():
    def tools(*_, **__):
        raise ToolCallingUnavailable("不支持工具")

    def chat_full(system, user, *, temperature, max_tokens):
        assert (system, user, temperature, max_tokens) == ("系统", "问题", 0.25, 128)
        return {"text": "片段", "thinking": "思考", "truncated": True, "stop_reason": "max_tokens",
                "reported_model": "reported", "usage": {"input_tokens": 13, "output_tokens": 128}}

    client = SimpleNamespace(supports_tool_loop=True, tool_protocol="anthropic",
                             iter_turn_with_tools=tools, chat_full=chat_full)
    events = list(harness.run_research_harness_stream(
        client, "系统", "问题", temperature=0.25, max_tokens=128, paper_reasoning_budget_tokens=1024,
    ))
    assert events[0] == {"text": "", "thinking": "", "done": False, "tool_fallback": FALLBACK}
    assert events[1]["reported_model"] == "reported" and events[2]["thinking"] == "思考"
    assert events[-1] == {
        "done": True, "completion_observed": True, "truncated": True, "stop_reason": "max_tokens",
        "text": "", "thinking": "", "tool_fallback": FALLBACK,
        "usage": {"input_tokens": 13, "output_tokens": 128},
    }


@pytest.mark.parametrize("protocol,reason,expected", [
    ("openai", "content_filter", False), ("openai", "", False), ("openai", "stop", False),
    ("openai", "tool_use", False), ("anthropic", "tool_calls", False), ("anthropic", "end_turn", False),
    ("openai", "tool_calls", True), ("openai", "function_call", True), ("anthropic", "tool_use", True),
])
def test_only_protocol_tool_terminal_runs_tool(protocol, reason, expected):
    call = {"name": "lookup", "id": "a", "arguments": {}}
    turns = iter([{"done": True, "tool_calls": [call], "stop_reason": reason},
                  {"done": True, "text": "完成", "stop_reason": "end_turn"}])
    handler = Mock(return_value="证据")
    registry = harness.ResearchToolRegistry([harness.ResearchTool("lookup", "查询", "", {"type": "object"}, handler)])
    client = SimpleNamespace(supports_tool_loop=True, tool_protocol=protocol,
                             iter_turn_with_tools=lambda *_: iter([next(turns)]))
    events = list(harness.run_research_harness_stream(client, "系统", "问题", registry=registry))
    assert handler.call_count == int(expected)
    if not expected:
        assert events[-1]["completion_observed"] is False
        assert all("tool_event" not in event for event in events)


@pytest.mark.parametrize("terminal", [{"completion_observed": False}, {"truncated": True}])
def test_tool_terminal_cannot_execute_unconfirmed_or_truncated_arguments(terminal):
    handler = Mock(return_value="证据")
    registry = harness.ResearchToolRegistry([harness.ResearchTool("lookup", "查询", "", {"type": "object"}, handler)])
    reply = {"done": True, "stop_reason": "tool_calls", **terminal,
             "tool_calls": [{"name": "lookup", "id": "a", "arguments": {}}]}
    client = SimpleNamespace(supports_tool_loop=True, iter_turn_with_tools=lambda *_: iter([reply]))
    events = list(harness.run_research_harness_stream(client, "系统", "问题", registry=registry))
    assert len(events) == 1 and events[0]["done"]
    assert all(events[0][key] == value for key, value in terminal.items())
    handler.assert_not_called()


@pytest.mark.parametrize("close_on, expected", [("tool_event", True), ("generation_provenance", False)])
def test_stopped_chat_saves_only_a_tool_start_that_was_sent(session, monkeypatch, close_on, expected):
    store, session_id = session
    event = {"phase": "start", "call_id": "opaque", "tool": "read_paper_section", "label": "精读论文小节",
             "arguments_preview": "paper_id=p1"}
    received = []

    def iter_reply(*_, tool_context, **__):
        received.append(tool_context)
        yield {"tool_event": event}

    monkeypatch.setattr(chat, "iter_reply_deltas", iter_reply)

    async def run():
        stream = chat.stream_chat_response(session_id, QUESTION, paper_id="p1", section=" Methods ", web_search=False)
        async for frame in stream:
            if decode(frame)["type"] == close_on:
                await stream.aclose()
                await asyncio.gather(*chat._INTERRUPTED_SAVES)
                return
        pytest.fail("未收到用于停止流的事件")

    asyncio.run(run())
    assert received[0]["scoped_paper"] == "p1" and received[0]["scoped_section"] == "Methods"
    saved = store.load(session_id)["messages"][-1]
    if expected:
        assert saved["generation_status"] == "stopped"
        assert saved["content"] == "（生成在正文开始前停止）"
        assert saved["tool_trace"] == [{**{key: value for key, value in event.items() if key != "phase"},
                                        "ok": None, "summary": "对话已停止，结果未确认", "duration_ms": None}]
    else:
        assert saved["role"] == "user"


@pytest.mark.parametrize("error", [TimeoutError, StreamStopped, ToolCallingUnavailable])
def test_chat_records_first_round_exact_usage_when_next_round_fails(monkeypatch, error):
    control = StreamControl()
    receipt = {"prompt_tokens": 30, "completion_tokens": 9, "completion_tokens_details": {"reasoning_tokens": 2}}
    fallback = Mock(side_effect=AssertionError("工具已执行，不得重新请求普通问答"))

    def native(_system, messages, _tools, **_):
        if len(messages) > 1:
            if error is StreamStopped:
                control.stop()
            raise error("模拟后续轮次失败")
        yield {"done": True, "completion_observed": True, "stop_reason": "tool_calls", "usage": receipt,
               "tool_calls": [{"name": "search_local_papers", "id": "one", "arguments": {"query": "RAG"}}]}

    client = SimpleNamespace(supports_tool_loop=True, iter_turn_with_tools=native, iter_chat_full=fallback)
    monkeypatch.setenv("RA_RESEARCH_HARNESS", "1")
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))
    monkeypatch.setattr(library, "list_papers", Mock(return_value={"status": "ok", "papers": []}))
    record = Mock()
    monkeypatch.setattr(chat, "_record_llm_call", record)
    with pytest.raises(error):
        list(chat.iter_reply_deltas([{"role": "user", "content": QUESTION}], enable_tools=True, stream_control=control))
    assert record.call_count == 1 and record.call_args.kwargs["ok"] is False
    assert record.call_args.kwargs["usage"] == {
        **receipt, "available": True, "partial": True, "usage_partial": False, "confirmed_steps": 1,
    }
    fallback.assert_not_called()


def test_partial_usage_snapshots_are_stable_until_successful_final_receipt():
    receipts = [{"input_tokens": 30, "output_tokens": 9, "details": {"cache": 2}},
                {"input_tokens": 40, "output_tokens": 5, "details": {"cache": 3}}]

    def native(_system, messages, _tools):
        if len(messages) == 1:
            yield {"done": True, "stop_reason": "tool_calls", "usage": receipts[0],
                   "tool_calls": [{"id": "lookup", "name": "lookup", "arguments": {}}]}
        else:
            yield {"done": True, "stop_reason": "stop", "usage": receipts[1], "text": "完成"}

    registry = harness.ResearchToolRegistry([harness.ResearchTool("lookup", "查询", "", {"type": "object"}, lambda: "证据")])
    client = SimpleNamespace(supports_tool_loop=True, iter_turn_with_tools=native)
    events = list(harness.run_research_harness_stream(client, "系统", "问题", registry=registry))
    partial, final = events[0]["usage"], events[-1]["usage"]
    assert partial == {
        **receipts[0], "available": True, "partial": True, "usage_partial": False, "confirmed_steps": 1,
    }
    assert final == {"input_tokens": 70, "output_tokens": 14, "details": {"cache": 5},
                     "available": True, "partial": False, "usage_partial": False, "confirmed_steps": 2}


@pytest.mark.parametrize("confirmed_round, measured, ledger", [
    (0, {"prompt_tokens": 86, "completion_tokens": 31}, (86, 31, 0)),
    (1, {"prompt_tokens": 86, "completion_tokens": 31}, (86, 31, 0)),
    (1, {"completion_tokens": 31}, (0, 31, 0)),
    (None, {}, None),
], ids=["first", "second", "output-only", "neither"])
def test_chat_preserves_measured_usage_when_a_tool_round_has_no_receipt(
    monkeypatch, tmp_path, confirmed_round, measured, ledger,
):
    store = SessionStore(tmp_path / "sessions")
    session_id = store.create()["id"]
    missing = {"available": False, "why": "端点未返回 usage", "completion_tokens": 900}
    usage = [measured if i == confirmed_round else missing for i in range(2)]

    def native(_system, messages, _tools, **_):
        if len(messages) == 1:
            yield {"done": True, "stop_reason": "tool_calls", "usage": usage[0], "tool_calls": [
                {"id": "lookup", "name": "search_local_papers", "arguments": {"query": "RAG"}},
            ]}
        else:
            yield {"text": "完成。", "done": True, "stop_reason": "stop", "usage": usage[1]}

    client = SimpleNamespace(supports_tool_loop=True, iter_turn_with_tools=native, provider="openai", model="m")
    monkeypatch.setenv("RA_RESEARCH_HARNESS", "1")
    monkeypatch.delenv("RA_DISABLE_USAGE_ANALYTICS", raising=False)
    monkeypatch.setattr(chat, "get_store", lambda: store)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *_, **__: ([], {"state": chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))
    monkeypatch.setattr(library, "list_papers", Mock(return_value={"status": "ok", "papers": []}))
    monkeypatch.setattr("app.backend.monitor.get_monitor", Mock())
    record = Mock()
    monkeypatch.setattr(chat, "_record_usage_event", record)
    real_perf = chat.compute_perf
    perf = Mock(wraps=real_perf)
    monkeypatch.setattr(chat, "compute_perf", perf)

    async def run():
        return [decode(frame) async for frame in chat.stream_chat_response(session_id, QUESTION)]

    frames = asyncio.run(run())
    assert frames[-1]["type"] == "done" and frames[-1]["error"] is None
    confirmed = confirmed_round is not None
    receipt = {
        **(measured if confirmed else {}),
        "available": confirmed, "usage_partial": True, "partial": False, "confirmed_steps": int(confirmed),
        "why": "有模型轮次未返回 token 计数",
    }
    assert perf.call_args.kwargs["usage"] == receipt
    perf_frame = next(frame for frame in frames if frame["type"] == "perf")
    assert perf_frame["usage_partial"] is True and perf_frame["why"] == receipt["why"]
    assert perf_frame["usage_available"] is confirmed
    if confirmed:
        assert perf_frame["output_tokens"] == 31
        assert record.call_args.args[2:5] == ledger
        assert record.call_args.args[-1] == "exact_api"
    else:
        assert perf_frame["output_tokens"] is None
        assert record.call_args.args[-1] == "estimated"


@pytest.mark.parametrize("mode", ["cancel", "context-cancel", "timeout", "hard-cap"])
def test_sympy_worker_is_killed_and_reaped(monkeypatch, mode):
    real_popen = subprocess.Popen
    started = threading.Event()
    processes = []

    def spawn(args, **kwargs):
        assert args[0] == sys.executable and "-I" in args and "x^2 - 4" not in " ".join(args)
        assert kwargs["stdin"] == subprocess.PIPE
        proc = real_popen([sys.executable, "-I", "-B", "-c", "while True: pass"], **kwargs)
        proc.kill = Mock(wraps=proc.kill)
        proc.wait = Mock(wraps=proc.wait)
        processes.append(proc)
        started.set()
        return proc

    monkeypatch.setattr(harness.subprocess, "Popen", spawn)
    control = StreamControl()
    ctx = {"stream_control": control} if mode == "context-cancel" else {}
    if mode == "hard-cap":
        monkeypatch.setattr(harness, "_SYMPY_TIMEOUT", 0.15)
    registry = harness.build_default_research_tools(ctx)
    args = {"skill_name": "sympy_solve", "text": "x^2 - 4"}
    if mode in {"cancel", "context-cancel"}:
        opts = {"cancel_event": control.stopped} if mode == "cancel" else {}
        with ThreadPoolExecutor(max_workers=1) as worker:
            result = worker.submit(registry.execute, "run_research_skill", args, **opts)
            assert started.wait(2)
            control.stop()
            with pytest.raises(StreamStopped):
                result.result(timeout=2)
    else:
        ok, output, _ = registry.execute("run_research_skill", args, timeout=0.15 if mode == "timeout" else 60)
        assert not ok and "超时" in output
    proc, = processes
    proc.kill.assert_called_once()
    assert proc.wait.called and proc.returncode is not None


def test_frozen_app_does_not_relaunch_desktop_for_sympy(monkeypatch):
    monkeypatch.setattr(harness, "is_frozen", lambda: True)
    spawn = Mock(side_effect=AssertionError("打包应用不得把桌面入口当成 Python 解释器"))
    monkeypatch.setattr(harness.subprocess, "Popen", spawn)
    registry = harness.build_default_research_tools()
    ok, output, _ = registry.execute("run_research_skill", {"skill_name": "sympy_solve", "text": "x = 2"})
    assert not ok and "没有独立的 Python 求解入口" in output
    spawn.assert_not_called()
