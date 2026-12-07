"""科研 Harness 契约，网络、模型与编码 CLI 使用确定性替身。"""
from __future__ import annotations

import asyncio
from contextlib import closing
from copy import deepcopy
from inspect import signature
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from app.backend import chat, library
from app.backend.research_projects import ProjectStorageError, ProjectStore
from app.backend.session import SessionStore
from app.backend.tasks import TaskStore
from core import cli_agents
from core.async_stream import StreamControl, StreamStopped
from core.research_harness import (
    ResearchTool,
    ResearchToolRegistry,
    build_default_research_tools,
    run_research_harness_stream,
)
from skills.registry import SkillRegistry
from skills.router import AnthropicClient, LLMClient


def sse(*frames):
    return BytesIO(b"".join(
        (f"data: {json.dumps(frame) if isinstance(frame, dict) else frame}\n\n").encode()
        for frame in frames
    ))


def openai_delta(delta=None, finish=None, **fields):
    return {"choices": [{"delta": delta or {}, "finish_reason": finish}], **fields}


def wire_tool(index=0, *, call_id="", name="", raw="", **extras):
    return {"index": index, "id": call_id, "function": {"name": name, "arguments": raw}, **extras}


def registry_for(handler=lambda query: f"论文依据 {query}", max_output=4000):
    return ResearchToolRegistry([ResearchTool(
        "lookup", "查找依据", "查本地证据",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler, max_output_chars=max_output,
    )])


def patch_http(monkeypatch, *responses):
    remaining = iter(responses)
    requests = []

    def open_model(request, **kwargs):
        requests.append(json.loads(request.data))
        response = next(remaining)
        if isinstance(response, int):
            raise HTTPError(request.full_url, response, "Rejected", {}, BytesIO(b"incompatible request"))
        if isinstance(response, str):
            raise HTTPError(request.full_url, 400, "Rejected", {}, BytesIO(response.encode()))
        return response

    monkeypatch.setattr("urllib.request.urlopen", open_model)
    return requests


def tool_events(events):
    return [evt["tool_event"] for evt in events if "tool_event" in evt]


def test_openai_native_tool_loop_preserves_chunks_reasoning_and_usage(monkeypatch):
    client = LLMClient(base_url="http://example.test/v1", model="research-model")
    signature = {"google": {"thought_signature": "opaque"}}
    requests = patch_http(monkeypatch, sse(
        openai_delta({"reasoning_content": "先 ", "tool_calls": [
            wire_tool(1, call_id="call_b", name="lookup", raw='{"query":"C"}'),
            wire_tool(0, call_id="call_", name="look", raw='{"query":', extra_content=signature),
        ]}, model="served-model"),
        openai_delta({"reasoning_content": "找依据", "tool_calls": [
            wire_tool(0, call_id="a", name="up", raw='"RAG"}'),
        ]}),
        openai_delta(finish="tool_calls"),
        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                                   "completion_tokens_details": {"reasoning_tokens": 2}}},
        "[DONE]",
    ), sse(
        openai_delta({"reasoning": "检查完毕"}),
        openai_delta({"content": "有两条证据。"}, finish="stop"),
        {"choices": [], "usage": {"prompt_tokens": 14, "completion_tokens": 6,
                                   "completion_tokens_details": {"reasoning_tokens": 1}}},
        "[DONE]",
    ))
    events = list(run_research_harness_stream(client, "系统", "用户问题", registry=registry_for()))
    assert requests[0]["stream"] and requests[0]["tool_choice"] == "auto"
    assert requests[0]["messages"][0]["content"].startswith("系统")
    assert "简单概念" in requests[0]["messages"][0]["content"]
    assert requests[0]["tools"][0]["function"]["parameters"]["additionalProperties"] is False
    assistant, result_a, result_b = requests[1]["messages"][-3:]
    assert assistant["reasoning_content"] == "先 找依据"
    assert assistant["tool_calls"][0]["extra_content"] == signature
    assert result_a == {"role": "tool", "tool_call_id": "call_a", "content": "论文依据 RAG"}
    assert result_b["tool_call_id"] == "call_b"
    assert "".join(evt.get("thinking", "") for evt in events) == "先 找依据检查完毕"
    assert "".join(evt.get("text", "") for evt in events) == "有两条证据。"
    trace = tool_events(events)
    assert [(step["phase"], step["call_id"]) for step in trace] == [
        ("start", "call_a"), ("end", "call_a"), ("start", "call_b"), ("end", "call_b"),
    ]
    assert trace[1]["arguments_preview"] == "query=RAG" and trace[1]["ok"]
    assert trace[1]["duration_ms"] >= 0
    assert events[-1]["reported_model"] == "served-model"
    assert events[-1]["usage"] == {"available": True, "partial": False, "usage_partial": False, "confirmed_steps": 2,
                                    "prompt_tokens": 24, "completion_tokens": 11,
                                    "completion_tokens_details": {"reasoning_tokens": 3}}


def anthropic_frame(kind, **fields):
    return {"type": kind, **fields}


def anthropic_block(index, kind, **fields):
    return anthropic_frame("content_block_start", index=index, content_block={"type": kind, **fields})


def anthropic_delta(index, kind, **fields):
    return anthropic_frame("content_block_delta", index=index, delta={"type": kind, **fields})


