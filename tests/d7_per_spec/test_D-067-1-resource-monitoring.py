"""D-067-1-resource-monitoring 测试用例。

测试目标：app/backend/monitoring/monitoring.py 中的 ResourceMonitor
采样 CPU/内存/磁盘等资源使用情况。

⚠⚠ **两条路径要分开测，而它们的「没数据」长得一模一样**：

| 路径 | 条件 | 采到的值 |
|------|------|---------|
| psutil 路径 | 装了 psutil | 真实值 |
| **降级路径** | 没装 psutil | **全部 0**（`except Exception: return 0.0`） |

⚠ **降级路径的 0.0 是「没采到」，不是「真的是 0」**——
而 `ResourceMonitor` 的 docstring 写的是「缺失时**回退到 /proc**」，
⚗ **实现里没有 /proc 回退**（4 个方法全是 `except: return 0.0`）。
⇒ 本文件把这一点**钉成判据**，让 docstring 的不实描述被看见。

依赖：psutil（可选）。**装与不装都要能跑**——
不装时测降级路径，装了时测真实路径。
"""
from __future__ import annotations

import pytest


# psutil 可能未安装，提供条件标记
try:
    import psutil
    _HAS_PSUTIL = True
except ImportError:
    _HAS_PSUTIL = False


class TestResourceMonitorWithPsutil:
    """ResourceMonitor（psutil 已安装）测试套件。"""

    @pytest.fixture
    def monitor(self):
        from app.backend.monitoring.monitoring import ResourceMonitor
        return ResourceMonitor(sample_interval_s=1.0)

    @pytest.mark.skipif(not _HAS_PSUTIL, reason="psutil not installed")
    def test_resource_monitor_returns_memory_usage(self, monitor):
        """验证返回内存使用情况。"""
        sample = monitor.sample()

        # 验证返回类型
        assert hasattr(sample, "memory_mb"), "Sample should have memory_mb attribute"
        assert isinstance(sample.memory_mb, (int, float)), "memory_mb should be numeric"

        # 验证内存值合理（大于 0）
        assert sample.memory_mb > 0, f"Memory usage should be positive, got {sample.memory_mb} MB"

        # 验证 sample 包含所有必要字段
        assert hasattr(sample, "timestamp"), "Sample should have timestamp"
        assert hasattr(sample, "cpu_percent"), "Sample should have cpu_percent"
        assert hasattr(sample, "disk_mb"), "Sample should have disk_mb"
        assert hasattr(sample, "open_fds"), "Sample should have open_fds"

    @pytest.mark.skipif(not _HAS_PSUTIL, reason="psutil not installed")
    def test_resource_monitor_returns_cpu_percent(self, monitor):
        """验证返回 CPU 使用率。"""
        sample = monitor.sample()

        # 验证返回类型
        assert hasattr(sample, "cpu_percent"), "Sample should have cpu_percent attribute"
        assert isinstance(sample.cpu_percent, (int, float)), "cpu_percent should be numeric"

        # CPU 使用率应该在 0-100 之间
        assert 0 <= sample.cpu_percent <= 100, f"CPU percent should be 0-100, got {sample.cpu_percent}"

    @pytest.mark.skipif(not _HAS_PSUTIL, reason="psutil not installed")
    def test_resource_monitor_thread_safe(self, monitor):
        """验证多线程并发采样不会导致异常。"""
        import threading
        import time

        errors = []
        samples = []

        def sample_worker():
            try:
                for _ in range(10):
                    s = monitor.sample()
                    samples.append(s)
                    time.sleep(0.01)
            except Exception as e:
                errors.append(str(e))

        # 启动多个线程同时采样
        threads = []
        for _ in range(3):
            t = threading.Thread(target=sample_worker)
            threads.append(t)
            t.start()

        for t in threads:
            t.join()

        # 验证没有错误发生
        assert len(errors) == 0, f"Thread sampling should not cause errors: {errors}"

        # 验证收集到了样本
        assert len(samples) > 0, "Should collect samples from multiple threads"

    @pytest.mark.skipif(not _HAS_PSUTIL, reason="psutil not installed")
    def test_recent_samples_stored(self, monitor):
        """验证 recent 方法返回最近的样本。

        ⚠⚠ 2026-10-23 更正：原来这里断言的是**降序**
        （`recent[i].timestamp >= recent[i+1].timestamp`）⇒ ⇒ **恒红**。
        ⚖ 而 `tests/d1_per_spec/test_D-005-1-resource-monitor.py`
        的 `test_samples_are_time_ordered` 断言的是**升序**
        ⇒ ⇒ **两条判据互相打脸** ⇒ ⇒ 不可能同时绿
        ⇒ ⇒ 这不是「哪条对」的问题，是**口径没定**。

        ⚖ **按哪条定**：D-005 ① **更早**（D-005 vs D-067）·
           ② **明写**「样本按时间升序（**recent 返回顺序**）」（它把顺序当成
           `recent` 的契约来讲，不是顺口一提）· ③ **产品实现就是升序**
           （`self._samples[-limit:]`）⇒ ⇒ **以 D-005 为准**。
        ⇒ ⇒ 现在这里也钉升序，并把**契约写进产品**（`recent()` 的 docstring）
        ⇒ ⇒ 下一个读代码的人不必再猜。
        """
        # 多次采样
        for _ in range(5):
            monitor.sample()

        recent = monitor.recent(limit=3)

        # 验证返回数量正确
        assert len(recent) <= 3, "recent() should respect limit"

        # 验证样本按时间升序（最新的在后）—— 与 D-005 的契约一致
        if len(recent) >= 2:
            for i in range(len(recent) - 1):
                assert recent[i].timestamp <= recent[i + 1].timestamp, \
                    "Samples should be in ascending time order"

    @pytest.mark.skipif(not _HAS_PSUTIL, reason="psutil not installed")
    def test_sample_contains_disk_info(self, monitor):
        """验证样本包含磁盘信息。"""
        sample = monitor.sample()

        assert hasattr(sample, "disk_mb"), "Sample should have disk_mb attribute"
        assert isinstance(sample.disk_mb, (int, float)), "disk_mb should be numeric"
        assert sample.disk_mb > 0, f"Disk space should be positive, got {sample.disk_mb} MB"

    @pytest.mark.skipif(not _HAS_PSUTIL, reason="psutil not installed")
    def test_sample_contains_open_fds(self, monitor):
        """验证样本包含文件描述符信息。"""
        sample = monitor.sample()

        assert hasattr(sample, "open_fds"), "Sample should have open_fds attribute"
        assert isinstance(sample.open_fds, int), "open_fds should be integer"
        # 当前进程应该至少有一些打开的文件
        assert sample.open_fds >= 0, "Open FDs should be non-negative"

    @pytest.mark.skipif(not _HAS_PSUTIL, reason="psutil not installed")
    def test_sample_timestamp_is_valid(self, monitor):
        """验证样本时间戳有效。"""
        import time

        before = time.time()
        sample = monitor.sample()
        after = time.time()

        # 时间戳应该在采样前后之间
        assert before <= sample.timestamp <= after, \
            f"Timestamp {sample.timestamp} should be between {before} and {after}"

    @pytest.mark.skipif(not _HAS_PSUTIL, reason="psutil not installed")
    def test_samples_accumulated(self, monitor):
        """验证样本被累积存储。"""
        initial_count = len(monitor.recent(limit=100))

        # 采样多次
        for _ in range(5):
            monitor.sample()

        final_count = len(monitor.recent(limit=100))

        # 验证样本数量增加
        assert final_count > initial_count, \
            f"Samples should accumulate: initial={initial_count}, final={final_count}"


