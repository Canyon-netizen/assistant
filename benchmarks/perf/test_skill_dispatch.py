"""性能基准测试：Skill Router Dispatch

测试内容：
- 1000 次 dispatch 应 < 100ms
- 10000 次 dispatch 应 < 1s
- 并发 100 个 dispatch 不卡死
- 内存占用 < 50MB

Usage:
    pytest benchmarks/perf/test_skill_dispatch.py --bench -v
"""
from __future__ import annotations

import gc
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict

import pytest

# 确保可以导入项目模块
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from skills.router_registry import SkillRouterRegistry


def create_mock_skill(name: str):
    """创建一个 mock skill 函数。"""
    def mock_skill(**kwargs) -> Dict[str, Any]:
        return {"skill": name, "input": kwargs}
    return mock_skill


class MockRouter:
    """Mock Router 用于注册 skill。"""
    def __init__(self, registry: SkillRouterRegistry):
        self.reg = registry

    def register(self, name: str, run_fn, metadata: Dict[str, Any] = None):
        self.reg.register(name, run_fn, metadata)


@pytest.fixture
def router():
    """创建测试用 router。"""
    reg = SkillRouterRegistry()
    # 注册 20 个 mock skills
    for i in range(20):
        name = f"mock_skill_{i}"
        reg.register(name, create_mock_skill(name), {"category": "test"})
    return reg


class TestSkillDispatchPerf:
    """Skill dispatch 性能测试。"""

    def test_dispatch_1000_times(self, router):
        """测试 1000 次 dispatch < 100ms。"""
        gc.collect()
        start = time.perf_counter()

        for _ in range(1000):
            result = router.dispatch("mock_skill_0", {"test": "data"})

        elapsed = (time.perf_counter() - start) * 1000  # ms
        print(f"\n[1000 dispatch] elapsed: {elapsed:.2f}ms")

        assert elapsed < 100, f"1000 dispatch 耗时 {elapsed:.2f}ms，超过 100ms 限制"
        assert "result" in result

    def test_dispatch_10000_times(self, router):
        """测试 10000 次 dispatch < 1s。"""
        gc.collect()
        start = time.perf_counter()

        for _ in range(10000):
            result = router.dispatch("mock_skill_0", {"test": "data"})

        elapsed = time.perf_counter() - start  # 秒
        print(f"\n[10000 dispatch] elapsed: {elapsed:.2f}s")

        assert elapsed < 1.0, f"10000 dispatch 耗时 {elapsed:.2f}s，超过 1s 限制"
        assert "result" in result

    def test_concurrent_100_dispatch(self, router):
        """测试并发 100 个 dispatch 不卡死。"""
        gc.collect()
        start = time.perf_counter()

        def dispatch_task():
            return router.dispatch("mock_skill_5", {"concurrent": True})

        with ThreadPoolExecutor(max_workers=100) as executor:
            futures = [executor.submit(dispatch_task) for _ in range(100)]
            results = [f.result() for f in as_completed(futures)]

        elapsed = time.perf_counter() - start  # 秒
        print(f"\n[100 concurrent dispatch] elapsed: {elapsed:.2f}s, results: {len(results)}")

        assert elapsed < 5.0, f"并发 100 dispatch 耗时 {elapsed:.2f}s，超过 5s 限制"
        assert len(results) == 100
        assert all("result" in r for r in results)

    def test_memory_usage(self, router):
        """测试内存占用 < 50MB。"""
        import tracemalloc
        gc.collect()
        tracemalloc.start()

        # 执行 10000 次 dispatch
        for _ in range(10000):
            router.dispatch("mock_skill_0", {"test": "data"})

        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        peak_mb = peak / 1024 / 1024
        print(f"\n[memory] peak: {peak_mb:.2f}MB")

        assert peak_mb < 50, f"内存占用 {peak_mb:.2f}MB，超过 50MB 限制"