def test_anthropic_native_tools_roundtrip_signed_thinking_blocks(monkeypatch):
    client = AnthropicClient(base_url="http://example.test/anthropic", model="research-model")
    requests = patch_http(monkeypatch, sse(
        anthropic_frame("message_start", message={"model": "served", "usage": {"input_tokens": 30, "output_tokens": 1}}),
        anthropic_block(0, "thinking", thinking=""),
        anthropic_delta(0, "thinking_delta", thinking="分析"),
        anthropic_delta(0, "signature_delta", signature="signed"),
        anthropic_block(1, "redacted_thinking", data="opaque"),
        anthropic_block(2, "text", text=""),
        anthropic_delta(2, "text_delta", text="我先看证据。"),
        anthropic_block(3, "tool_use", id="toolu_1", name="lookup", input={}),
        anthropic_delta(3, "input_json_delta", partial_json='{"query":'),
        anthropic_delta(3, "input_json_delta", partial_json='"RAG"}'),
        anthropic_frame("message_delta", delta={"stop_reason": "tool_use"}, usage={"output_tokens": 8}),
        anthropic_frame("message_stop"),
    ), sse(
        anthropic_frame("message_start", message={"usage": {"input_tokens": 35, "cache_read_input_tokens": 10}}),
        anthropic_block(0, "text", text=""),
        anthropic_delta(0, "text_delta", text="核对完成。"),
        anthropic_frame("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": 7}),
        anthropic_frame("message_stop"),
    ))
    events = list(run_research_harness_stream(client, "系统", "找证据", registry=registry_for(), thinking=True))
    assert requests[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in requests[0]
    assert "input_schema" in requests[0]["tools"][0]
    assistant, tool_reply = requests[1]["messages"][-2:]
    assert assistant["content"][:2] == [
        {"type": "thinking", "thinking": "分析", "signature": "signed"},
        {"type": "redacted_thinking", "data": "opaque"},
    ]
    assert assistant["content"][3]["input"] == {"query": "RAG"}
    assert tool_reply == {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "论文依据 RAG", "is_error": False},
    ]}
    assert "".join(evt.get("text", "") for evt in events) == "我先看证据。核对完成。"
    assert "".join(evt.get("thinking", "") for evt in events) == "分析"
    assert events[-1]["stop_reason"] == "end_turn"
    assert events[-1]["reported_model"] == "served"
    assert events[-1]["usage"] == {"partial": False, "usage_partial": False, "confirmed_steps": 2,
                                    "input_tokens": 65, "output_tokens": 15, "completion_tokens": 15,
                                    "cache_read_input_tokens": 10, "available": True}


@pytest.mark.parametrize("client_type", [LLMClient, AnthropicClient])
def test_compatibility_options_and_non_streaming_json(client_type, monkeypatch):
    client = client_type(base_url="http://example.test")
    if client_type is LLMClient:
        response = {"choices": [{"message": {"content": "完整 JSON"}, "finish_reason": "stop"}]}
        rejected = "unknown field stream_options"
    else:
        response = {"type": "message", "stop_reason": "end_turn", "content": [{"type": "text", "text": "完整 JSON"}]}
        rejected = "cache_control is not recognized"
    requests = patch_http(monkeypatch, rejected, BytesIO(json.dumps(response, indent=2).encode()))
    events = list(client.iter_turn_with_tools("系统", [{"role": "user", "content": "问题"}], []))
    if client_type is LLMClient:
        assert "stream_options" in requests[0] and "stream_options" not in requests[1]
    else:
        assert isinstance(requests[0]["system"], list) and requests[1]["system"] == "系统"
    assert events[0]["text"] == "完整 JSON"
    assert events[-1]["done"] and events[-1]["completion_observed"]


@pytest.mark.parametrize(("base_url", "expected"), [
    ("https://api.openai.com/v1", {"max_completion_tokens": 1024, "reasoning_effort": "high"}),
    ("https://api.deepseek.com", {"max_tokens": 1024, "thinking": {"type": "enabled"}}),
    ("https://generativelanguage.googleapis.com/v1beta/openai", {"max_tokens": 1024, "reasoning_effort": "high"}),
    ("https://openrouter.ai/api/v1", {"max_tokens": 1024, "reasoning": {"enabled": True, "effort": "high"}}),
    ("https://api.minimaxi.com/v1", {"max_tokens": 1024, "thinking": {"type": "adaptive"}}),
])
def test_known_compatible_endpoints_receive_supported_reasoning_fields(monkeypatch, base_url, expected):
    client = LLMClient(base_url=base_url)
    requests = patch_http(monkeypatch, sse(openai_delta({"content": "回答"}, "stop"), "[DONE]"))
    list(client.iter_turn_with_tools("系统", [{"role": "user", "content": "问题"}], [],
                                     thinking=True, reasoning_effort="high", max_tokens=1024))
    assert expected.items() <= requests[0].items()
    if "thinking" not in expected:
        assert "thinking" not in requests[0]


def test_tools_rejection_falls_back_only_before_first_increment(monkeypatch):
    client = LLMClient(base_url="http://example.test")
    requests = patch_http(monkeypatch, "This model does not support tools",
                          sse(openai_delta({"content": "普通回答"}, "stop"), "[DONE]"))
    stream = run_research_harness_stream(client, "原系统", "问题", registry=registry_for())
    marker = next(stream)
    assert marker["tool_fallback"]["state"] == "degraded"
    assert marker["text"] == marker["thinking"] == "" and marker["done"] is False
    assert len(requests) == 1
    events = list(stream)
    assert events[0]["text"] == "普通回答"
    assert events[-1]["tool_fallback"] == marker["tool_fallback"]
    assert "tools" in requests[0] and "tools" not in requests[1]
    assert requests[1]["messages"][0]["content"] == "原系统"

    requests = patch_http(monkeypatch, sse(openai_delta({"content": "已有正文"}),
                                           {"error": "This model does not support tools"}))
    stream = run_research_harness_stream(client, "系统", "问题", registry=registry_for())
    assert next(stream)["text"] == "已有正文"
    with pytest.raises(RuntimeError, match="不支持原生工具"):
        next(stream)
    assert len(requests) == 1


