"""twitter_monitor skill — 账号/关键词推文抓取 + 打分过滤。"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

SKILL_NAME = "twitter_monitor"
SKILL_VERSION = "1.1.0"

_SPAM_RE = re.compile(r"(?i)(dm me|giveaway|follow back|like & rt|💰|🚀🚀)")


def _normalize(raw: Dict[str, Any], backend: str) -> Dict[str, Any]:
    return {
        "id": str(raw.get("id") or raw.get("id_str") or raw.get("link", "")),
        "url": raw.get("url") or raw.get("link", ""),
        "author": (raw.get("user") or {}).get("username") or raw.get("author", ""),
        "text": raw.get("rawContent") or raw.get("content") or raw.get("text", ""),
        "created_at": raw.get("date") or raw.get("created_at", ""),
        "lang": raw.get("lang", ""),
        "likes": int(raw.get("likeCount") or raw.get("likes") or 0),
        "retweets": int(raw.get("retweetCount") or raw.get("retweets") or 0),
        "replies": int(raw.get("replyCount") or raw.get("replies") or 0),
        "is_retweet": bool(raw.get("retweetedTweet") or raw.get("is_retweet")),
        "is_reply": bool(raw.get("inReplyToTweetId") or raw.get("is_reply")),
        "backend": backend,
    }


def _via_twscrape(mode: str, target: str, max_tweets: int, **kw) -> List[Dict[str, Any]]:
    try:
        import twscrape
    except ImportError:
        raise RuntimeError("twscrape not installed")
    username = os.environ.get("TWITTER_USERNAME", "")
    password = os.environ.get("TWITTER_PASSWORD", "")
    email = os.environ.get("TWITTER_EMAIL", "")
    email_pass = os.environ.get("TWITTER_EMAIL_PASSWORD", "")
    if not (username and password and email and email_pass):
        raise RuntimeError("Twitter credentials not configured (TWITTER_USERNAME/PASSWORD/EMAIL/EMAIL_PASSWORD)")
    import asyncio
    api = twscrape.API()
    api.pool.add_account(username, password, email, email_pass)
    tweets = asyncio.run(
        api.user_tweets(target.lstrip("@"), limit=max_tweets)
        if mode == "user"
        else api.search(target, limit=max_tweets)
    )
    return [_normalize(t.__dict__ if hasattr(t, "__dict__") else t, "twscrape") for t in tweets]


def _via_nitter(mode: str, target: str, max_tweets: int, **kw) -> List[Dict[str, Any]]:
    try:
        import feedparser
    except ImportError:
        raise RuntimeError("feedparser not installed")
    base = os.environ.get("NITTER_URL", "").rstrip("/")
    if not base:
        raise RuntimeError("NITTER_URL not configured")
    path = f"/{target.lstrip('@')}/rss" if mode == "user" else f"/search/rss?f=tweets&q={target}"
    parsed = feedparser.parse(f"{base}{path}")
    out = []
    for e in parsed.entries[:max_tweets]:
        out.append(_normalize({
            "id": e.get("id"), "link": e.get("link"), "author": target.lstrip("@"),
            "content": e.get("summary", ""), "date": e.get("published", ""),
        }, "nitter"))
    return out


def score_tweet(
    tweet: Dict[str, Any],
    boost_keywords: Optional[List[str]] = None,
    mute_keywords: Optional[List[str]] = None,
    min_text_len: int = 30,
) -> float:
    text = (tweet.get("text") or "").strip()
    low = text.lower()
    for kw in (mute_keywords or []):
        if kw.lower() in low:
            return float("-inf")
    if _SPAM_RE.search(text):
        return float("-inf")
    if len(text) < min_text_len:
        return float("-inf")
    if sum(1 for w in re.split(r'\s+', text) if len(w) >= 3) == 0:
        return float("-inf")
    score = 0.0
    score += math.log1p(tweet.get("likes", 0)) * 1.0
    score += math.log1p(tweet.get("retweets", 0)) * 1.5
    score += math.log1p(tweet.get("replies", 0)) * 0.5
    for kw in (boost_keywords or []):
        if kw.lower() in low:
            score += 2.0
    if re.search(r"https?://", text):
        score += 0.5
    if tweet.get("lang") in ("", "en", "zh"):
        score += 0.3
    return score


def filter_tweets(
    tweets: List[Dict[str, Any]],
    min_score: float = 0.0,
    boost_keywords: Optional[List[str]] = None,
    mute_keywords: Optional[List[str]] = None,
    min_text_len: int = 30,
    top_n: Optional[int] = None,
) -> List[Dict[str, Any]]:
    scored = []
    for t in tweets:
        s = score_tweet(t, boost_keywords, mute_keywords, min_text_len)
        if s > float("-inf") and s >= min_score:
            scored.append({**t, "score": round(s, 2)})
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_n] if top_n else scored


@dataclass
class TwitterMonitorInput:
    mode: str = "user"
    target: str = ""
    max_tweets: int = 20
    include_replies: bool = False
    include_retweets: bool = False
    since_days: int = 7
    min_score: float = 0.0
    boost_keywords: Optional[List[str]] = None
    mute_keywords: Optional[List[str]] = None
    min_text_len: int = 30


@dataclass
class TwitterMonitorOutput:
    target: str = ""
    backend: str = ""
    tweets: List[Dict[str, Any]] = field(default_factory=list)
    raw_count: int = 0
    kept_count: int = 0
    # run() 的错误分支会传 error=，字段缺失会让那条分支直接抛
    # TypeError: unexpected keyword argument 'error'（错误处理反而不可达）。
    # 与 reddit_monitor 等其它 monitor skill 保持一致。
    error: str = ""


def run(input_data: TwitterMonitorInput) -> TwitterMonitorOutput:
    if input_data.mode not in ("user", "keyword"):
        raise ValueError(f"mode 必须是 user/keyword，收到 {input_data.mode!r}")
    errors = []
    tweets: List[Dict[str, Any]] = []
    for name, fn in (("twscrape", _via_twscrape), ("nitter", _via_nitter)):
        try:
            tweets = fn(input_data.mode, input_data.target, input_data.max_tweets)
            if tweets:
                break
            errors.append(f"{name}: empty")
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__}: {e}")
    if not tweets:
        return TwitterMonitorOutput(target=input_data.target, tweets=[],
                                    error="Twitter 抓取失败 → " + " | ".join(errors))

    cutoff = datetime.now(timezone.utc) - timedelta(days=input_data.since_days)
    kept = []
    for t in tweets:
        if not input_data.include_retweets and t.get("is_retweet"):
            continue
        if not input_data.include_replies and t.get("is_reply"):
            continue
        kept.append(t)

    filtered = filter_tweets(
        kept, min_score=input_data.min_score, boost_keywords=input_data.boost_keywords,
        mute_keywords=input_data.mute_keywords, min_text_len=input_data.min_text_len,
        top_n=input_data.max_tweets,
    )
    return TwitterMonitorOutput(
        target=input_data.target,
        backend=kept[0].get("backend", "") if kept else "",
        tweets=filtered,
        raw_count=len(kept),
        kept_count=len(filtered),
    )


def to_dict(obj: TwitterMonitorOutput) -> Dict[str, Any]:
    return {
        "target": obj.target, "backend": obj.backend, "tweets": obj.tweets,
        "raw_count": obj.raw_count, "kept_count": obj.kept_count,
    }


def from_dict(data: Dict[str, Any]) -> TwitterMonitorOutput:
    return TwitterMonitorOutput(
        target=data.get("target", ""), backend=data.get("backend", ""),
        tweets=data.get("tweets", []), raw_count=data.get("raw_count", 0),
        kept_count=data.get("kept_count", 0),
    )


def register(router):
    router.register("twitter_monitor", lambda inp: to_dict(run(inp)))
