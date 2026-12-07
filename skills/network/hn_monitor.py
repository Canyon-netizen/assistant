"""hn_monitor skill — Hacker News（Algolia Search API）。"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

SKILL_NAME = "hn_monitor"
SKILL_VERSION = "1.0.0"

ALGOLIA = "https://hn.algolia.com/api/v1"
UA = "research-assistant/1.0"


def _get_json(url: str, timeout: int = 15) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"error": str(e)}


def _normalize(hit: Dict[str, Any]) -> Dict[str, Any]:
    oid = hit.get("objectID", "")
    return {
        "id": int(oid) if str(oid).isdigit() else 0,
        "title": hit.get("title") or hit.get("story_title") or "",
        "url": hit.get("url") or hit.get("story_url") or "",
        "hn_url": f"https://news.ycombinator.com/item?id={oid}",
        "author": hit.get("author", ""),
        "points": int(hit.get("points") or 0),
        "num_comments": int(hit.get("num_comments") or 0),
        "created_at": hit.get("created_at", ""),
        "text": (hit.get("comment_text") or hit.get("story_text") or "")[:3000],
    }


@dataclass
class HNMonitorInput:
    mode: str = "front_page"
    query: Optional[str] = None
    story_id: Optional[int] = None
    min_points: int = 0
    max_items: int = 20
    since_days: int = 7


@dataclass
class HNMonitorOutput:
    mode: str = "front_page"
    items: List[Dict[str, Any]] = field(default_factory=list)
    # run() 的错误分支会传 error=，字段缺失会让那条分支直接抛
    # TypeError: unexpected keyword argument 'error'（错误处理反而不可达）。
    # 与 reddit_monitor 等其它 monitor skill 保持一致。
    error: str = ""


def run(input_data: HNMonitorInput) -> HNMonitorOutput:
    max_items = max(1, min(int(input_data.max_items), 100))
    since = int((datetime.now(timezone.utc) - timedelta(days=input_data.since_days)).timestamp())
    filters = []
    if input_data.min_points > 0:
        filters.append(f"points>{input_data.min_points}")
    if input_data.mode in ("search", "front_page"):
        filters.append(f"created_at_i>{since}")
    numeric = ",".join(filters)

    if input_data.mode == "comments":
        if not input_data.story_id:
            raise ValueError("mode=comments 需要 story_id")
        body = _get_json(f"{ALGOLIA}/items/{input_data.story_id}")
        if "error" in body:
            return HNMonitorOutput(mode="comments", items=[], error=body["error"])
        kids = (body.get("children") or [])[:max_items]
        return HNMonitorOutput(mode="comments", items=[_normalize(k) for k in kids])

    if input_data.mode == "front_page":
        url = f"{ALGOLIA}/search?" + urllib.parse.urlencode(
            {"tags": "story", "numericFilters": numeric, "hitsPerPage": max_items}
        )
    elif input_data.mode == "search":
        if not input_data.query:
            raise ValueError("mode=search 需要 query")
        url = f"{ALGOLIA}/search?" + urllib.parse.urlencode(
            {"query": input_data.query, "tags": "story", "numericFilters": numeric,
             "hitsPerPage": max_items}
        )
    else:
        raise ValueError(f"未知 mode: {input_data.mode!r}")

    body = _get_json(url)
    if "error" in body:
        return HNMonitorOutput(mode=input_data.mode, items=[], error=body["error"])
    hits = body.get("hits", [])
    return HNMonitorOutput(mode=input_data.mode, items=[_normalize(h) for h in hits])


def to_dict(obj: HNMonitorOutput) -> Dict[str, Any]:
    return {"mode": obj.mode, "items": obj.items}


def from_dict(data: Dict[str, Any]) -> HNMonitorOutput:
    return HNMonitorOutput(mode=data.get("mode", "front_page"), items=data.get("items", []))


def register(router):
    router.register("hn_monitor", lambda inp: to_dict(run(inp)))