def test_second_turn_rejection_does_not_replay_executed_tools(monkeypatch):
    client = LLMClient(base_url="http://example.test")
    requests = patch_http(monkeypatch, sse(openai_delta({"tool_calls": [
        wire_tool(call_id="call_1", name="lookup", raw='{"query":"x"}'),
    ]}, "tool_calls"), "[DONE]"), "Unsupported tools")
    executed = []
    stream = run_research_harness_stream(client, "系统", "问题",
                                          registry=registry_for(lambda query: executed.append(query)))
    assert next(stream)["usage"]["partial"] is True
    assert next(stream)["tool_event"]["phase"] == "start"
    assert next(stream)["tool_event"]["phase"] == "end"
    with pytest.raises(RuntimeError, match="不支持原生工具"):
        next(stream)
    assert executed == ["x"]
    assert len(requests) == 2


@pytest.mark.parametrize("cancel_after_start", [False, True])
def test_step_limit_and_stream_control(cancel_after_start):
    control = StreamControl()
    called = []

    def native(system, messages, tools, *, stream_control):
        stream_control.check()
        called.append(deepcopy(messages))
        yield {"done": True, "stop_reason": "tool_calls",
               "tool_calls": [{"id": "call_x", "name": "lookup", "arguments": {"query": "RAG"}}],
               "usage": {"completion_tokens": 2}}

    executed = []
    client = SimpleNamespace(supports_tool_loop=True, iter_turn_with_tools=native)
    stream = run_research_harness_stream(
        client, "系统", "问题", registry=registry_for(lambda query: executed.append(query) or "证据"),
        max_steps=2, stream_control=control,
    )
    if cancel_after_start:
        assert next(stream)["usage"]["confirmed_steps"] == 1
        assert next(stream)["tool_event"]["phase"] == "start"
        control.stop()
        with pytest.raises(StreamStopped):
            next(stream)
        assert len(called) == 1 and not executed
    else:
        events = list(stream)
        assert executed == ["RAG", "RAG"] and len(called) == 2
        assert called[1][-1]["content"] == "证据"
        assert events[-1]["stop_reason"] == "max_steps" and events[-1]["truncated"]
        assert events[-1]["usage"]["completion_tokens"] == 4
        final_calls = [item["call_id"] for item in tool_events(events) if item["phase"] == "end"]
        assert len(set(final_calls)) == 2


def test_incomplete_and_invalid_tool_calls_do_not_execute(monkeypatch):
    client = LLMClient(base_url="http://example.test")
    patch_http(monkeypatch, sse(openai_delta({"tool_calls": [wire_tool(name="lookup", raw='{"query":"x"}')]})))
    executed = []
    registry = registry_for(executed.append)
    events = list(run_research_harness_stream(client, "系统", "问题", registry=registry))
    assert not tool_events(events) and not events[-1]["completion_observed"]

    requests = patch_http(monkeypatch, sse(
        openai_delta({"tool_calls": [wire_tool(call_id="bad", name="lookup", raw="{broken")]}, "tool_calls"),
        "[DONE]",
    ), sse(openai_delta({"content": "参数有误。"}, "stop"), "[DONE]"))
    events = list(run_research_harness_stream(client, "系统", "问题", registry=registry))
    assert not tool_events(events)[-1]["ok"]
    assert "不是有效的 JSON 对象" in requests[1]["messages"][-1]["content"]
    assert not executed


@pytest.mark.parametrize("finish", [None, "content_filter"])
def test_wire_done_without_a_tool_finish_reason_never_executes(monkeypatch, finish):
    calls = [wire_tool(call_id="a", name="lookup", raw='{"query":"x"}')]
    requests = patch_http(monkeypatch, sse(openai_delta({"tool_calls": calls}, finish), "[DONE]"))
    handler = Mock()
    events = list(run_research_harness_stream(
        LLMClient(base_url="http://example.test"), "系统", "问题", registry=registry_for(handler),
    ))
    assert len(requests) == 1 and not tool_events(events)
    assert events[-1]["done"] is True and events[-1]["completion_observed"] is False
    handler.assert_not_called()


def test_registry_validation_isolation_permissions_and_truncation():
    def handler(query):
        if query == "error":
            raise RuntimeError("/private/project/credential")
        return "关键证据" + "数据" * 100

    registry = registry_for(handler, max_output=28)
    registry.register(ResearchTool("write", "写入", "", {"type": "object"}, lambda: None, read_only=False))
    assert all(tool["name"] != "write" for tool in registry.dynamic_tool_specs())
    assert not registry.execute("write", {})[0]
    assert not registry.execute("lookup", {"query": True})[0]
    assert not registry.execute("lookup", {"query": "RAG", "extra": 1})[0]
    assert not registry.execute("lookup", {"unknown": 1})[0]
    assert not registry.execute("unknown", {})[0]
    ok, output, summary = registry.execute("lookup", {"query": "error"})
    assert not ok and "credential" not in output + summary
    ok, output, summary = registry.execute("lookup", {"query": "RAG"})
    assert ok and len(output) == 28 and output.startswith("关键证据") and "截断" in output + summary
    assert registry.arguments_preview("lookup", {"query": "/private/project"}) == "query=〔已隐藏〕"
    assert len(registry.arguments_preview("lookup", {"query": "x" * 1000})) < 60


