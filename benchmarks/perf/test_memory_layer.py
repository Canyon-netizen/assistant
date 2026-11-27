"""性能基准测试：Memory 三层性能

测试内容：
- short_term put+get 1000 次
- mid_term put+get 1000 次
- long_term put+get 1000 次
- cross-layer search 100 次

Usage:
    pytest benchmarks/perf/test_memory_layer.py --bench -v
"""
from __future__ import annotations

import gc
import sys
import tempfile
import time
from pathlib import Path

import pytest

# 确保可以导入项目模块
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from memory.short_term import ShortTermMemory
from memory.mid_term import MidTermMemory
from memory.long_term import LongTermMemory


@pytest.fixture
def temp_root():
    """创建临时目录作为 memory root。"""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


class TestMemoryLayerPerf:
    """Memory 三层性能测试。"""

    def test_short_term_put_get_1000(self, temp_root):
        """测试 short_term put+get 1000 次。"""
        mem = ShortTermMemory(temp_root, session_id="bench", max_size=1000, persist=False)

        gc.collect()
        start = time.perf_counter()

        for i in range(1000):
            mem.set(f"key_{i}", f"value_{i}")

        for i in range(1000):
            val = mem.get(f"key_{i}")

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[short_term 1000 put+get] elapsed: {elapsed:.2f}ms")

        assert elapsed < 50, f"short_term 1000 put+get 耗时 {elapsed:.2f}ms，超过 50ms 限制"
        assert mem.get("key_999") == "value_999"

    def test_mid_term_put_get_1000(self, temp_root):
        """测试 mid_term put+get 1000 次。"""
        mem = MidTermMemory(temp_root)

        gc.collect()
        start = time.perf_counter()

        # add_note 是 append-only，每次添加一条 note
        for i in range(1000):
            mem.add_note("bench_project", f"test note {i}", tags=["bench"])

        # 读取
        notes = mem.notes("bench_project", limit=1000)

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[mid_term 1000 put+get] elapsed: {elapsed:.2f}ms")

        assert elapsed < 500, f"mid_term 1000 put+get 耗时 {elapsed:.2f}ms，超过 500ms 限制"
        assert len(notes) == 1000

    def test_long_term_put_get_1000(self, temp_root):
        """测试 long_term put+get 1000 次。"""
        mem = LongTermMemory(temp_root, user_id="bench_user")

        gc.collect()
        start = time.perf_counter()

        for i in range(1000):
            mem.remember(f"key_{i}", f"value_{i}")

        for i in range(1000):
            val = mem.recall(f"key_{i}")

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[long_term 1000 put+get] elapsed: {elapsed:.2f}ms")

        assert elapsed < 2000, f"long_term 1000 put+get 耗时 {elapsed:.2f}ms，超过 2000ms 限制"
        assert mem.recall("key_999") == "value_999"

    def test_cross_layer_search_100(self, temp_root):
        """测试跨层搜索 100 次。"""
        # 初始化三层数据
        stm = ShortTermMemory(temp_root, session_id="bench", max_size=1000, persist=False)
        mtm = MidTermMemory(temp_root)
        ltm = LongTermMemory(temp_root, user_id="bench_user")

        # 添加测试数据
        for i in range(50):
            stm.set(f"search_key_{i}", f"search_value_{i}")
            mtm.add_note("bench_project", f"search note {i}", tags=["search"])
            ltm.remember(f"search_fact_{i}", f"search_value_{i}")

        gc.collect()
        start = time.perf_counter()

        # 跨层搜索 100 次
        for _ in range(100):
            stm.search("search")
            mtm.search("search")
            ltm.search("search")

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[cross_layer search 100] elapsed: {elapsed:.2f}ms")

        assert elapsed < 200, f"跨层搜索 100 次耗时 {elapsed:.2f}ms，超过 200ms 限制"
