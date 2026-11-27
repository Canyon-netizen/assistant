"""把 Codex JSONL 转为稳定事件；工具失败与运行失败分别判断。"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from core.records import _dict, _enum, _record_values, _string
from router.records import USAGE_KEYS, _nonnegative, now_ts

EXEC_EVENT_KINDS = ("session", "message", "tool_start", "tool_end", "usage", "error", "end")
_INFRA_FAILURE = re.compile(
    r"status\W{0,3}(?:429|50[0-4])\b|too many requests|rate limit|overloaded|"
    r"internal server error|bad gateway|service unavailable|gateway timeout|timeout|timed out|"
    r"connection (?:reset|refused)|stream disconnected", re.IGNORECASE)


@dataclass
class ExecEvent:
    """一次运行内有序的通知；seq 从零起，at 为 UTC 毫秒时间。"""

    run_id: str
    seq: int
    at: str
    kind: str
    data: dict

    def __post_init__(self) -> None:
        _string(self.run_id, "run_id")
        _nonnegative(self.seq, "seq")
        _string(self.at, "at")
        _enum(self.kind, "kind", EXEC_EVENT_KINDS)
        _dict(self.data, "data")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> ExecEvent:
        return cls(**_record_values(d, cls))


def _tool_data(item: dict) -> dict:
    kind = item.get("type", "")
    if kind == "command_execution":
        name = item.get("command", "")
    elif kind == "mcp_tool_call":
        name = f"{item.get('server', '')}.{item.get('tool', '')}"
    elif kind == "web_search":
        name = item.get("query", "")
    else:
        name = kind
    return {"item_id": item.get("id"), "type": kind, "name": str(name)[:200]}


class CodexStream:
    """每实例只处理一次运行；未知事件保留在调用方的原始日志里。"""

    def __init__(self, run_id: str):
        _string(run_id, "run_id")
        self.run_id = run_id
        self.seq = 0
        self.session_id = None
        self.last_message = None
        self.usage = None
        self.completed = False
        self.failure = None
        self.bad_lines = 0

    def event(self, kind: str, data: dict) -> ExecEvent:
        """解析事件和最终 end 共用同一个序号来源。"""
        event = ExecEvent(self.run_id, self.seq, now_ts(), kind, data)
        self.seq += 1
        return event

    def feed(self, line: str) -> list[ExecEvent]:
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            self.bad_lines += 1
            return []
        if not isinstance(value, dict):
            self.bad_lines += 1
            return []
        kind = value.get("type")
        if kind == "thread.started":
            self.session_id = value.get("thread_id")
            return [self.event("session", {"session_id": self.session_id})]
        if kind in ("item.started", "item.completed"):
            item = value.get("item")
            if not isinstance(item, dict):
                return []
            item_type = item.get("type")
            if kind == "item.completed" and item_type == "agent_message":
                self.last_message = item.get("text", "")
                return [self.event("message", {"text": self.last_message})]
            if kind == "item.completed" and item_type == "error":
                return [self.event("error", {"message": item.get("message", ""), "fatal": False})]
            if item_type != "agent_message":
                data = _tool_data(item)
                if kind == "item.started":
                    return [self.event("tool_start", data)]
                data["status"] = item.get("status")
                return [self.event("tool_end", data)]
        if kind == "error":
            return [self.event("error", {"message": value.get("message", ""), "fatal": False})]
        if kind == "turn.failed":
            error = value.get("error")
            message = error.get("message") if isinstance(error, dict) else None
            self.failure = message if isinstance(message, str) else None
            return [self.event("error", {"message": self.failure, "fatal": True})]
        if kind == "turn.completed":
            self.completed = True
            usage = value.get("usage")
            self.usage = {name: count for name, count in usage.items()
                          if name in USAGE_KEYS and type(count) is int and count >= 0} if isinstance(usage, dict) else {}
            return [self.event("usage", dict(self.usage))]
        return []


def stop_reason(stream: CodexStream, exit_code: int, cancelled: bool) -> str:
    """取消优先；只有明确完成且退出码为零才算成功。"""
    if cancelled:
        return "cancelled"
    if stream.failure is not None:
        return "infra_error" if _INFRA_FAILURE.search(stream.failure) else "failed"
    return "completed" if exit_code == 0 and stream.completed else "failed"