def test_dynamic_tool_event_contract_and_redaction():
    control = StreamControl()
    tool_control = StreamControl()

    def dynamic(system, user, **kwargs):
        assert "简单概念" in system and user == "问题"
        assert kwargs["dynamic_tools"] == registry.dynamic_tool_specs()
        args = {"query": "/local/private"}
        event = {"call_id": "call_1", "tool": "lookup"}
        yield {"tool_event": {"phase": "start", **event, "arguments": args}}
        ok, output = kwargs["tool_executor"]("lookup", args, cancel_event=tool_control.stopped, timeout=3)
        assert (ok, output) == (True, "论文依据 /local/private")
        yield {"tool_event": {"phase": "end", **event, "summary": output, "ok": ok, "duration_ms": 27}}
        yield {"text": "完成", "done": True}

    def handler(query, *, cancel_event, timeout):
        assert cancel_event is tool_control.stopped and timeout == 3
        return f"论文依据 {query}"

    registry = registry_for(handler)
    client = SimpleNamespace(supports_dynamic_tools=True, iter_chat_full=dynamic)
    events = list(run_research_harness_stream(client, "系统", "问题", registry=registry, stream_control=control))
    start, end = tool_events(events)
    assert start["label"] == end["label"] == "查找依据"
    assert start["arguments_preview"] == end["arguments_preview"] == "query=〔已隐藏〕"
    assert "/local/private" not in str(events)
    assert end["summary"] == "查找依据完成" and end["duration_ms"] == 27
    assert events[-1] == {"text": "完成", "done": True}


@pytest.mark.parametrize("disabled", [False, True])
def test_legacy_stream_passes_events_and_arguments_unchanged(monkeypatch, disabled):
    sent = [{"test_extension": "preserve", "text": "x"}, {"done": True}]
    calls = []

    def legacy(*args, **kwargs):
        calls.append((args, kwargs))
        yield from sent

    monkeypatch.setenv("RA_RESEARCH_HARNESS", "0" if disabled else "1")
    client = SimpleNamespace(iter_chat_full=legacy)
    if disabled:
        client.supports_dynamic_tools = True
    assert list(run_research_harness_stream(client, "system", "user", temperature=0.4)) == sent
    assert calls == [(("system", "user"), {"temperature": 0.4})]


def test_delegate_uses_auto_order_read_only_and_bounded_workspace(monkeypatch, tmp_path):
    selection = []
    executed = []
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    workdir = tmp_path / "repo"
    workdir.mkdir()
    (workdir / "link").symlink_to(sibling, target_is_directory=True)

    def find(provider):
        selection.append(provider)
        return "/bin/claude" if provider == "claude_code" else None

    monkeypatch.setattr(cli_agents, "find_agent_binary", find)
    monkeypatch.setattr(cli_agents, "run_agent_task", lambda *a, **kw: executed.append((a, kw))
                        or {"ok": True, "output": "脚本方案"})
    for allow in ({}, {"allow_coding_delegate": 1}, {"allow_coding_delegate": False}):
        default = build_default_research_tools(allow)
        assert "delegate_coding_agent" not in {spec["name"] for spec in default.dynamic_tool_specs()}
        assert not default.execute("delegate_coding_agent", {"task": "草拟实验脚本"})[0]
    registry = build_default_research_tools({"allowed_workdirs": [workdir], "allow_coding_delegate": True})
    delegate = next(spec for spec in registry.dynamic_tool_specs() if spec["name"] == "delegate_coding_agent")
    assert delegate["inputSchema"]["properties"]["provider"]["enum"] == ["auto", "codex_cli", "claude_code"]
    assert registry.execute("delegate_coding_agent", {"task": "草拟实验脚本"})[0]
    assert selection == ["codex_cli", "claude_code"]
    assert executed == [(("claude_code", "草拟实验脚本"),
                         {"workdir": workdir.resolve(), "timeout": 120, "allow_write": False})]
    for invalid in ({"allow_write": True}, {"workdir": str(sibling)}, {"workdir": "link"},
                    {"workdir": "missing"}, {"timeout": 181}, {"timeout": True}, {"provider": "bash"}):
        assert not registry.execute("delegate_coding_agent", {"task": "分析", **invalid})[0]
    assert registry.execute("delegate_coding_agent", {"task": "分析", "provider": "minimax_code"}) == (
        False, "该编码代理不支持受限沙箱隔离，已拒绝委派", "该编码代理不支持受限沙箱隔离，已拒绝委派",
    )
    assert len(executed) == 1


