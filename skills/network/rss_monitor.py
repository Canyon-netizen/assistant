"""rss_monitor skill — RSS/Atom/JSON Feed 解析与状态持久化。"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

SKILL_NAME = "rss_monitor"
SKILL_VERSION = "1.1.0"

DEFAULT_STATE = "data/rss_state.json"


def _to_iso(struct_time) -> str:
    if not struct_time:
        return ""
    return datetime(*struct_time[:6], tzinfo=timezone.utc).isoformat()


def _entry_id(e: Any) -> str:
    return e.get("guid") or e.get("id") or e.get("link") or (
        f"{e.get('title', '')}|{e.get('published', '')}"
    )


def _load_state(path: str) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {"version": 1, "feeds": {}}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"version": 1, "feeds": {}}


def _save_state(path: str, state: Dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def filter_new(
    feed_url: str,
    entries: List[Dict[str, Any]],
    state_path: str = DEFAULT_STATE,
    max_seen: int = 500,
) -> List[Dict[str, Any]]:
    state = _load_state(state_path)
    feed = state["feeds"].setdefault(feed_url, {"seen": [], "last_check": ""})
    seen: Set[str] = set(feed["seen"])
    new_entries = [e for e in entries if e.get("id") and e["id"] not in seen]
    feed["seen"] = (feed["seen"] + [e["id"] for e in new_entries])[-max_seen:]
    feed["last_check"] = datetime.now(timezone.utc).isoformat()
    _save_state(state_path, state)
    return new_entries


def run(
    feed_url: str,
    max_entries: int = 20,
    since: Optional[str] = None,
    full_text: bool = False,
    only_new: bool = True,
    state_file: str = DEFAULT_STATE,
    max_seen_per_feed: int = 500,
) -> Dict[str, Any]:
    """抓取并归一化 feed。"""
    try:
        import feedparser
    except ImportError:
        return {
            "error": "feedparser not installed",
            "feed_title": "",
            "feed_link": feed_url,
            "entries": [],
            "new_count": 0,
        }

    parsed = feedparser.parse(
        feed_url,
        agent="research-assistant/1.0 (+rss_monitor)",
        request_headers={"Accept": "application/rss+xml, application/atom+xml, */*"},
    )
    if parsed.bozo and not parsed.entries:
        return {
            "error": f"feed 解析失败: {parsed.bozo_exception}",
            "feed_title": parsed.feed.get("title", ""),
            "feed_link": parsed.feed.get("link", feed_url),
            "entries": [],
            "new_count": 0,
        }

    cutoff = None
    if since:
        cutoff = datetime.fromisoformat(since.replace("Z", "+00:00"))
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=timezone.utc)

    out: List[Dict[str, Any]] = []
    for e in parsed.entries:
        published = _to_iso(e.get("published_parsed") or e.get("updated_parsed"))
        if cutoff and published:
            try:
                if datetime.fromisoformat(published) < cutoff:
                    continue
            except ValueError:
                pass
        content = ""
        if full_text:
            blocks = e.get("content") or []
            content = blocks[0].get("value", "") if blocks else e.get("summary", "")
        out.append({
            "id": _entry_id(e),
            "title": (e.get("title") or "").strip(),
            "link": e.get("link", ""),
            "author": e.get("author", ""),
            "published": published,
            "summary": content if full_text else (e.get("summary") or "").strip(),
            "tags": [t.get("term", "") for t in e.get("tags", [])],
        })

    out.sort(key=lambda x: x["published"], reverse=True)
    entries = out[: max(1, min(int(max_entries), 200))]
    new_count = 0
    if only_new:
        filtered = filter_new(feed_url, entries, state_file, max_seen_per_feed)
        new_count = len(filtered)
        entries = filtered

    return {
        "feed_title": parsed.feed.get("title", ""),
        "feed_link": parsed.feed.get("link", feed_url),
        "entries": entries,
        "new_count": new_count,
    }


def to_dict(obj: Dict[str, Any]) -> Dict[str, Any]:
    return obj


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    return data


def register(router):
    router.register("rss_monitor", run)
