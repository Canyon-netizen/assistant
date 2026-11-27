"""使用原始 Codex 输出验证协议边界，不修改样例。"""
import json
from pathlib import Path

import pytest

from executors.events import EXEC_EVENT_KINDS, CodexStream, ExecEvent, stop_reason
from router.records import USAGE_KEYS

SAMPLES = Path(__file__).parent / "samples"


@pytest.mark.parametrize("filename,kinds,session,last_text,usage,exit_code,cancelled,reason", [
    ("codex_completed_command.jsonl",
     ["session", "message", "tool_start", "tool_end", "message", "usage"],
     "01a203d9-30c5-7210-a72e-c72b590d4a35",
     "有未提交的内容：两个未跟踪目录 `.agents/` 和 `.claude/`。\n\n当前在 `master` 分支，仓库还没有任何提交。",
     [35054, 24576, 0, 101, 0], 0, False, "completed"),
    ("codex_completed_mcp_tool_failed.jsonl",
     ["session", "message", "tool_start", "tool_end", "tool_start", "tool_end", "message", "usage"],
     "01a205f2-3aad-7531-954d-f352dd8ae6cc",
     "论文库里没有找到 `9999.99999v1`，因此暂时无法读取它的摘要。检索返回的其他论文编号也不匹配。\n\n请核对一下编号，或提供论文标题，我再帮你查。",
     [75554, 66688, 0, 185, 0], 0, False, "completed"),
    ("codex_cancelled.jsonl", ["session", "message", "tool_start"],
     "01a20616-b49c-7343-ba42-db80954c2401", "我会执行这条 PowerShell 命令，结束后告诉你输出。\n",
     None, 1, True, "cancelled"),
    ("codex_failed.jsonl", ["session", "error", "error", "error"],
     "01a20615-fdd2-7252-80b8-450e61b3837d", None, None, 1, False, "failed"),
])
def test_real_samples(filename, kinds, session, last_text, usage, exit_code, cancelled, reason):
    stream = CodexStream("sample-id")
    events = []
    for line in (SAMPLES / filename).read_text(encoding="utf-8").splitlines():
        events.extend(stream.feed(line))
    assert [event.kind for event in events] == kinds
    assert [event.seq for event in events] == list(range(len(events)))
    assert all(event.run_id == "sample-id" and event.at.endswith("+00:00") for event in events)
    assert stream.session_id == session and stream.last_message == last_text
    assert stream.usage == (dict(zip(USAGE_KEYS, usage)) if usage is not None else None)
    assert stream.completed is (usage is not None)
    assert stop_reason(stream, exit_code, cancelled) == reason
    assert stream.bad_lines == 0
    if "mcp_tool_failed" in filename:
        tools = [event.data for event in events if event.kind == "tool_end"]
        assert [item["status"] for item in tools] == ["failed", "completed"]
        assert tools[0]["name"] == "research_assistant.papers_get"
        assert stream.failure is None
    if filename == "codex_failed.jsonl":
        assert [event.data["fatal"] for event in events[1:]] == [False, False, True]
        assert "not supported" in stream.failure


@pytest.mark.parametrize("message", ["429 Too Many Requests", "unexpected status 503 Service Unavailable",
                                      "exceeded retry limit, last status: 500 Internal Server Error",
                                      "stream disconnected before completion", "Request timed out", "RATE LIMIT",
                                      "Overloaded", "timeout", "connection reset", "Connection refused",
                                      "Bad Gateway", "gateway timeout", "status: 429", "status 504"])
def test_infrastructure_failures(message):
    stream = CodexStream("failure")
    stream.feed(json.dumps({"type": "turn.failed", "error": {"message": message}}))
    assert stop_reason(stream, 1, False) == "infra_error"
    assert stop_reason(stream, 1, True) == "cancelled"


@pytest.mark.parametrize("message", ["context length exceeded: 65536 tokens",
                                      "The 'no-such-model-512' model is not supported",
                                      "file /data/500/x.py not found", "500 error", "5xx", "429", "status 5030"])
def test_numbers_without_status_context_are_task_failures(message):
    stream = CodexStream("task-failure")
    stream.feed(json.dumps({"type": "turn.failed", "error": {"message": message}}))
    assert stop_reason(stream, 1, False) == "failed"


def test_bad_lines_unknown_events_and_usage_validation():
    stream = CodexStream("bad-lines")
    for line in ("not json", "{", "null", "[]", "2", '"string"'):
        assert stream.feed(line) == []
    assert stream.bad_lines == 6
    for value in ({"type": "future.event"}, {"type": "turn.started"}, {"type": "item.completed", "item": None}):
        assert stream.feed(json.dumps(value)) == []
    assert stream.bad_lines == 6
    events = stream.feed(json.dumps({"type": "turn.completed", "usage": {
        "input_tokens": 12, "cached_input_tokens": True, "cache_write_input_tokens": -1,
        "output_tokens": 0, "reasoning_output_tokens": 2.5, "other_tokens": 99}}))
    assert events[0].data == {"input_tokens": 12, "output_tokens": 0}
    assert stream.usage == events[0].data
    assert stop_reason(stream, 1, False) == "failed"
    assert stop_reason(CodexStream("no-completion"), 0, False) == "failed"
    stream.feed('{"type":"turn.failed","error":{"message":""}}')
    assert stop_reason(stream, 0, False) == "failed"


@pytest.mark.parametrize("item_type,fields,name", [
    ("command_execution", {"command": "x" * 250}, "x" * 200),
    ("mcp_tool_call", {"server": "research", "tool": "memory_search"}, "research.memory_search"),
    ("web_search", {"query": "组会"}, "组会"),
    ("file_change", {}, "file_change"), ("reasoning", {}, "reasoning"),
])
def test_tool_names_and_status(item_type, fields, name):
    stream = CodexStream("tools")
    item = {"id": "i", "type": item_type, "status": "failed", **fields}
    started = stream.feed(json.dumps({"type": "item.started", "item": item}))[0]
    ended = stream.feed(json.dumps({"type": "item.completed", "item": item}))[0]
    assert started.data == {"item_id": "i", "type": item_type, "name": name}
    assert ended.data == {**started.data, "status": "failed"}
    assert stream.failure is None


def test_event_record_validation_and_roundtrip():
    assert EXEC_EVENT_KINDS == ("session", "message", "tool_start", "tool_end", "usage", "error", "end")
    event = ExecEvent("id", 0, "time", "message", {"text": "开始"})
    assert ExecEvent.from_dict({**event.to_dict(), "future": True}) == event
    for changes in ({"seq": -1}, {"seq": True}, {"kind": "unknown"}, {"data": []}, {"run_id": 1},
                    {"at": None}, {"data": {"bad": float("nan")}}):
        with pytest.raises(ValueError):
            ExecEvent.from_dict({**event.to_dict(), **changes})
