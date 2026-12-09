"""Tests for hn_monitor skill."""
from __future__ import annotations

import pytest

from skills.network.hn_monitor import (
    _normalize, _get_json,
    HNMonitorInput, HNMonitorOutput,
    run, to_dict, from_dict,
)


class TestNormalize:
    def test_extracts_all_fields(self):
        hit = {
            "objectID": "12345",
            "title": "HN Story Title",
            "url": "https://example.com/article",
            "author": "user123",
            "points": 42,
            "num_comments": 10,
            "created_at": "2025-01-01T12:00:00Z",
            "story_text": "Body text here",
        }
        n = _normalize(hit)
        assert n["id"] == 12345
        assert n["title"] == "HN Story Title"
        assert n["points"] == 42
        assert n["text"] == "Body text here"

    def test_objectid_to_int(self):
        hit = {"objectID": "99999", "title": "Test", "author": "a", "points": 1, "num_comments": 0}
        n = _normalize(hit)
        assert isinstance(n["id"], int)
        assert n["id"] == 99999

    def test_objectid_non_digit(self):
        hit = {"objectID": "abc", "title": "Test", "author": "a", "points": 1, "num_comments": 0}
        n = _normalize(hit)
        assert n["id"] == 0

    def test_comment_text_fallback(self):
        hit = {"objectID": "1", "comment_text": "Comment body", "author": "a", "points": 0, "num_comments": 0}
        n = _normalize(hit)
        assert n["text"] == "Comment body"

    def test_story_url_fallback(self):
        hit = {"objectID": "1", "story_url": "https://story.url", "author": "a", "points": 0, "num_comments": 0}
        n = _normalize(hit)
        assert n["url"] == "https://story.url"

    def test_text_truncated(self):
        hit = {"objectID": "1", "comment_text": "x" * 5000, "author": "a", "points": 0, "num_comments": 0}
        n = _normalize(hit)
        assert len(n["text"]) == 3000


class TestGetJson:
    def test_returns_error_on_failure(self):
        result = _get_json("https://nonexistent-12345.invalid/")
        assert "error" in result


class TestRun:
    def test_unknown_mode_raises(self):
        inp = HNMonitorInput(mode="unknown")
        with pytest.raises(ValueError, match="mode"):
            run(inp)

    def test_comments_requires_story_id(self):
        inp = HNMonitorInput(mode="comments")
        with pytest.raises(ValueError, match="story_id"):
            run(inp)

    def test_search_requires_query(self):
        inp = HNMonitorInput(mode="search")
        with pytest.raises(ValueError, match="query"):
            run(inp)

    def test_returns_hn_monitor_output(self):
        inp = HNMonitorInput(mode="front_page")
        out = run(inp)
        assert isinstance(out, HNMonitorOutput)

    def test_max_items_bounds(self):
        inp = HNMonitorInput(mode="front_page", max_items=200)
        out = run(inp)
        assert isinstance(out, HNMonitorOutput)


class TestSerialization:
    def test_to_dict(self):
        obj = HNMonitorOutput(mode="front_page", items=[])
        d = to_dict(obj)
        assert d["mode"] == "front_page"

    def test_from_dict(self):
        d = {"mode": "search", "items": []}
        obj = from_dict(d)
        assert obj.mode == "search"
