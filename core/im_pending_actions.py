"""保存需要用户二次确认的短期 IM 操作。"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from uuid import uuid4

from core.file_io import atomic_json_write
from core.paths import data_root

ACTION_ID_RE = re.compile(r"^del_[a-f0-9]{6,16}$")
MAX_DELETE_PROJECTS = 20
_MAX_PENDING = 50
_LOCK = threading.Lock()
_NOT_FOUND = "当前没有匹配的待确认删除操作，确认单可能已过期。"


def _load(path):
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(records, list):
        raise ValueError("待确认操作记录格式无效")
    now = time.time()
    live = [record for record in records if record["expires_at"] > now]
    if len(live) != len(records):
        atomic_json_write(path, live)
    return live


def _matches(record, channel, sender_id, chat_id):
    return (record["channel"] == channel and record["sender_id"] == sender_id
            and record["chat_id"] in ("", chat_id))


def create_pending_delete_projects(
    project_ids: list[str], *, channel: str, sender_id: str, chat_id: str = "", ttl_s: float = 600.0,
) -> dict:
    from app.backend.research_projects import ProjectStore, identifier

    ids = list(dict.fromkeys(identifier(pid) for pid in project_ids))
    if not 1 <= len(ids) <= MAX_DELETE_PROJECTS:
        raise ValueError(f"每张确认单须包含 1 至 {MAX_DELETE_PROJECTS} 个课题")
    if not channel or not sender_id or not math.isfinite(ttl_s):
        raise ValueError("待确认操作需要有效的身份和有效期")

    store = ProjectStore()
    projects = [store.get(pid) for pid in ids]
    active = [project["title"] for project in projects if project["status"] != "archived"]
    if active:
        raise ValueError(f"请先归档以下课题：{'、'.join(active)}")
    items = [{key: project[key] for key in ("id", "title", "stage", "revision")} for project in projects]
    path = data_root() / "im_pending_actions.json"
    with _LOCK:
        records = _load(path)
        existing = {record["action_id"] for record in records}
        action_id = f"del_{uuid4().hex[:6]}"
        while action_id in existing:
            action_id = f"del_{uuid4().hex[:6]}"
        now = time.time()
        record = {"action_id": action_id, "kind": "delete_archived_projects",
                  "channel": channel, "sender_id": sender_id, "chat_id": chat_id,
                  "items": items, "created_at": now, "expires_at": now + ttl_s}
        atomic_json_write(path, (records + [record])[-_MAX_PENDING:])
        return record


def list_pending_actions(*, channel: str, sender_id: str, chat_id: str = "") -> list[dict]:
    with _LOCK:
        records = _load(data_root() / "im_pending_actions.json")
        return [record for record in records if _matches(record, channel, sender_id, chat_id)]


def _select(records, action_id, channel, sender_id, chat_id):
    if action_id and not ACTION_ID_RE.fullmatch(action_id):
        return "invalid", "请输入有效的删除确认号，例如 del_a1b2c3。", None
    matches = [record for record in records if _matches(record, channel, sender_id, chat_id)
               and (not action_id or record["action_id"] == action_id)]
    if not matches:
        message = _NOT_FOUND if action_id else "当前没有待确认的删除操作。"
        return "not_found", message, None
    if len(matches) > 1:
        ids = "、".join(record["action_id"] for record in matches)
        return "invalid", f"存在多条待确认操作，请指定确认号：{ids}", None
    return "ok", "", matches[0]


def _title(item):
    # 保留列表行边界，避免课题名中的 Markdown 改变确认卡片的结构。
    title = " ".join(item["title"].split())
    return re.sub(r"([\\`*_\[\]~<>!|])", r"\\\1", title)


def confirm_pending_action(
    action_id: str = "", *, channel: str, sender_id: str, chat_id: str = "",
) -> tuple[str, str, dict]:
    from app.backend.research_projects import ProjectConflict, ProjectStore

    path = data_root() / "im_pending_actions.json"
    with _LOCK:
        records = _load(path)
        status, message, record = _select(records, action_id, channel, sender_id, chat_id)
        if record is None:
            return status, message, {}
        store = ProjectStore()
        deleted, skipped = [], []
        for item in record["items"]:
            try:
                store.delete(item["id"], expected_revision=item["revision"])
            except KeyError:
                skipped.append(dict(item, reason="课题已不存在"))
            except ProjectConflict:
                skipped.append(dict(item, reason="课题已修改或恢复，请重新发起删除确认"))
            else:
                deleted.append(item)
        records.remove(record)
        atomic_json_write(path, records)
    lines = [f"已永久删除 {len(deleted)} 个课题，跳过 {len(skipped)} 个。"]
    lines.extend(f"- 已删除 · {_title(item)}" for item in deleted)
    lines.extend(f"- 已跳过 · {_title(item)}（{item['reason']}）" for item in skipped)
    return "ok", "\n".join(lines), {"action_id": record["action_id"], "deleted": deleted, "skipped": skipped}


def cancel_pending_action(
    action_id: str = "", *, channel: str, sender_id: str, chat_id: str = "",
) -> tuple[str, str]:
    path = data_root() / "im_pending_actions.json"
    with _LOCK:
        records = _load(path)
        status, message, record = _select(records, action_id, channel, sender_id, chat_id)
        if record is None:
            return status, message
        records.remove(record)
        atomic_json_write(path, records)
    return "ok", f"已取消待删除操作 {record['action_id']}。"
