"""Tests for agents.designer.history_cache — History cache (C-050-1)."""
from __future__ import annotations

import time
import pytest

from agents.designer.history_cache import CacheEntry, HistoryCache


class TestCacheEntry:
    def test_defaults(self):
        e = CacheEntry(key="k", value="v")
        assert e.hit_count == 0
        assert e.metadata == {}


class TestHistoryCache:
    def test_constructor_rejects_zero_size(self):
        with pytest.raises(ValueError):
            HistoryCache(max_size=0)

    def test_basic_set_get(self):
        c = HistoryCache()
        c.set("k1", "v1")
        assert c.get("k1") == "v1"

    def test_miss_returns_none(self):
        c = HistoryCache()
        assert c.get("nonexistent") is None

    def test_update_existing(self):
        c = HistoryCache()
        c.set("k", "v1")
        c.set("k", "v2")
        assert c.get("k") == "v2"
        assert c.keys() == ["k"]

    def test_metadata_passed_through(self):
        c = HistoryCache()
        c.set("k", "v", metadata={"tag": "test"})
        entry = c.get_entry("k")
        assert entry.metadata["tag"] == "test"

    def test_lru_eviction(self):
        c = HistoryCache(max_size=3)
        c.set("k1", "v1")
        c.set("k2", "v2")
        c.set("k3", "v3")
        c.set("k4", "v4")  # 应淘汰 k1
        assert c.get("k1") is None
        assert c.get("k4") == "v4"
        stats = c.get_stats()
        assert stats["evictions"] == 1

    def test_lru_reorders_on_access(self):
        c = HistoryCache(max_size=3)
        c.set("k1", "v1")
        c.set("k2", "v2")
        c.set("k3", "v3")
        # 访问 k1 → 移到末尾
        c.get("k1")
        c.set("k4", "v4")  # 应淘汰 k2
        assert c.get("k1") == "v1"
        assert c.get("k2") is None
        assert c.get("k4") == "v4"

    def test_ttl_expiration(self):
        c = HistoryCache(ttl_seconds=0.05)
        c.set("k", "v")
        assert c.get("k") == "v"
        time.sleep(0.06)
        assert c.get("k") is None

    def test_hit_count_increments(self):
        c = HistoryCache()
        c.set("k", "v")
        c.get("k")
        c.get("k")
        c.get("k")
        entry = c.get_entry("k")
        assert entry.hit_count == 3

    def test_get_or_set_calls_factory_on_miss(self):
        c = HistoryCache()
        calls = {"n": 0}

        def factory():
            calls["n"] += 1
            return "computed"

        v1 = c.get_or_set("k", factory)
        v2 = c.get_or_set("k", factory)
        assert v1 == "computed"
        assert v2 == "computed"
        # factory 只调一次
        assert calls["n"] == 1

    def test_delete(self):
        c = HistoryCache()
        c.set("k", "v")
        assert c.delete("k") is True
        assert c.delete("k") is False
        assert c.get("k") is None

    def test_clear(self):
        c = HistoryCache()
        c.set("k1", "v1")
        c.set("k2", "v2")
        c.clear()
        assert c.keys() == []
        assert c.get_stats()["hits"] == 0

    def test_stats(self):
        c = HistoryCache()
        c.set("k", "v")
        c.get("k")  # hit
        c.get("nonexistent")  # miss
        stats = c.get_stats()
        assert stats["hits"] == 1
        assert stats["misses"] == 1
        assert stats["hit_rate"] == 0.5
        assert stats["size"] == 1
        assert stats["max_size"] == 100  # default

    def test_make_key_is_deterministic(self):
        k1 = HistoryCache.make_key("prompt", top_k=5)
        k2 = HistoryCache.make_key("prompt", top_k=5)
        assert k1 == k2

    def test_make_key_differs_with_kwargs(self):
        k1 = HistoryCache.make_key("prompt", top_k=5)
        k2 = HistoryCache.make_key("prompt", top_k=10)
        assert k1 != k2

    def test_to_dict_for_entry(self):
        e = CacheEntry(key="k", value="v")
        d = e.to_dict()
        assert d["key"] == "k"
        assert d["value"] == "v"


class TestIntegrationSmoke:
    def test_llm_call_cache_workflow(self):
        """完整流程:LLM 调用结果缓存 + 命中率统计。"""
        c = HistoryCache(max_size=10)

        def fake_llm(prompt):
            return f"answer-{prompt}"

        # 第一次:计算
        k = HistoryCache.make_key("什么是 RAG?")
        v1 = c.get_or_set(k, lambda: fake_llm("什么是 RAG?"))
        # 第二次:命中缓存
        v2 = c.get_or_set(k, lambda: fake_llm("什么是 RAG?"))
        assert v1 == v2 == "answer-什么是 RAG?"

        stats = c.get_stats()
        assert stats["hits"] == 1
        assert stats["misses"] == 1
        assert stats["hit_rate"] == 0.5