class TestResourceMonitorDegradation:
    """无 psutil 时的**降级路径**测试。

    ⚠ 这一组**不因缺 psutil 而跳过**——降级路径恰恰是最需要被测的那条。
    ⚠ 断言的是**当前实现的行为**（全部返回 0），不是它「应该」的行为。
    ⇒ 若将来真加了 /proc 回退，本组会红 ⇒ 那正是「该更新判据」的信号。
    """

    @pytest.fixture
    def monitor(self):
        from app.backend.monitoring.monitoring import ResourceMonitor
        return ResourceMonitor(sample_interval_s=1.0)

    def test_degraded_sample_has_all_fields(self, monitor):
        """⚠ 降级时**结构仍然完整**（字段不缺），只是值全是 0。

        ⇒ 这一条是「假绿灯」的防线：结构完整 ⇒ 界面不会崩；
        但**值全是 0** ⇒ 界面会把「没采到」显示成「真的是 0」。
        """
        sample = monitor.sample()

        for field in ("timestamp", "cpu_percent", "memory_mb", "disk_mb", "open_fds"):
            assert hasattr(sample, field), f"degraded sample should still have '{field}'"

        # timestamp 是真的（不依赖 psutil）
        assert sample.timestamp > 0, "timestamp should be real even when degraded"

    def test_degraded_values_are_zero(self, monitor):
        """⚠ 降级时四个采集值全是 0 —— 「没采到」与「真的是 0」**无法区分**。

        ⚗ 这是**已知缺陷**，不是期望行为：
        `ResourceMonitor` 的 docstring 写「缺失时回退到 /proc」，
        但实现里**没有 /proc 回退**（4 个方法全是 `except: return 0.0`）。

        ⇒ 本条判据钉的是**现状**（全 0），
        ⚠ 若将来真实现了 /proc 回退（Linux）或别的采集源，
        ⚠ **本条会红** ⇒ 那是「该更新判据 + 该修 docstring」的信号，
        ⚗ 而**不是**「实现坏了」。
        """
        if _HAS_PSUTIL:
            pytest.skip("psutil installed — degradation path not exercised")

        sample = monitor.sample()

        assert sample.cpu_percent == 0.0, f"expected 0.0 without psutil, got {sample.cpu_percent}"
        assert sample.memory_mb == 0.0, f"expected 0.0 without psutil, got {sample.memory_mb}"
        assert sample.disk_mb == 0.0, f"expected 0.0 without psutil, got {sample.disk_mb}"
        assert sample.open_fds == 0, f"expected 0 without psutil, got {sample.open_fds}"

    def test_degraded_still_accumulates(self, monitor):
        """降级时样本**照样累积**（结构没坏）。"""
        initial = len(monitor.recent(limit=100))
        for _ in range(3):
            monitor.sample()
        assert len(monitor.recent(limit=100)) > initial

    def test_recent_respects_limit(self, monitor):
        """recent() 的 limit 在降级路径同样生效。"""
        for _ in range(5):
            monitor.sample()
        assert len(monitor.recent(limit=2)) <= 2

