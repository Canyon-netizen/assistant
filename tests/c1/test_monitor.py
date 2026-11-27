"""tests/c1/test_monitor.py — C-002 容量监控测试。

测试 MemoryMonitor 的容量监控和告警功能。
"""
import pytest
import time
from memory.monitor import MemoryMonitor, AlertLevel, CapacityMetrics


class TestCapacityMonitor:
    """容量监控测试"""

    def test_normal_level(self):
        """测试正常容量级别"""
        monitor = MemoryMonitor(warning_threshold=0.7, critical_threshold=0.9)
        metrics = monitor.check_capacity("short_term", 300, 1000)

        assert metrics.layer == "short_term"
        assert metrics.current_size == 300
        assert metrics.max_size == 1000
        assert metrics.usage_percent == 0.3
        assert metrics.alert_level == AlertLevel.NORMAL

    def test_warning_level(self):
        """测试警告级别"""
        monitor = MemoryMonitor(warning_threshold=0.7, critical_threshold=0.9)
        metrics = monitor.check_capacity("short_term", 750, 1000)

        assert metrics.usage_percent == 0.75
        assert metrics.alert_level == AlertLevel.WARNING

    def test_critical_level(self):
        """测试严重级别"""
        monitor = MemoryMonitor(warning_threshold=0.7, critical_threshold=0.9)
        metrics = monitor.check_capacity("short_term", 950, 1000)

        assert metrics.usage_percent == 0.95
        assert metrics.alert_level == AlertLevel.CRITICAL

    def test_alert_callback(self):
        """测试告警回调"""
        monitor = MemoryMonitor(warning_threshold=0.7, critical_threshold=0.9)
        alerts = []

        def on_alert(m: CapacityMetrics):
            alerts.append(m)

        monitor.register_alert_callback(on_alert)
        monitor.check_capacity("short_term", 750, 1000)

        assert len(alerts) == 1
        assert alerts[0].alert_level == AlertLevel.WARNING

    def test_alert_cooldown(self):
        """测试告警冷却时间"""
        monitor = MemoryMonitor(warning_threshold=0.7, critical_threshold=0.9)
        monitor._alert_cooldown = 1  # 1秒冷却

        alerts = []
        monitor.register_alert_callback(lambda m: alerts.append(m))

        monitor.check_capacity("short_term", 750, 1000)
        monitor.check_capacity("short_term", 800, 1000)

        # 第二次应该在冷却期内，不触发告警
        assert len(alerts) == 1

    def test_get_all_metrics(self):
        """测试获取所有层指标"""
        monitor = MemoryMonitor()
        layers = {
            "short_term": (300, 1000),
            "mid_term": (500, 2000),
            "long_term": (100, 500),
        }

        all_metrics = monitor.check_all(layers)

        assert len(all_metrics) == 3
        assert all_metrics["short_term"].usage_percent == 0.3
        assert all_metrics["mid_term"].usage_percent == 0.25
        assert all_metrics["long_term"].usage_percent == 0.2

    def test_zero_max_size(self):
        """测试零最大值（防止除零错误）"""
        monitor = MemoryMonitor()
        metrics = monitor.check_capacity("short_term", 100, 0)

        assert metrics.usage_percent == 0
        assert metrics.alert_level == AlertLevel.NORMAL
