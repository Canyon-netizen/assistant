"""calendar_event skill — 本地事件 CRUD / 冲突检测 / 自然语言时间。"""
from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from skills.office.calendar_parse import build_ics

SKILL_NAME = "calendar_event"
SKILL_VERSION = "1.1.0"

STORE_PATH = Path(
    os.environ.get("CALENDAR_STORE")
    or Path.home() / ".research-assistant" / "calendar.json"
)

CN_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
REL_DAYS = {"today": 0, "今天": 0, "tomorrow": 1, "明天": 1, "后天": 2}
TIME_RE = re.compile(r"(\d{1,2})\s*[:：点]\s*(\d{0,2})|(\d{1,2})\s*(am|pm)")
CN_WEEK_RE = re.compile(r"(下|这|本)?(?:周|星期)([一二三四五六日天])\s*(.*)")


def _load_store() -> List[Dict[str, Any]]:
    """读本地事件库；文件损坏时备份为 .bak 后返回空表。"""
    if not STORE_PATH.exists():
        return []
    try:
        data = json.loads(STORE_PATH.read_text(encoding="utf-8"))
        return data.get("events", []) if isinstance(data, dict) else list(data)
    except (OSError, ValueError):
        STORE_PATH.replace(STORE_PATH.with_suffix(".json.bak"))
        return []


