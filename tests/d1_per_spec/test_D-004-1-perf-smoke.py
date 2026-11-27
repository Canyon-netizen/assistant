"""D-004-1-perf-smoke 测试用例。

测试目标：生产热路径的响应时间（性能冒烟）
- app/backend/monitor.py 的 Monitor：记录请求 / 取统计 / 导出日志
- app/backend/monitoring/monitoring.py 的 ResourceMonitor：资源采样

⚠⚠ **不测「LLM 回答要快」**（规格模板里的 `Agent.chat()` 耗时应 <10s）：
本仓 LLM 走本地 ollama，**冷启动可能几十秒、且本机不一定装着** ⇒
那样的断言要么 flaky、要么因缺后端而恒 skip ⇒ **没有判别力**。
⚗ 这里测的是**我们自己写的热路径**（每个 HTTP 请求都会走），
它们才是「慢了会拖累整体响应」的那部分。

⚠ **阈值取「相对宽松的上界」而非实测值**：
CI 机器可能比本机慢 ⇒ 卡太紧会变成 flaky。
⚗ 判别力来自「**逻辑错误会让耗时爆炸一个量级**」，
不是来自「比最优值慢 10% 就红」。
"""
from __future__ import annotations

import time

import pytest


class TestMonitorHotPathLatency:
    """Monitor 热路径的延迟上界。"""

    @pytest.fixture
    def monitor(self):
        from app.backend.monitor import Monitor
        m = Monitor()
        m.counters["requests_total"] = 0
        m.counters["requests_error"] = 0
        m.requests.clear()
        m.errors.clear()
        return m

    def test_record_request_is_fast(self, monitor):
        """单次记录请求 < 50ms（正常是微秒级）。"""
        t0 = time.perf_counter()
        monitor.record_request("GET", "/api/chat", 200, 12.0)
        elapsed = time.perf_counter() - t0

        assert elapsed < 0.05, f"record_request took {elapsed:.4f}s"

    def test_request_stats_is_fast(self, monitor):
        """取统计 < 50ms。"""
        for i in range(100):
            monitor.record_request("GET", f"/api/p{i}", 200, 10.0)

        t0 = time.perf_counter()
        stats = monitor.request_stats()
        elapsed = time.perf_counter() - t0

        assert elapsed < 0.05, f"request_stats took {elapsed:.4f}s"
        assert stats["total"] == 100

    def test_export_logs_text_scales_sublinearly(self, monitor):
        """导出 500 条日志 < 2s（比单条上界更能抓「O(n²) 那种爆炸」）。"""
        for i in range(500):
            monitor.log("INFO", f"message {i}")

        t0 = time.perf_counter()
        out = monitor.export_logs_text()
        elapsed = time.perf_counter() - t0

        assert elapsed < 2.0, f"export_logs_text(500) took {elapsed:.4f}s"
        assert "message 499" in out

    def test_health_is_fast(self, monitor):
        """health() < 1s（它做磁盘探测，不能太慢）。"""
        t0 = time.perf_counter()
        monitor.health()
        elapsed = time.perf_counter() - t0

        assert elapsed < 1.0, f"health() took {elapsed:.4f}s"

    def test_overview_is_fast(self, monitor):
        """overview() < 1s（面板每次刷新都打它）。"""
        t0 = time.perf_counter()
        monitor.overview()
        elapsed = time.perf_counter() - t0

        assert elapsed < 1.0, f"overview() took {elapsed:.4f}s"


class TestResourceMonitorLatency:
    """ResourceMonitor 采样的延迟（无 psutil 时是 4 次 except 兜底，更快）。"""

    def test_sample_is_fast(self):
        """一次采样 < 200ms（有 psutil 时要读进程内存，macOS 上约 ms 级）。"""
        from app.backend.monitoring.monitoring import ResourceMonitor

        mon = ResourceMonitor(sample_interval_s=1.0)

        t0 = time.perf_counter()
        mon.sample()
        elapsed = time.perf_counter() - t0

        assert elapsed < 0.2, f"sample() took {elapsed:.4f}s"

    def test_repeated_sampling_stays_fast(self):
        """连采 20 次总耗时 < 3s（抓「每次都重建资源扫描」那种退化）。"""
        from app.backend.monitoring.monitoring import ResourceMonitor

        mon = ResourceMonitor(sample_interval_s=1.0)

        t0 = time.perf_counter()
        for _ in range(20):
            mon.sample()
        elapsed = time.perf_counter() - t0

        assert elapsed < 3.0, f"20 samples took {elapsed:.4f}s"