def test_default_tools_use_existing_library_and_scope_network(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    db = tmp_path / "paper.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT);
            CREATE TABLE chunks (paper_id TEXT, seq INTEGER, text TEXT, section TEXT);
            INSERT INTO papers VALUES ('paper-1', 'Lab research');
            INSERT INTO chunks VALUES ('paper-1', 1, 'First experiment results', '3 Results');
        """)
    monkeypatch.setattr(library, "db_path", lambda: db)
    monkeypatch.setattr(library, "list_papers", lambda **kwargs: {
        "status": "ok", "papers": [{"id": "paper-1", "title": "Lab research",
                                     "year": 2026, "abstract": "Findings"}], "total": 1,
    })
    monkeypatch.setattr(chat, "search_web", lambda *a, **kw: pytest.fail("本轮禁止联网"))
    registry = build_default_research_tools({
        "web_search_enabled": False,
        "project_text": "目标是复现实验", "project_status": {"state": "used"},
        "memory_text": "偏好定量对照", "memory_status": {"state": "used"},
    })
    assert len(registry.dynamic_tool_specs()) == 6
    ok, output, _ = registry.execute("search_local_papers", {"query": "Lab"})
    assert ok and json.loads(output)["papers"][0]["paper_id"] == "paper-1"
    ok, output, _ = registry.execute("read_paper_section", {"paper_id": "paper-1", "section_query": "Results"})
    assert ok and json.loads(output)["matched_sections"] == ["3 Results"]
    ok, output, _ = registry.execute("get_research_context", {})
    assert ok and json.loads(output)["library"]["papers"] == 1
    assert "复现实验" in output and "定量对照" in output
    assert not registry.execute("search_academic_web", {"query": "Lab"})[0]
    assert not registry.execute("verify_citation", {"doi": "10.1234/test"})[0]
    ok, output, _ = registry.execute("verify_citation", {"title": "Lab research"})
    assert not ok and json.loads(output)["local_candidates"] == [
        {"paper_id": "paper-1", "title": "Lab research", "year": None},
    ]
    assert not registry.execute("run_research_skill", {"skill_name": "email_draft", "text": "Lab"})[0]


@pytest.fixture
def research_context_db(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    papers_path = tmp_path / "papers.db"
    with closing(sqlite3.connect(papers_path)) as conn, conn:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO papers VALUES ('paper-1')")
    monkeypatch.setattr(library, "db_path", lambda: papers_path)
    return tmp_path / "research_projects.db"


def _create_project(store, number, *, title=None, objective="复现实验结果", archived=False):
    project = store.create({
        "request_id": f"{number:032x}", "title": title or f"课题 {number}",
        "objective": objective, "stage": "experiment",
    })
    if archived:
        project = store.update(project["id"], {"revision": project["revision"], "status": "archived"})
    return project


def _read_research_context(registry):
    ok, output, summary = registry.execute("get_research_context", {})
    assert ok, output
    return json.loads(output), summary


def test_get_research_context_unbound_session_returns_global_projects_overview(research_context_db):
    store = ProjectStore()
    linked = _create_project(store, 1, objective="验证结果。" * 50)
    unlinked = _create_project(store, 2)
    archived = _create_project(store, 3, archived=True)
    tasks = TaskStore()
    for title, status, due_at in (
        ("待做", "pending", 4_000_000_000),
        ("逾期", "pending", 1),
        ("进行中", "in_progress", 4_000_000_000),
        ("已完成", "completed", 4_000_000_000),
        ("将删除", "pending", 4_000_000_000),
    ):
        task = tasks.create({"title": title, "status": status, "due_at": due_at})
        linked = store.link(linked["id"], {"task_id": task["id"], "revision": linked["revision"]})
        if title == "逾期":
            assert task["status"] == "overdue"
        if title == "将删除":
            tasks.delete(task["id"])
    with store.connection() as conn:
        conn.executemany("UPDATE research_projects SET updated_at=? WHERE id=?", [
            (30, linked["id"]), (20, unlinked["id"]), (10, archived["id"]),
        ])

    registry = build_default_research_tools({"session": {"messages": []}})
    data, summary = _read_research_context(registry)
    assert data["project"] == {"state": "none", "context": ""}
    overview = data["projects_overview"]
    assert overview["state"] == "ok"
    assert (overview["total"], overview["active_count"], overview["archived_count"]) == (3, 2, 1)
    assert overview["truncated"] is False
    assert overview["active"] == [
        {"id": linked["id"], "title": linked["title"], "stage": linked["stage"], "status": "active",
         "objective_preview": linked["objective"][:159] + "…",
         "tasks": {"pending": 2, "in_progress": 1, "completed": 1}},
        {"id": unlinked["id"], "title": unlinked["title"], "stage": unlinked["stage"], "status": "active",
         "objective_preview": unlinked["objective"], "tasks": {"pending": 0, "in_progress": 0, "completed": 0}},
    ]
    assert overview["archived"] == [
        {"id": archived["id"], "title": archived["title"], "stage": archived["stage"], "status": "archived"},
    ]
    assert "活跃课题 2 个（归档 1 个）" in summary
    assert "本地论文 1 篇" in summary
    spec = next(spec for spec in registry.dynamic_tool_specs() if spec["name"] == "get_research_context")
    assert spec["description"] == (
        "读取全部已规划的科研课题清单与阶段进展、当前会话绑定课题目标、个人研究记忆及本地论文库篇数"
        "（即使当前对话未绑定单课题也能查全局项目总数与详情）。"
    )


def test_get_research_context_bound_session_returns_both_bound_and_global_overview(research_context_db):
    store = ProjectStore()
    bound = _create_project(store, 1, objective="核对课题一的定量结论")
    _create_project(store, 2)
    _create_project(store, 3, archived=True)
    session = {"research_project": {"id": bound["id"], "title_at_bind": bound["title"]}}

    data, _ = _read_research_context(build_default_research_tools({"session": session}))
    assert data["project"]["state"] == "used"
    assert bound["objective"] in data["project"]["context"]
    overview = data["projects_overview"]
    assert (overview["state"], overview["total"], overview["active_count"], overview["archived_count"]) == (
        "ok", 3, 2, 1,
    )


def test_get_research_context_empty_project_store_is_ok_and_read_only(research_context_db):
    registry = build_default_research_tools()
    expected = {"state": "ok", "total": 0, "active_count": 0, "archived_count": 0,
                "active": [], "archived": [], "truncated": False}

    data, _ = _read_research_context(registry)
    assert data["projects_overview"] == expected
    assert not research_context_db.exists()
    assert not research_context_db.with_name("tasks.db").exists()

    assert ProjectStore().list() == []
    original = research_context_db.read_bytes()
    research_context_db.chmod(0o444)
    try:
        data, _ = _read_research_context(registry)
    finally:
        research_context_db.chmod(0o644)
    assert data["projects_overview"] == expected
    assert research_context_db.read_bytes() == original
    assert not research_context_db.with_name("tasks.db").exists()


def test_get_research_context_truncates_active_and_archived_lists_cleanly(research_context_db):
    store = ProjectStore()
    with store.connection() as conn:
        for number in range(1, 35):
            store.create({"request_id": f"{number:032x}", "title": f"{number:02d}" + "课" * 118,
                          "objective": "目标" * 110}, connection=conn)
        conn.execute("UPDATE research_projects SET updated_at=CAST(substr(title, 1, 2) AS INTEGER)")
        conn.execute("UPDATE research_projects SET status='archived' WHERE updated_at > 22")

    data, _ = _read_research_context(build_default_research_tools())
    overview = data["projects_overview"]
    assert (overview["total"], overview["active_count"], overview["archived_count"]) == (34, 22, 12)
    assert [p["id"] for p in overview["active"]] == [f"{n:032x}" for n in range(22, 2, -1)]
    assert [p["id"] for p in overview["archived"]] == [f"{n:032x}" for n in range(34, 24, -1)]
    assert overview["truncated"] is True


@pytest.mark.parametrize("failure", ["bytes", "row", "directory", "symlink", "store_error", "locked"])
def test_get_research_context_reports_unavailable_on_storage_errors(research_context_db, monkeypatch, failure):
    db = research_context_db
    if failure == "bytes":
        db.write_bytes(b"not a sqlite db")
    elif failure == "row":
        store = ProjectStore()
        _create_project(store, 1)
        with store.connection() as conn:
            conn.execute("UPDATE research_projects SET stage='broken'")
    elif failure == "directory":
        db.mkdir()
    elif failure == "symlink":
        target = db.with_name("target.db")
        ProjectStore(target).list()
        db.symlink_to(target)
    else:
        error = ProjectStorageError("corrupt") if failure == "store_error" else sqlite3.OperationalError("locked")
        list_projects = Mock(side_effect=error)
        monkeypatch.setattr(ProjectStore, "list", list_projects)

    data, summary = _read_research_context(build_default_research_tools())
    assert data["projects_overview"] == {
        "state": "unavailable", "total": None, "active_count": None, "archived_count": None,
        "active": [], "archived": [], "truncated": False,
    }
    assert "科研项目库不可用" in summary
    if failure == "bytes":
        assert db.read_bytes() == b"not a sqlite db"
    if failure in {"store_error", "locked"}:
        list_projects.assert_called_once_with(include_archived=True)


def test_get_research_context_keeps_projects_when_task_storage_is_corrupt(research_context_db):
    store = ProjectStore()
    project = _create_project(store, 1)
    tasks = TaskStore()
    task = tasks.create({"title": "待做", "due_at": 4_000_000_000})
    store.link(project["id"], {"task_id": task["id"], "revision": project["revision"]})
    tasks.path.write_bytes(b"not a sqlite db")

    data, _ = _read_research_context(build_default_research_tools())
    overview = data["projects_overview"]
    assert overview["state"] == "ok"
    assert overview["active_count"] == 1
    assert overview["active"][0]["tasks"] == {
        "pending": None, "in_progress": None, "completed": None, "state": "unavailable",
    }


def test_read_paper_section_keeps_ordered_directory_with_long_text(monkeypatch, tmp_path):
    db = tmp_path / "paper.db"
    sections = ["Introduction", "Method", "Experiment and Tables"] + [f"Appendix {n}" for n in range(42)]
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT);
            CREATE TABLE chunks (paper_id TEXT, seq INTEGER, text TEXT, section TEXT);
            INSERT INTO papers VALUES ('paper-1', 'Lab research');
        """)
        chunks = [("paper-1", 0, 'The "quoted" results were stable.\n' * 300, sections[0]),
                  ("paper-1", 1, "These are more details from the introduction.", f" {sections[0]} ")]
        chunks.extend(("paper-1", seq, f"Evidence about {name}.", name)
                      for seq, name in enumerate(sections[1:], start=2))
        conn.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?)", chunks)
    monkeypatch.setattr(library, "db_path", lambda: db)
    registry = build_default_research_tools()

    ok, output, _ = registry.execute("read_paper_section", {"paper_id": "paper-1"})
    data = json.loads(output)
    assert ok and data["sections"] == sections[:40]
    assert data["text"].startswith('The "quoted" results') and data["truncated"]
    assert len(output) <= 6400

    for query, found in (("Experiment and Tables", True), ("Unavailable section", False)):
        ok, output, _ = registry.execute("read_paper_section", {"paper_id": "paper-1", "section_query": query})
        data = json.loads(output)
        assert ok is found and data["sections"] == sections[:40]
        if found:
            assert data["matched_sections"] == [query] and data["text"] == f"Evidence about {query}."
        else:
            assert data["status"] == "section_missing"


