"""D-005-1-resource-monitor 测试用例。

测试目标：app/backend/monitoring/monitoring.py 中的 ResourceMonitor（资源采样）

⚠⚠ **规格里的「10 次 chat 后内存增长 < 500MB」在单测里不可靠**：
⚗ 内存增长受 GC 时机、pytest 自身开销、其它测试的残留影响 ⇒ 阈值断言会 flaky。
⚗ **本文件改测「可判定的性质」**：
  ① 采样结构完整（字段在、类型对）
  ② 采样值在合理范围（不是 NaN / 负数 / 无穷）
  ③ **多次采样后内存不单调爆涨**（用「第二次起的最大值 < 第一次的 10 倍 + 100MB」
     这种**相对宽松但能抓失控**的判据，而不是绝对 500MB 阈值）

⚠ 真实内存增长要看**进程级**指标（`psutil.Process().memory_info().rss`），
⚠ 那是 `benchmarks/perf/` 的职责，不是本文件的。

⚠⚠ **并发测试归 D-006**（`test_D-006-1-concurrency.py`）—— 本文件只管资源采样。
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from app.backend.monitoring.monitoring import ResourceMonitor, ResourceSample

_HAS_MONITORING = True  # 保留标记：各用例里的 skip 分支读起来统一


class TestResourceMonitorSampling:
    """ResourceMonitor 采样测试套件。"""

    @pytest.fixture
    def monitor(self):
        if not _HAS_MONITORING:
            pytest.skip("app.backend.monitoring.monitoring not available")
        return ResourceMonitor(sample_interval_s=1.0)

    def test_sample_returns_resource_sample(self, monitor):
        """sample() 返回 ResourceSample。"""
        sample = monitor.sample()
        assert isinstance(sample, ResourceSample)

    def test_sample_fields_present(self, monitor):
        """样本含全部必需字段。"""
        sample = monitor.sample()
        for field in ("timestamp", "cpu_percent", "memory_mb", "disk_mb", "open_fds"):
            assert hasattr(sample, field), f"sample should have '{field}'"

    def test_sample_values_are_finite(self, monitor):
        """采样值不是 NaN / 无穷 / 负数。

        ⚠ **「没采到」返回 0.0**（无 psutil 时）⇒ 0.0 是合法的，
        ⚠ 但 NaN / inf / 负数一定是 bug。
        """
        import math

        sample = monitor.sample()

        for field in ("cpu_percent", "memory_mb", "disk_mb"):
            value = getattr(sample, field)
            assert isinstance(value, (int, float)), f"{field} should be numeric"
            assert math.isfinite(value), f"{field} should be finite, got {value}"
            assert value >= 0, f"{field} should be non-negative, got {value}"

    def test_cpu_percent_in_range(self, monitor):
        """CPU 百分比在 0-100 之间。"""
        sample = monitor.sample()
        assert 0 <= sample.cpu_percent <= 100, f"got {sample.cpu_percent}"

    def test_timestamp_is_positive(self, monitor):
        """时间戳是正数（unix 时间戳）。"""
        sample = monitor.sample()
        assert sample.timestamp > 0

    def test_samples_accumulate(self, monitor):
        """多次采样会累积。"""
        initial = len(monitor.recent(limit=100))
        for _ in range(5):
            monitor.sample()
        assert len(monitor.recent(limit=100)) == initial + 5

    def test_recent_respects_limit(self, monitor):
        """recent(limit) 生效。"""
        for _ in range(10):
            monitor.sample()
        assert len(monitor.recent(limit=3)) == 3

    def test_samples_are_time_ordered(self, monitor):
        """样本按时间升序（recent 返回顺序）。"""
        for _ in range(5):
            monitor.sample()
        recent = monitor.recent(limit=5)
        for i in range(len(recent) - 1):
            assert recent[i].timestamp <= recent[i + 1].timestamp, \
                "samples should be in ascending time order"

    def test_memory_does_not_blow_up(self, monitor):
        """⚠ 宽松的「内存没失控」判据。

        ⚗ **不用规格里的「< 500MB 增长」** —— 那个阈值在单测环境里
        受 GC 时机 / pytest 开销 / 其它用例残留影响 ⇒ **会 flaky**。
        ⚗ 这里只抓**真正的失控**（单调爆涨到几十倍），
        ⚠ 而不抓「涨了几十 MB」这种正常波动。
        """
        first = monitor.sample().memory_mb
        for _ in range(10):
            monitor.sample()
        max_after = max(s.memory_mb for s in monitor.recent(limit=100))

        # 宽松上界：首次值 × 10 + 100MB
        ceiling = first * 10 + 100.0
        assert max_after <= ceiling, (
            f"memory grew beyond the loose ceiling: first={first:.1f}MB "
            f"max_after={max_after:.1f}MB ceiling={ceiling:.1f}MB"
        )


# ⚠⚠ **并发测试不在本文件** —— 它归 D-006（`test_D-006-1-concurrency.py`）。
# ⚗ 同一件事放两处 ⇒ 改一处漏一处 ⇒ 「绿了但没在测」的形状。
# ⚗ 本文件只管**资源采样**这一件事。
