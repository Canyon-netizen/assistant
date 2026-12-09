"""todoist_api skill — Todoist REST v2 客户端。"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SKILL_NAME = "todoist_api"
SKILL_VERSION = "1.0.0"

TODOIST_API = "https://api.todoist.com/rest/v2"
TIMEOUT = 20
TOKEN_HINT = (
    "缺少 TODOIST_API_TOKEN：到 Todoist -> Settings -> Integrations -> "
    "Developer -> API token 生成后 export TODOIST_API_TOKEN=..."
)


def _token() -> str:
    token = (os.environ.get("TODOIST_API_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(TOKEN_HINT)
    return token


def _request(method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Any:
    """发一次 Todoist 请求，把 HTTP/网络异常翻译成 RuntimeError。"""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{TODOIST_API}{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {_token()}",
            "Content-Type": "application/json",
            "User-Agent": "research-assistant/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:200]
        if e.code in (401, 403):
            raise RuntimeError(f"Todoist 鉴权失败({e.code})，请重新生成 token: {detail}") from e
        if e.code == 429:
            raise RuntimeError("Todoist 限流(429)，请稍后重试") from e
        raise RuntimeError(f"Todoist HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Todoist 网络不可达: {e.reason}") from e
    return json.loads(body) if body.strip() else {}


def _normalize_task(raw: Dict[str, Any]) -> Dict[str, Any]:
    """只保留对 LLM/用户有用的字段，避免把整个 Todoist 对象塞进上下文。"""
    due = raw.get("due") or {}
    return {
        "id": raw.get("id"),
        "content": raw.get("content"),
        "description": raw.get("description", ""),
        "project_id": raw.get("project_id"),
        "due": due.get("string") or due.get("date"),
        "priority": raw.get("priority", 1),
        "labels": raw.get("labels", []),
        "url": raw.get("url"),
    }


def _resolve_project_id(project_id: Optional[str], project_name: Optional[str]) -> Optional[str]:
    """project_name -> id（大小写不敏感精确匹配）。"""
    if project_id or not project_name:
        return project_id
    for proj in _request("GET", "/projects"):
        if str(proj.get("name", "")).lower() == project_name.lower():
            return str(proj["id"])
    raise RuntimeError(f"没找到项目: {project_name}")


@dataclass
class TodoistApiInput:
    action: str
    project_id: Optional[str] = None
    project_name: Optional[str] = None
    task_id: Optional[str] = None
    content: Optional[str] = None
    description: str = ""
    due_string: Optional[str] = None
    priority: int = 1
    labels: Optional[List[str]] = None
    filter_query: Optional[str] = None


@dataclass
class TodoistApiOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def run(input_data: TodoistApiInput) -> TodoistApiOutput:
    """Todoist 任务/项目操作入口。错误统一返回 {error, local_fallback}。"""
    try:
        if input_data.action == "list_projects":
            return TodoistApiOutput(result={"projects": _request("GET", "/projects")}, metadata={})
        if input_data.action == "create_project":
            if not input_data.project_name:
                return TodoistApiOutput(result=None, metadata={"error": "create_project 需要 project_name"})
            return TodoistApiOutput(
                result={"project": _request("POST", "/projects", {"name": input_data.project_name})}, metadata={}
            )
        if input_data.action in (
            "list_tasks",
            "create_task",
            "update_task",
            "complete_task",
            "delete_task",
        ):
            pid = _resolve_project_id(input_data.project_id, input_data.project_name)
            if input_data.action == "list_tasks":
                query = f"?project_id={pid}" if pid else ""
                if input_data.filter_query:
                    query = f"?filter={urllib.parse.quote(input_data.filter_query)}"
                tasks = _request("GET", f"/tasks{query}")
                return TodoistApiOutput(
                    result={"tasks": [_normalize_task(t) for t in tasks], "task_count": len(tasks)}, metadata={}
                )
            if input_data.action == "create_task":
                if not input_data.content:
                    return TodoistApiOutput(result=None, metadata={"error": "create_task 需要 content"})
                payload: Dict[str, Any] = {
                    "content": input_data.content,
                    "priority": max(1, min(int(input_data.priority), 4)),
                }
                if pid:
                    payload["project_id"] = pid
                for key, value in (
                    ("description", input_data.description),
                    ("due_string", input_data.due_string),
                    ("labels", input_data.labels),
                ):
                    if value:
                        payload[key] = value
                return TodoistApiOutput(
                    result={"task": _normalize_task(_request("POST", "/tasks", payload)), "ok": True}, metadata={}
                )
            if input_data.action == "update_task":
                if not input_data.task_id:
                    return TodoistApiOutput(result=None, metadata={"error": "update_task 需要 task_id"})
                payload = {
                    k: v
                    for k, v in (
                        ("content", input_data.content),
                        ("description", input_data.description or None),
                        ("due_string", input_data.due_string),
                        ("labels", input_data.labels),
                    )
                    if v
                }
                if not payload:
                    return TodoistApiOutput(result=None, metadata={"error": "update_task 至少要给一个要改的字段"})
                return TodoistApiOutput(
                    result={
                        "task": _normalize_task(_request("POST", f"/tasks/{input_data.task_id}", payload)),
                        "ok": True,
                    },
                    metadata={},
                )
            if input_data.action == "complete_task":
                if not input_data.task_id:
                    return TodoistApiOutput(result=None, metadata={"error": "complete_task 需要 task_id"})
                _request("POST", f"/tasks/{input_data.task_id}/close")
                return TodoistApiOutput(result={"ok": True, "completed": input_data.task_id}, metadata={})
            if not input_data.task_id:
                return TodoistApiOutput(result=None, metadata={"error": "delete_task 需要 task_id"})
            _request("DELETE", f"/tasks/{input_data.task_id}")
            return TodoistApiOutput(result={"ok": True, "deleted": input_data.task_id}, metadata={})
    except RuntimeError as e:
        return TodoistApiOutput(
            result=None,
            metadata={
                "error": str(e),
                "local_fallback": "没有 token 或网络不可用时，改用本地 markdown/JSON 清单",
            },
        )
    return TodoistApiOutput(result=None, metadata={"error": f"未知 action: {input_data.action}"})


def to_dict(obj: TodoistApiOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> TodoistApiOutput:
    """Deserialize from dict."""
    if "error" in data:
        return TodoistApiOutput(result=None, metadata=data)
    return TodoistApiOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("todoist_api", lambda inp: to_dict(run(inp)))
