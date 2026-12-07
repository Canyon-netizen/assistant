"""reddit_monitor skill — Reddit 公开 JSON 端点读取。"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List

SKILL_NAME = "reddit_monitor"
SKILL_VERSION = "1.0.0"

UA = "macos:research-assistant:v1.0.0 (by /u/research_assistant)"


def _get_json(url: str, timeout: int = 20) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"error": str(e)}


def _normalize(child: Dict[str, Any]) -> Dict[str, Any]:
    d = child.get("data", {})
    return {
        "id": d.get("id", ""),
        "title": d.get("title", ""),
        "url": d.get("url_overridden_by_dest") or d.get("url", ""),
        "permalink": "https://www.reddit.com" + (d.get("permalink") or ""),
        "author": d.get("author", ""),
        "subreddit": d.get("subreddit", ""),
        "score": int(d.get("score", 0)),
        "num_comments": int(d.get("num_comments", 0)),
        "created_utc": datetime.fromtimestamp(d.get("created_utc", 0), tz=timezone.utc).isoformat()
            if d.get("created_utc") else "",
        "selftext": (d.get("selftext") or "")[:4000],
        "flair": d.get("link_flair_text") or "",
        "is_self": bool(d.get("is_self")),
    }


@dataclass
class RedditMonitorInput:
    mode: str = "subreddit"
    target: str = ""
    sort: str = "hot"
    time_filter: str = "week"
    max_posts: int = 20
    min_score: int = 0


@dataclass
class RedditMonitorOutput:
    target: str = ""
    mode: str = "subreddit"
    posts: List[Dict[str, Any]] = field(default_factory=list)
    error: str = ""


def run(input_data: RedditMonitorInput) -> RedditMonitorOutput:
    if input_data.mode not in ("subreddit", "search"):
        raise ValueError(f"mode 必须是 subreddit/search，收到 {input_data.mode!r}")
    max_posts = max(1, min(int(input_data.max_posts), 100))
    if input_data.mode == "subreddit":
        url = f"https://www.reddit.com/r/{input_data.target}/{input_data.sort}.json?" + urllib.parse.urlencode(
            {"limit": max_posts, "t": input_data.time_filter, "raw_json": 1}
        )
    else:
        url = "https://www.reddit.com/search.json?" + urllib.parse.urlencode(
            {"q": input_data.target, "sort": "relevance", "t": input_data.time_filter,
             "limit": max_posts, "raw_json": 1}
        )
    body = _get_json(url)
    if "error" in body:
        return RedditMonitorOutput(target=input_data.target, mode=input_data.mode, posts=[],
                                   error=body["error"])
    children = (body.get("data") or {}).get("children", [])
    posts = [_normalize(c) for c in children if c.get("kind") == "t3"]
    posts = [p for p in posts if p.get("score", 0) >= input_data.min_score]
    posts.sort(key=lambda p: (p["score"], p["created_utc"]), reverse=True)
    return RedditMonitorOutput(target=input_data.target, mode=input_data.mode,
                              posts=posts[:max_posts])


def to_dict(obj: RedditMonitorOutput) -> Dict[str, Any]:
    return {"target": obj.target, "mode": obj.mode, "posts": obj.posts, "error": obj.error}


def from_dict(data: Dict[str, Any]) -> RedditMonitorOutput:
    return RedditMonitorOutput(
        target=data.get("target", ""), mode=data.get("mode", "subreddit"),
        posts=data.get("posts", []), error=data.get("error", ""),
    )


def register(router):
    router.register("reddit_monitor", lambda inp: to_dict(run(inp)))