def test_offline_citation_lookup_returns_at_most_three_unverified_candidates(monkeypatch, tmp_path):
    db = tmp_path / "paper.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, year INTEGER)")
        conn.executemany("INSERT INTO papers VALUES (?, ?, ?)", [
            ("arxiv:2501.00001v2", "Revised Graph Models", 2025),
            ("2501.00001v1", "Early Graph Models", 2025),
            ("2501.00001v2-other", "Unrelated record", 2026),
            ("paper-1", "Graph & Models", 2025),
            ("paper-2", "GRAPH & MODELS", 2024),
            ("paper-3", "Graph  & Models", 2023),
            ("paper-4", "Graph & Models", 2022),
        ])
    monkeypatch.setattr(library, "db_path", lambda: db)
    monkeypatch.setattr(chat, "search_web", lambda *_, **__: pytest.fail("离线引用工具不得联网"))
    monkeypatch.setattr("urllib.request.urlopen", lambda *_, **__: pytest.fail("离线引用工具不得联网"))
    registry = build_default_research_tools({"web_search_enabled": False})
    cases = [
        ({"arxiv_id": "https://arxiv.org/abs/2501.00001v2"}, ["arxiv:2501.00001v2", "2501.00001v1"], 1),
        ({"title": "  Graph &amp;  MODELS  "}, ["paper-1", "paper-2", "paper-3"], 0),
        ({"arxiv_id": "2501.00001", "title": "Graph & Models"},
         ["2501.00001v1", "arxiv:2501.00001v2", "paper-1"], 1),
        ({"title": "Unknown paper"}, [], 0),
    ]
    for arguments, paper_ids, items_checked in cases:
        ok, output, summary = registry.execute("verify_citation", arguments)
        data = json.loads(output)
        assert not ok and data["status"] == "not_verified"
        assert data["format_check"]["items_checked"] == items_checked
        assert [row["paper_id"] for row in data["local_candidates"]] == paper_ids
        assert all(row.keys() == {"paper_id", "title", "year"} for row in data["local_candidates"])
        assert "官方记录待核实" in summary


