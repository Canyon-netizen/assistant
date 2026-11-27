"""things_import skill — Markdown/Things 互转 + 本地 JSON 存储。"""
from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

SKILL_NAME = "things_import"
SKILL_VERSION = "1.1.0"

DEFAULT_STORE = Path.home() / ".research-assistant" / "tasks.json"
CHECKBOX_RE = re.compile(r"^\s*[-*+]\s+\[(?P<mark>[ xX])\]\s+(?P<body>.+?)\s*$")
TAG_RE = re.compile(r"(?:^|\s)@([\w\-/]+)")
PROJECT_RE = re.compile(r"(?:^|\s)//([\w\-/]+)")
DUE_RE = re.compile(r"(?:^|\s)!(\d{4}-\d{2}-\d{2}|today|tomorrow)")
PRIORITY_RE = re.compile(r"(?:^|\s)!(high|low)(?:\s|$)")


def parse_markdown(markdown: str, default_project: str = "") -> List[Dict[str, Any]]:
    """解析 `- [ ] xxx @tag //proj !due` 行为任务 dict。"""
    tasks: List[Dict[str, Any]] = []
    for line in (markdown or "").splitlines():
        m = CHECKBOX_RE.match(line)
        if not m:
            continue
        body = m.group("body")
        due_match = DUE_RE.search(body)
        due = due_match.group(1) if due_match else None
        if due in ("today", "tomorrow"):
            due = (datetime.now() + timedelta(days=0 if due == "today" else 1)).strftime("%Y-%m-%d")
        project_match = PROJECT_RE.search(body)
        priority_match = PRIORITY_RE.search(body)
        title = PROJECT_RE.sub("", TAG_RE.sub("", DUE_RE.sub("", PRIORITY_RE.sub("", body))))
        tasks.append(
            {
                "id": uuid.uuid4().hex[:12],
                "content": title.strip() or body.strip(),
                "done": m.group("mark").lower() == "x",
                "project": project_match.group(1) if project_match else default_project,
                "tags": sorted(set(TAG_RE.findall(body))),
                "due": due,
                "priority": priority_match.group(1) if priority_match else None,
            }
        )
    return tasks


def to_markdown(tasks: List[Dict[str, Any]], with_meta: bool = True) -> str:
    """任务 dict -> markdown checklist（含 Things 风格元数据）。"""
    lines = []
    for t in tasks:
        mark = "x" if t.get("done") else " "
        suffix = ""
        if with_meta:
            if t.get("project"):
                suffix += f" //{t['project']}"
            suffix += "".join(f" @{tag}" for tag in t.get("tags") or [])
            if t.get("due"):
                suffix += f" !{t['due']}"
        lines.append(f"- [{mark}] {t.get('content', '').strip()}{suffix}")
    return "\n".join(lines) + ("\n" if lines else "")


def to_things_url(task: Dict[str, Any]) -> str:
    """生成 things:///add 深链（macOS Things 3），无需 token。"""
    import urllib.parse

    params = {"title": task.get("content", "")}
    if task.get("due"):
        params["when"] = str(task["due"])
    if task.get("tags"):
        params["tags"] = ",".join(task["tags"])
    if task.get("project"):
        params["list"] = task["project"]
    return "things:///add?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def _store_path(override: Optional[str] = None) -> Path:
    return Path(override or os.environ.get("TASKS_STORE") or DEFAULT_STORE)


def _load(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("tasks", []) if isinstance(data, dict) else list(data)
    except (OSError, ValueError):
        path.replace(path.with_suffix(".json.bak"))
        return []


def _save(path: Path, tasks: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"tasks": tasks}, ensure_ascii=False, indent=2), encoding="utf-8"
    )


@dataclass
class ThingsImportInput:
    action: str
    markdown: Optional[str] = None
    tasks: Optional[List[Dict[str, Any]]] = None
    task_id: Optional[str] = None
    content: Optional[str] = None
    due: Optional[str] = None
    tags: Optional[List[str]] = None
    project: str = ""
    store_path: Optional[str] = None


@dataclass
class ThingsImportOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def run(input_data: ThingsImportInput) -> ThingsImportOutput:
    """本地清单入口。"""
    path = _store_path(input_data.store_path)
    if input_data.action == "parse_markdown":
        parsed = parse_markdown(input_data.markdown or "")
        return ThingsImportOutput(result={"tasks": parsed, "task_count": len(parsed)}, metadata={})
    if input_data.action == "to_markdown":
        return ThingsImportOutput(
            result={"markdown": to_markdown(input_data.tasks or []), "task_count": len(input_data.tasks or [])},
            metadata={},
        )
    if input_data.action == "to_things_url":
        if not input_data.tasks:
            return ThingsImportOutput(result=None, metadata={"error": "to_things_url 需要 tasks 列表"})
        return ThingsImportOutput(result={"things_url": to_things_url(input_data.tasks[0])}, metadata={})

    stored = _load(path)
    if input_data.action == "local_list":
        return ThingsImportOutput(
            result={"tasks": stored, "task_count": len(stored), "store_path": str(path)}, metadata={}
        )
    if input_data.action == "local_add":
        if not input_data.content:
            return ThingsImportOutput(result=None, metadata={"error": "local_add 需要 content"})
        task = {
            "id": uuid.uuid4().hex[:12],
            "content": input_data.content,
            "done": False,
            "project": input_data.project,
            "tags": input_data.tags or [],
            "due": input_data.due,
        }
        stored.append(task)
        _save(path, stored)
        return ThingsImportOutput(
            result={"task": task, "task_count": len(stored), "store_path": str(path)}, metadata={}
        )
    if input_data.action == "local_complete":
        target = next((t for t in stored if t.get("id") == input_data.task_id), None)
        if target is None:
            return ThingsImportOutput(result=None, metadata={"error": f"任务不存在: {input_data.task_id}"})
        target["done"] = True
        _save(path, stored)
        return ThingsImportOutput(result={"task": target, "store_path": str(path)}, metadata={})
    if input_data.action == "local_delete":
        remaining = [t for t in stored if t.get("id") != input_data.task_id]
        if len(remaining) == len(stored):
            return ThingsImportOutput(result=None, metadata={"error": f"任务不存在: {input_data.task_id}"})
        _save(path, remaining)
        return ThingsImportOutput(result={"deleted": input_data.task_id, "task_count": len(remaining)}, metadata={})
    if input_data.action == "local_sync_from_markdown":
        incoming = parse_markdown(input_data.markdown or "")
        existing = {(t.get("content") or "").strip().lower() for t in stored}
        added = [t for t in incoming if t["content"].strip().lower() not in existing]
        _save(path, stored + added)
        return ThingsImportOutput(
            result={
                "tasks": added,
                "task_count": len(stored) + len(added),
                "added_count": len(added),
                "store_path": str(path),
            },
            metadata={},
        )
    return ThingsImportOutput(result=None, metadata={"error": f"未知 action: {input_data.action}"})


def to_dict(obj: ThingsImportOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> ThingsImportOutput:
    """Deserialize from dict."""
    if "error" in data:
        return ThingsImportOutput(result=None, metadata=data)
    return ThingsImportOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("things_import", lambda inp: to_dict(run(inp)))