def _save_store(events: List[Dict[str, Any]]) -> None:
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STORE_PATH.write_text(
        json.dumps({"events": events}, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def parse_when(text: str, base: Optional[datetime] = None) -> Optional[datetime]:
    """自然语言/ISO 时间解析：today/tomorrow/今天/明天/后天 + 周X + HH:MM。"""
    from dateutil import parser as dtparser

    if not text or not str(text).strip():
        return None
    base = (base or datetime.now()).replace(second=0, microsecond=0)
    raw = str(text).strip().lower()
    day, rest, relative = base, raw, False

    for key, offset in REL_DAYS.items():
        if raw.startswith(key):
            day, rest, relative = base + timedelta(days=offset), raw[len(key):], True
            break
    else:
        m = CN_WEEK_RE.match(raw)
        if m:
            offset = 7 if m.group(1) == "下" else 0
            delta = (CN_WEEKDAY[m.group(2)] - base.weekday()) % 7 + offset
            day, rest, relative = base + timedelta(days=delta), m.group(3), True

    if relative:
        tm = TIME_RE.search(rest)
        # 第二分支覆盖 "3pm" / "10 am" 这类不带冒号的写法（此时 group(1) 为 None）
        hour = int(tm.group(1) or tm.group(3)) if tm else 9
        minute = int(tm.group(2) or 0) if (tm and tm.group(1)) else 0
        if re.search(r"(pm|下午|晚上)", rest) and hour < 12:
            hour += 12
        return day.replace(hour=hour % 24, minute=minute)

    try:
        return dtparser.parse(raw, default=base.replace(hour=9, minute=0))
    except (ValueError, OverflowError):
        return None


def find_conflicts(
    events: List[Dict[str, Any]], start: datetime, end: datetime, ignore_id: Optional[str] = None
) -> List[Dict[str, Any]]:
    """半开区间重叠检测：[start, end) 与既有事件相交即为冲突。"""
    out: List[Dict[str, Any]] = []
    for ev in events:
        if ev.get("id") == ignore_id:
            continue
        ev_start = datetime.fromisoformat(ev["start"])
        ev_end = datetime.fromisoformat(ev["end"])
        if start < ev_end and ev_start < end:
            out.append(
                {
                    "event_id": ev["id"],
                    "title": ev.get("title", ""),
                    "start": ev["start"],
                    "end": ev["end"],
                    "overlap_minutes": int(
                        (min(end, ev_end) - max(start, ev_start)).total_seconds() // 60
                    ),
                }
            )
    return sorted(out, key=lambda c: c["start"])


@dataclass
class CalendarEventInput:
    action: str
    title: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None
    event_id: Optional[str] = None
    location: str = ""
    description: str = ""
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    duration_minutes: int = 60


@dataclass
class CalendarEventOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def run(input_data: CalendarEventInput) -> CalendarEventOutput:
    """本地日历事件入口：add / list / update / delete / conflicts / export_ics。"""
    events = _load_store()
    if input_data.action in ("add", "conflicts", "update"):
        if not input_data.start:
            return CalendarEventOutput(
                result=None,
                metadata={"error": "需要 start（ISO 或自然语言）", "action": input_data.action},
            )
        dt_start = parse_when(input_data.start)
        if dt_start is None:
            return CalendarEventOutput(
                result=None,
                metadata={
                    "error": f"无法解析时间: {input_data.start}",
                    "supported_examples": ["2026-10-01T09:00", "tomorrow 3pm", "下周三 10:00"],
                },
            )
        dt_end = parse_when(input_data.end) if input_data.end else dt_start + timedelta(minutes=input_data.duration_minutes)
        if dt_end is None:
            return CalendarEventOutput(
                result=None, metadata={"error": f"无法解析结束时间: {input_data.end}"}
            )
        if dt_end <= dt_start:
            return CalendarEventOutput(
                result=None,
                metadata={
                    "error": "end 必须晚于 start",
                    "start": dt_start.isoformat(),
                    "end": dt_end.isoformat(),
                },
            )
        conflicts = find_conflicts(events, dt_start, dt_end, ignore_id=input_data.event_id)
        if input_data.action == "conflicts":
            return CalendarEventOutput(
                result={
                    "conflicts": conflicts,
                    "conflict_count": len(conflicts),
                    "parsed_start": dt_start.isoformat(),
                    "parsed_end": dt_end.isoformat(),
                },
                metadata={},
            )
        payload = {
            "title": input_data.title or "(untitled)",
            "start": dt_start.isoformat(),
            "end": dt_end.isoformat(),
            "location": input_data.location,
            "description": input_data.description,
        }
        if input_data.action == "add":
            payload["id"] = uuid.uuid4().hex[:12]
            events.append(payload)
            _save_store(events)
            return CalendarEventOutput(
                result={"event": payload, "conflicts": conflicts, "store_path": str(STORE_PATH)}, metadata={}
            )
        target = next((e for e in events if e.get("id") == input_data.event_id), None)
        if target is None:
            return CalendarEventOutput(result=None, metadata={"error": f"事件不存在: {input_data.event_id}"})
        target.update(payload)
        _save_store(events)
        return CalendarEventOutput(
            result={"event": target, "conflicts": conflicts, "store_path": str(STORE_PATH)}, metadata={}
        )

    if input_data.action == "delete":
        remaining = [e for e in events if e.get("id") != input_data.event_id]
        if len(remaining) == len(events):
            return CalendarEventOutput(result=None, metadata={"error": f"事件不存在: {input_data.event_id}"})
        _save_store(remaining)
        return CalendarEventOutput(result={"deleted": input_data.event_id, "event_count": len(remaining)}, metadata={})

    if input_data.action == "list":
        lower = parse_when(input_data.date_from) or datetime.now().replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        upper = parse_when(input_data.date_to) or lower + timedelta(days=7)
        window = [e for e in events if lower <= datetime.fromisoformat(e["start"]) <= upper]
        window.sort(key=lambda e: e["start"])
        return CalendarEventOutput(
            result={"events": window, "event_count": len(window), "store_path": str(STORE_PATH)}, metadata={}
        )

    if input_data.action == "export_ics":
        return CalendarEventOutput(
            result={"ics": build_ics(events, calendar_name="Research Assistant"), "event_count": len(events)},
            metadata={},
        )

    return CalendarEventOutput(
        result=None,
        metadata={
            "error": f"未知 action: {input_data.action}",
            "available": ["add", "list", "update", "delete", "conflicts", "export_ics"],
        },
    )


def to_dict(obj: CalendarEventOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> CalendarEventOutput:
    """Deserialize from dict."""
    if "error" in data:
        return CalendarEventOutput(result=None, metadata=data)
    return CalendarEventOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("calendar_event", lambda inp: to_dict(run(inp)))