def test_offline_citation_library_unavailable_keeps_format_check(monkeypatch, tmp_path):
    db = tmp_path / "missing.db"
    monkeypatch.setattr(library, "db_path", lambda: db)
    registry = build_default_research_tools({"web_search_enabled": False})
    ok, output, _ = registry.execute("verify_citation", {"doi": "10.1234/test", "title": "Missing paper"})
    data = json.loads(output)
    assert not ok and data["status"] == "not_verified"
    assert data["format_check"]["items_checked"] == 1 and data["local_candidates"] == []
    assert not db.exists()


@pytest.fixture(scope="module")
def skill_registry():
    return SkillRegistry.from_dir(Path(__file__).resolve().parents[2] / "skills")


def test_research_skill_schema_lists_all_nine_skills():
    registry = build_default_research_tools()
    spec = next(spec for spec in registry.dynamic_tool_specs() if spec["name"] == "run_research_skill")
    schema = spec["inputSchema"]
    assert set(schema["properties"]["skill_name"]["enum"]) == {
        "arxiv_search", "semantic_scholar", "local_literature", "citation_check", "paper_review",
        "paper_evidence_audit", "bibtex_manager", "sympy_solve", "scoop_audit",
    }
    assert schema["required"] == ["skill_name", "text"] and schema["additionalProperties"] is False


@pytest.mark.parametrize("name, text, params", [
    ("arxiv_search", "graph models", {"query": "graph models", "max_results": 4,
                                      "timeout": 8, "retries": 0, "auto_zh_llm": False}),
    ("semantic_scholar", "graph models", {"query": "graph models", "action": "search", "limit": 5}),
    ("local_literature", "graph models", {"topic": "graph models", "top_k": 5,
                                          "max_chars": 4000, "use_vector": False}),
    ("citation_check", "DOI: 10.1234/test", {"text": "DOI: 10.1234/test"}),
    ("paper_review", "{}", {"action": "schema", "review_json": "{}"}),
    ("paper_evidence_audit", "Experimental evidence", {"text": "Experimental evidence"}),
    ("scoop_audit", "A graph model", {"text": "A graph model", "search_local": True}),
])
def test_research_skill_dispatch_matches_real_signature_and_respects_network_scope(skill_registry, name, text, params):
    signature(skill_registry.bind_handler(name)).bind(**params)
    call = Mock(return_value={"result": "skill output"})
    arguments = {"skill_name": name, "text": text}
    network_skill = name in {"arxiv_search", "semantic_scholar"}
    offline = build_default_research_tools({"web_search_enabled": False, "skill_registry": SimpleNamespace(call=call)})
    ok, output, _ = offline.execute("run_research_skill", arguments)
    if network_skill:
        assert not ok and "联网检索未开启" in output
        call.assert_not_called()
        online = build_default_research_tools({"web_search_enabled": True, "skill_registry": SimpleNamespace(call=call)})
        ok, output, _ = online.execute("run_research_skill", arguments)
    assert ok and json.loads(output) == {"result": "skill output"}
    call.assert_called_once_with(name, **params)


def test_bibtex_skill_deduplicates_text_without_using_file_handler(monkeypatch, tmp_path):
    from skills.research import bibtex_manager

    monkeypatch.setattr(bibtex_manager, "run", lambda **_: pytest.fail("文件入口不接受 BibTeX 原文"))
    registry = build_default_research_tools({"web_search_enabled": False})
    text = "@article{one, title={Graph Models}, doi={10.1234/test}}\n@article{two, doi={10.1234/test}}"
    ok, output, _ = registry.execute("run_research_skill", {"skill_name": "bibtex_manager", "text": text})
    result = json.loads(output)
    assert ok and (result["total"], result["kept"], result["removed"]) == (2, 1, 1)
    assert [entry["key"] for entry in result["entries"]] == ["one"]

    file = tmp_path / "references.bib"
    file.write_text(text, encoding="utf-8")
    ok, output, _ = registry.execute("run_research_skill", {"skill_name": "bibtex_manager", "text": str(file)})
    assert not ok and "请提供 BibTeX 原文" in output
    assert list(tmp_path.iterdir()) == [file] and file.read_text(encoding="utf-8") == text


def test_symbolic_skill_accepts_math_and_filters_non_math_syntax():
    registry = build_default_research_tools({"web_search_enabled": False})
    ok, output, _ = registry.execute("run_research_skill", {"skill_name": "sympy_solve", "text": "2x^2 = 8"})
    result = json.loads(output)
    if result.get("error", "").startswith("sympy not available"):
        assert not ok
    else:
        assert ok and set(result["solutions"]) == {"-2", "2"}

    call = Mock()
    guarded = build_default_research_tools({"skill_registry": SimpleNamespace(call=call)})
    for text in ("x.real", "x = 'two'", "unknown_function(x)"):
        ok, output, _ = guarded.execute("run_research_skill", {"skill_name": "sympy_solve", "text": text})
        assert not ok and "仅接受数学表达式" in output
    call.assert_not_called()


