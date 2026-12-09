"""Tests for rss_monitor skill."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

from skills.network.rss_monitor import (
    _entry_id, _to_iso, _load_state, _save_state, filter_new,
    run, to_dict, from_dict,
)


RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>Test Feed</title>
  <link>https://example.com</link>
  <item>
    <title>Test Post</title>
    <link>https://example.com/post1</link>
    <guid>post-001</guid>
    <pubDate>Wed, 01 Jan 2025 12:00:00 GMT</pubDate>
    <description>Test summary</description>
  </item>
  <item>
    <title>Another Post</title>
    <link>https://example.com/post2</link>
    <guid>post-002</guid>
    <pubDate>Tue, 31 Dec 2024 12:00:00 GMT</pubDate>
    <description>Another summary</description>
  </item>
</channel>
</rss>
"""


class TestToIso:
    def test_none(self):
        assert _to_iso(None) == ""

    def test_struct_time(self):
        import time
        st = time.strptime("2025-01-01 12:00:00", "%Y-%m-%d %H:%M:%S")
        result = _to_iso(st)
        assert "2025-01-01" in result


class TestEntryId:
    def test_prefers_guid(self):
        e = {"guid": "abc", "id": "xyz", "link": "http://x.com"}
        assert _entry_id(e) == "abc"

    def test_falls_back_to_link(self):
        e = {"link": "http://x.com", "title": "t"}
        assert _entry_id(e) == "http://x.com"

    def test_falls_back_to_title_time(self):
        e = {"title": "Hello", "published": "2025-01-01"}
        assert "Hello" in _entry_id(e)


class TestStatePersistence:
    def test_load_state_creates_default(self, tmp_path):
        path = str(tmp_path / "state.json")
        state = _load_state(path)
        assert state == {"version": 1, "feeds": {}}

    def test_load_state_handles_corrupt_json(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("{bad json", encoding="utf-8")
        state = _load_state(str(path))
        assert state == {"version": 1, "feeds": {}}

    def test_save_and_load(self, tmp_path):
        path = str(tmp_path / "state.json")
        state = {"version": 1, "feeds": {"http://x.com": {"seen": ["a", "b"]}}}
        _save_state(path, state)
        loaded = _load_state(path)
        assert loaded["feeds"]["http://x.com"]["seen"] == ["a", "b"]


class TestFilterNew:
    def test_marks_seen_and_returns_new(self, tmp_path):
        path = str(tmp_path / "state.json")
        entries = [
            {"id": "p1", "title": "Post 1"},
            {"id": "p2", "title": "Post 2"},
        ]
        new = filter_new("http://x.com", entries, path, max_seen=10)
        assert len(new) == 2
        state = _load_state(path)
        assert "p1" in state["feeds"]["http://x.com"]["seen"]

    def test_skips_already_seen(self, tmp_path):
        path = str(tmp_path / "state.json")
        # Pre-seed state
        _save_state(path, {"version": 1, "feeds": {"http://x.com": {"seen": ["p1"], "last_check": ""}}})
        entries = [{"id": "p1", "title": "Post 1"}, {"id": "p2", "title": "Post 2"}]
        new = filter_new("http://x.com", entries, path)
        assert len(new) == 1
        assert new[0]["id"] == "p2"

    def test_fifos_at_max_seen(self, tmp_path):
        path = str(tmp_path / "state.json")
        entries = [{"id": f"p{i}", "title": f"Post {i}"} for i in range(10)]
        filter_new("http://x.com", entries, path, max_seen=5)
        state = _load_state(path)
        seen = state["feeds"]["http://x.com"]["seen"]
        assert len(seen) == 5  # Oldest 5 dropped


class TestRun:
    def test_run_returns_dict(self):
        # Without network, just check structure
        result = run("https://example.com/feed.xml", only_new=False)
        assert isinstance(result, dict)
        assert "entries" in result
        assert "feed_title" in result

    def test_to_dict(self):
        result = {"entries": [], "feed_title": "Test"}
        assert to_dict(result) == result

    def test_from_dict(self):
        data = {"entries": [], "feed_title": "Test"}
        assert from_dict(data) == data
