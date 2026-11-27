"""tests/c1/test_lru.py — C-001 LRU 淘汰策略测试。

测试 ShortTermMemory 的 LRU 淘汰功能。
"""
import pytest
import time
import threading
from memory.short_term import ShortTermMemory
from pathlib import Path
import tempfile
import shutil


class TestLRU:
    """LRU 淘汰测试"""

    @pytest.fixture
    def temp_dir(self):
        tmp = tempfile.mkdtemp()
        yield Path(tmp)
        shutil.rmtree(tmp, ignore_errors=True)

    def test_lru_eviction_on_capacity(self, temp_dir):
        """测试超过容量时自动淘汰最旧条目"""
        mem = ShortTermMemory(temp_dir, session_id="test", max_size=3, persist=False)

        mem.set("a", "1")
        mem.set("b", "2")
        mem.set("c", "3")
        # 容量已满
        assert mem.get("a") == "1"
        assert mem.get("b") == "2"
        assert mem.get("c") == "3"

        # 添加第4个，触发淘汰
        mem.set("d", "4")

        # a 应该被淘汰
        assert mem.get("a") is None
        assert mem.get("b") == "2"
        assert mem.get("c") == "3"
        assert mem.get("d") == "4"

    def test_lru_access_order(self, temp_dir):
        """测试访问顺序影响淘汰"""
        mem = ShortTermMemory(temp_dir, session_id="test", max_size=3, persist=False)

        mem.set("a", "1")
        mem.set("b", "2")
        mem.set("c", "3")

        # 访问 a，使其变为最近使用
        mem.get("a")

        # 添加 d，触发淘汰
        mem.set("d", "4")

        # b 应该被淘汰（最久未用）
        assert mem.get("b") is None
        assert mem.get("a") == "1"
        assert mem.get("c") == "3"
        assert mem.get("d") == "4"

    def test_update_existing_key(self, temp_dir):
        """测试更新已有键值"""
        mem = ShortTermMemory(temp_dir, session_id="test", max_size=3, persist=False)

        mem.set("a", "1")
        mem.set("b", "2")
        mem.set("c", "3")

        # 更新 a，不应触发淘汰
        mem.set("a", "updated")

        assert mem.get("a") == "updated"
        assert len(mem.keys()) == 3

    def test_thread_safety(self, temp_dir):
        """测试线程安全"""
        mem = ShortTermMemory(temp_dir, session_id="test", max_size=100, persist=False)
        errors = []

        def worker(n):
            try:
                for i in range(50):
                    mem.set(f"key_{n}_{i}", f"value_{i}")
                    mem.get(f"key_{n}_{i % 10}")
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0

    def test_stats(self, temp_dir):
        """测试统计信息"""
        mem = ShortTermMemory(temp_dir, session_id="test", max_size=3, persist=False)

        mem.set("a", "1")
        mem.set("b", "2")

        stats = mem.stats()
        assert stats["size"] == 2
        assert stats["capacity"] == 3
        assert stats["evictions"] == 0

        mem.set("c", "3")
        mem.set("d", "4")  # 触发一次淘汰

        stats = mem.stats()
        assert stats["evictions"] == 1
