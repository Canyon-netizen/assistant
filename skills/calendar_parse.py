"""calendar_parse skill — ICS 解析与生成（VEVENT / TZID / 基础 RRULE）。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SKILL_NAME = "calendar_parse"
SKILL_VERSION = "1.0.0"

PROP_RE = re.compile(r"^(?P<name>[A-Z0-9\-]+)(?P<params>(?:;[^:]*+)?):(?P<value>.*)$")
DATE_FORMATS = ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y%m%d")
KNOWN_VEVENT_PROPS = {
    "UID",
    "SUMMARY",
    "DTSTART",
    "DTEND",
    "LOCATION",
    "DESCRIPTION",
    "RRULE",
    "STATUS",
}


def _unfold(content: str) -> str:
    """RFC 5545 折行：CRLF + 单个空格/制表符表示续行。"""
    return re.sub(r"\r?\n[ \t]", "", content)


def _prop(line: str) -> Optional[Tuple[str, Dict[str, str], str]]:
    """解析一行 `<NAME;PARAM=VALUE>:<VALUE>`。"""
    m = PROP_RE.match(line.strip())
    if not m:
        return None
    params = {
        k.upper(): v
        for k, _, v in (p.partition("=") for p in m.group("params").split(";") if p)
    }
    return m.group("name").upper(), params, m.group("value")


def _parse_dt(value: str, params: Dict[str, str]) -> Optional[datetime]:
    """解析 DTSTART/DTEND 值，支持 UTC (Z) 与 TZID 参数。"""
    for fmt in DATE_FORMATS:
        try:
            dt = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if fmt.endswith("Z"):
            return dt.replace(tzinfo=timezone.utc)
        if "TZID" in params:
            try:
                return dt.replace(tzinfo=ZoneInfo(params["TZID"]))
            except (ZoneInfoNotFoundError, KeyError, ValueError):
                return dt
        return dt
    return None


def _unescape(value: str) -> str:
    """ICS TEXT 转义还原：\\n \\, \\; \\\\。"""
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _parse_rrule(value: str) -> Dict[str, Any]:
    """解析基础 RRULE：FREQ / INTERVAL / COUNT / UNTIL，其余键原样透传。"""
    out: Dict[str, Any] = {}
    for part in value.split(";"):
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        out[key.upper()] = int(val) if val.isdigit() else val
    return out


def parse_ics(content: str) -> Dict[str, Any]:
    """解析 ICS 文本，返回 {calendar_name, events, skipped_properties}。"""
    text = _unfold(content)
    cal_name = "Unknown"
    events: List[Dict[str, Any]] = []
    skipped: List[str] = []
    current: Optional[Dict[str, Any]] = None
    for raw in text.splitlines():
        parsed = _prop(raw)
        if not parsed:
            continue
        name, params, value = parsed
        if name == "X-WR-CALNAME":
            cal_name = _unescape(value)
        elif name == "BEGIN" and value == "VEVENT":
            current = {"uid": "", "summary": "", "location": "", "description": ""}
        elif name == "END" and value == "VEVENT" and current is not None:
            events.append(current)
            current = None
        elif current is not None and name in KNOWN_VEVENT_PROPS:
            if name in ("DTSTART", "DTEND"):
                dt = _parse_dt(value, params)
                current[name.lower()] = dt.isoformat() if dt else None
                if "TZID" in params:
                    current["tzid"] = params["TZID"]
            elif name == "RRULE":
                current["rrule"] = _parse_rrule(value)
            else:
                current[name.lower()] = _unescape(value)
        elif current is not None and name not in ("BEGIN", "END"):
            skipped.append(name)
    return {
        "calendar_name": cal_name,
        "event_count": len(events),
        "events": events,
        "skipped_properties": sorted(set(skipped)),
    }


def _escape(value: str) -> str:
    return (
        str(value).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    )


def _fold(line: str, limit: int = 75) -> str:
    out, rest = "", line
    while len(rest) > limit:
        out += rest[:limit] + "\r\n "
        rest = rest[limit:]
    return out + rest


def build_ics(events: List[Dict[str, Any]], calendar_name: str = "Research Assistant") -> str:
    """把 event dict 列表序列化成 ICS 文本（CRLF + 折行 + 转义）。"""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//research-assistant//calendar_parse//EN",
        f"X-WR-CALNAME:{_escape(calendar_name)}",
    ]
    for i, ev in enumerate(events):
        lines += [
            "BEGIN:VEVENT",
            f"UID:{ev.get('uid') or f'ra-{i}@research-assistant'}",
            f"DTSTAMP:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
        ]
        for key, prop in (("dtstart", "DTSTART"), ("dtend", "DTEND")):
            value = ev.get(key)
            if not value:
                continue
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if dt.tzinfo:
                lines.append(f"{prop}:{dt.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
            else:
                lines.append(f"{prop}:{dt.strftime('%Y%m%dT%H%M%S')}")
        if ev.get("rrule"):
            lines.append("RRULE:" + ";".join(f"{k.upper()}={v}" for k, v in ev["rrule"].items()))
        for key, prop in (("summary", "SUMMARY"), ("location", "LOCATION"), ("description", "DESCRIPTION")):
            if ev.get(key):
                lines.append(f"{prop}:{_escape(ev[key])}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(l) for l in lines) + "\r\n"


@dataclass
class CalendarParseInput:
    action: str
    content: Optional[str] = None
    path: Optional[str] = None
    events: Optional[List[Dict[str, Any]]] = None
    calendar_name: str = "Research Assistant"


@dataclass
class CalendarParseOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def run(input_data: CalendarParseInput) -> CalendarParseOutput:
    """ICS 解析 / 生成入口。"""
    if input_data.action == "parse_ics":
        if not input_data.content and input_data.path:
            try:
                input_data.content = Path(input_data.path).read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                return CalendarParseOutput(result=None, metadata={"error": f"读取失败: {e}"})
        if not input_data.content:
            return CalendarParseOutput(result=None, metadata={"error": "parse_ics 需要 content 或 path"})
        result = parse_ics(input_data.content)
        return CalendarParseOutput(result=result, metadata={})
    if input_data.action == "build_ics":
        if not input_data.events:
            return CalendarParseOutput(result=None, metadata={"error": "build_ics 需要 events 列表"})
        ics = build_ics(input_data.events, calendar_name=input_data.calendar_name)
        result = {"ics": ics, "event_count": len(input_data.events)}
        return CalendarParseOutput(result=result, metadata={})
    return CalendarParseOutput(
        result=None, metadata={"error": f"未知 action: {input_data.action}", "available": ["parse_ics", "build_ics"]}
    )


def to_dict(obj: CalendarParseOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> CalendarParseOutput:
    """Deserialize from dict."""
    if "error" in data:
        return CalendarParseOutput(result=None, metadata=data)
    return CalendarParseOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("calendar_parse", lambda inp: to_dict(run(inp)))
