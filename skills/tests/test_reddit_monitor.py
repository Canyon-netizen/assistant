"""Tests for reddit_monitor skill."""
from __future__ import annotations

import pytest

from skills.network.reddit_monitor import (
    _normalize, _get_json,
    RedditMonitorInput, RedditMonitorOutput,
    run, to_dict, from_dict,
)


class TestNormalize:
    def test_extracts_all_fields(self):
        child = {
            "kind": "t3",
            "data": {
                "id": "abc123",
                "title": "Test Post",
                "url_overridden_by_dest": "https://example.com",
                "permalink": "/r/test/comments/abc/test/",
                "author": "user1",
                "subreddit": "MachineLearning",
                "score": 42,
                "num_comments": 10,
                "created_utc": 1704067200,
                "selftext": "Post body",
                "link_flair_text": "Discussion",
                "is_self": True,
            },
        }
        n = _normalize(child)
        assert n["id"] == "abc123"
        assert n["title"] == "Test Post"
        assert n["score"] == 42
        assert n["flair"] == "Discussion"
        assert n["is_self"] is True

    def test_handles_missing_fields(self):
        child = {"kind": "t3", "data": {"id": "xyz"}}
        n = _normalize(child)
        assert n["id"] == "xyz"
        assert n["title"] == ""
        assert n["score"] == 0


class TestGetJson:
    def test_returns_error_on_failure(self):
        result = _get_json("https://this-domain-does-not-exist-12345.com/feed")
        assert "error" in result


class TestRun:
    def test_rejects_invalid_mode(self):
        inp = RedditMonitorInput(mode="invalid", target="test")
        with pytest.raises(ValueError, match="subreddit/search"):
            run(inp)

    def test_returns_reddit_monitor_output(self):
        inp = RedditMonitorInput(mode="subreddit", target="test", max_posts=5)
        out = run(inp)
        assert isinstance(out, RedditMonitorOutput)

    def test_max_posts_bounds(self):
        inp = RedditMonitorInput(mode="subreddit", target="test", max_posts=500)
        out = run(inp)
        # Should not crash regardless of network


class TestSerialization:
    def test_to_dict(self):
        obj = RedditMonitorOutput(target="test", posts=[])
        d = to_dict(obj)
        assert d["target"] == "test"

    def test_from_dict(self):
        d = {"target": "test", "posts": []}
        obj = from_dict(d)
        assert obj.target == "test"
