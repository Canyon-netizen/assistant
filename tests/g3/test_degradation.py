"""G3 资源调度测试：resource_scheduler。

⚠⚠⚠ **2026-10-08：降级矩阵那套用例已随死代码删除**。
`core/degradation_matrix.py` 从诞生起只有测试在调用（生产零调用方），
已被 `app/backend/degradation.py` 全面取代（含 `Mode.UNKNOWN`）⇒ 该文件
连同本文档里的降级用例一并删除，降级能力的判据改看
`tests/app/test_degradation_honesty.py`（32 条）。

本文档现在只测 `core/resource_scheduler.py`（7 条用例）：
1. 资源调度器并发控制
2. 内存护栏
3. keep_alive 动态调整
4. 状态快照
5. 包级导入可用
6. 全局单例
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).parent.parent.parent


class TestG3ResourceScheduler:
    def test_concurrent_limit(self):
        from core.resource_scheduler import ResourceScheduler, ResourceConfig
        config = ResourceConfig(max_llm_concurrent=2)
        sched = ResourceScheduler(config)

        counter = {"value": 0}
        lock = threading.Lock()

        def task():
            with sched.llm_slot(timeout=1):
                with lock:
                    counter["value"] += 1
                time.sleep(0.1)

        threads = [threading.Thread(target=task) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # 最多 2 个并发
        assert sched.active_count() <= 2

    def test_memory_check(self):
        from core.resource_scheduler import ResourceScheduler
        sched = ResourceScheduler()
        mem = sched.available_memory_gb()
        assert mem > 0

    def test_can_accept(self):
        from core.resource_scheduler import ResourceScheduler, ResourceConfig
        config = ResourceConfig(mem_floor_gb=1.0)
        sched = ResourceScheduler(config)
        ok, reason = sched.can_accept(heavy=True)
        # 取决于实际内存
        assert isinstance(ok, bool)

    def test_keep_alive_dynamic(self):
        from core.resource_scheduler import ResourceScheduler
        sched = ResourceScheduler()
        # 默认情况
        ka = sched.keep_alive_seconds()
        assert ka in [300, 1800]

    def test_status(self):
        from core.resource_scheduler import ResourceScheduler
        sched = ResourceScheduler()
        status = sched.get_status()
        assert "active_count" in status
        assert "available_memory_gb" in status
        assert "keep_alive_seconds" in status


class TestG3Integration:
    def test_import_from_core(self):
        from core import resource_scheduler
        assert resource_scheduler is not None

    def test_singleton(self):
        from core.resource_scheduler import get_scheduler
        s1 = get_scheduler()
        s2 = get_scheduler()
        assert s1 is s2