def test_web_citation_and_skill_use_configured_adapters(monkeypatch):
    from agents.citation_graph import CitationIdentityVerifier

    called = []
    monkeypatch.setattr(chat, "search_web", lambda query, **kw: called.append((query, kw)) or {
        "status": "ok", "provider": "configured", "results": [
            {"title": "Lab", "url": "https://example.test/public", "source": "Publisher"},
            {"title": "Local", "url": "file:///private/data"},
        ],
    })
    monkeypatch.setattr(CitationIdentityVerifier, "verify", lambda self, source, deadline: {
        "status": "matched", "checks": [{"status": "matched", "record": {"identifier": source["doi"]}}],
    })
    skills = SimpleNamespace(call=lambda name, **params: called.append((name, params)) or {"valid": True})
    registry = build_default_research_tools({"web_search_enabled": True, "ccf_only": True, "skill_registry": skills})
    ok, output, _ = registry.execute("search_academic_web", {"query": "Lab", "limit": 3})
    assert ok and json.loads(output)["results"][0]["url"] == "https://example.test/public"
    assert "file:" not in output
    assert called[0] == ("Lab", {"max_results": 3, "ccf_only": True})
    ok, output, _ = registry.execute("verify_citation", {"doi": "https://doi.org/10.1234/Example", "title": "Lab"})
    assert ok and json.loads(output)["checks"][0]["record"]["identifier"] == "10.1234/example"
    assert json.loads(output)["format_check"]["items_checked"] == 1
    assert registry.execute("run_research_skill", {"skill_name": "paper_review", "text": "{}"})[0]
    assert called[-1] == ("paper_review", {"action": "schema", "review_json": "{}"})


@pytest.mark.parametrize("question", [
    "请查本地论文库的 RAG 证据", "你现在有哪些功能呢", "What can you do?",
])
def test_chat_stream_emits_and_persists_completed_tool_steps(monkeypatch, tmp_path, question):
    monkeypatch.setenv("RA_RESEARCH_HARNESS", "1")
    store = SessionStore(tmp_path / "sessions")
    session_id = store.create()["id"]
    client = LLMClient(base_url="http://example.test", model="synthetic")
    monkeypatch.setattr(chat, "get_store", lambda: store)
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **_: (client, ""))
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *_, **__: ([], {"state": chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat, "_record_llm_call", lambda *_, **__: None)
    monkeypatch.setattr(chat, "search_web", lambda *_, **__: pytest.fail("本轮禁止联网"))
    monkeypatch.setattr(library, "list_papers", lambda **_: {"status": "ok", "papers": [], "total": 0})
    with_tools = question.startswith("请查")
    responses = []
    if with_tools:
        responses.append(sse(openai_delta({"tool_calls": [
            wire_tool(call_id="call_1", name="search_local_papers", raw='{"query":"RAG"}'),
        ]}, "tool_calls"), "[DONE]"))
    responses.append(sse(openai_delta({"content": "回答完成。"}, "stop"), "[DONE]"))
    requests = patch_http(monkeypatch, *responses)

    async def run():
        return [json.loads(frame.removeprefix(b"data: ")) async for frame in chat.stream_chat_response(
            session_id, question, web_search=False,
        )]

    frames = asyncio.run(run())
    assert frames[-1]["type"] == "done" and frames[-1]["error"] is None
    steps = [frame for frame in frames if frame["type"] == "tool_event"]
    saved = store.load(session_id)["messages"][-1]
    if with_tools:
        assert len(requests) == 2 and "tools" in requests[0]
        start, end = steps
        assert start["phase"] == "start" and end["phase"] == "end"
        assert end["label"] == "检索本地论文库" and end["arguments_preview"] == "query=RAG"
        assert end["ok"] and end["duration_ms"] >= 0
        assert saved["tool_trace"] == [{key: value for key, value in end.items()
                                        if key not in {"type", "phase"}}]
    else:
        assert len(requests) == 1 and "tools" not in requests[0]
        assert not steps and "tool_trace" not in saved


def test_completed_tool_trace_is_saved_when_stream_is_closed_before_text(monkeypatch, tmp_path):
    store = SessionStore(tmp_path / "sessions")
    session_id = store.create()["id"]
    monkeypatch.setenv("RA_RESEARCH_HARNESS", "1")
    monkeypatch.setattr(chat, "get_store", lambda: store)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *_, **__: ([], {"state": chat.RETR_SKIPPED}))
    step = {"phase": "end", "call_id": "call_1", "tool": "search_local_papers", "label": "检索本地论文库",
            "arguments_preview": "query=RAG", "ok": True, "summary": "完成", "duration_ms": 2}
    monkeypatch.setattr(chat, "iter_reply_deltas", lambda *a, **kw: iter([{"tool_event": step}]))

    async def run():
        stream = chat.stream_chat_response(session_id, "请检索 RAG")
        async for frame in stream:
            if json.loads(frame.removeprefix(b"data: "))["type"] == "tool_event":
                await stream.aclose()
                await asyncio.gather(*chat._INTERRUPTED_SAVES)
                return
        pytest.fail("没有收到工具轨迹")

    asyncio.run(run())
    saved = store.load(session_id)["messages"][-1]
    assert saved["generation_status"] == "stopped"
    assert saved["tool_trace"] == [{key: value for key, value in step.items() if key != "phase"}]
