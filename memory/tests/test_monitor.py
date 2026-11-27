r"""Tests for memory.monitor — C-002 capacity monitoring."""
from __future__ import annotations

import time
from typing import List

import pytest

from memory.monitor import (
    AlertLevel,
    CapacityMetrics,
    MemoryMonitor,
)


# ─── CapacityMetrics ──────────────────────────────────────────────────────────


class TestCapacityMetrics:
    """指标 dataclass + to_dict 序列化。"""

    def test_to_dict_round_trip(self):
        m = CapacityMetrics(layer="short", current_size=700, max_size=1000,
                            usage_percent=0.7, alert_level=AlertLevel.WARNING)
        d = m.to_dict()
        assert d["layer"] == "short"
        assert d["current_size"] == 700
        assert d["usage_percent"] == 0.7
        assert d["alert_level"] == "warning"
        assert "last_updated" in d


# ─── MemoryMonitor: 阈值 ──────────────────────────────────────────────────────


class TestCheckCapacity:
    """check_capacity: usage_percent → AlertLevel 映射。"""

    def test_normal_below_warning(self):
        m = MemoryMonitor()
        out = m.check_capacity("short", 500, 1000)
        assert out.alert_level == AlertLevel.NORMAL

    def test_warning_at_threshold(self):
        m = MemoryMonitor(warning_threshold=0.7)
        out = m.check_capacity("short", 700, 1000)
        assert out.alert_level == AlertLevel.WARNING

    def test_warning_above_threshold(self):
        m = MemoryMonitor(warning_threshold=0.7)
        out = m.check_capacity("short", 850, 1000)
        assert out.alert_level == AlertLevel.WARNING

    def test_critical_at_threshold(self):
        m = MemoryMonitor(critical_threshold=0.9)
        out = m.check_capacity("short", 900, 1000)
        assert out.alert_level == AlertLevel.CRITICAL

    def test_critical_above(self):
        out = MemoryMonitor(critical_threshold=0.9).check_capacity("x", 999, 1000)
        assert out.alert_level == AlertLevel.CRITICAL

    def test_zero_max_size_treated_as_unlimited(self):
        """max_size=0 → usage=0，永不告警（哨兵值）。"""
        m = MemoryMonitor()
        out = m.check_capacity("x", 9999, 0)
        assert out.usage_percent == 0.0
        assert out.alert_level == AlertLevel.NORMAL


# ─── MemoryMonitor: 构造校验 ──────────────────────────────────────────────────


class TestInitValidation:
    def test_invalid_warning_threshold(self):
        with pytest.raises(ValueError):
            MemoryMonitor(warning_threshold=0)
        with pytest.raises(ValueError):
            MemoryMonitor(warning_threshold=1.0)

    def test_critical_must_exceed_warning(self):
        with pytest.raises(ValueError):
            MemoryMonitor(warning_threshold=0.7, critical_threshold=0.5)
        with pytest.raises(ValueError):
            MemoryMonitor(warning_threshold=0.7, critical_threshold=1.5)

    def test_negative_cooldown_rejected(self):
        with pytest.raises(ValueError):
            MemoryMonitor(alert_cooldown=-1)


# ─── 告警回调 + 冷却 ──────────────────────────────────────────────────────────


class TestAlertCallback:
    """告警注册与冷却，避免告警风暴。"""

    def test_callback_invoked_on_warning(self):
        calls: List[CapacityMetrics] = []

        def cb(m):
            calls.append(m)

        mon = MemoryMonitor(warning_threshold=0.7)
        mon.register_alert_callback(cb)
        mon.check_capacity("short", 800, 1000)

        assert len(calls) == 1
        assert calls[0].alert_level == AlertLevel.WARNING

    def test_callback_invoked_on_critical(self):
        calls: List[CapacityMetrics] = []

        def cb(m):
            calls.append(m)

        mon = MemoryMonitor(critical_threshold=0.9)
        mon.register_alert_callback(cb)
        mon.check_capacity("short", 950, 1000)

        assert calls[0].alert_level == AlertLevel.CRITICAL

    def test_no_callback_on_normal(self):
        calls: List[CapacityMetrics] = []
        mon = MemoryMonitor()
        mon.register_alert_callback(lambda m: calls.append(m))
        mon.check_capacity("short", 100, 1000)
        assert calls == []

    def test_cooldown_suppresses_repeat_alerts(self):
        """冷却时间内连续触发不重复告警。"""
        calls: List[CapacityMetrics] = []
        mon = MemoryMonitor(warning_threshold=0.7, alert_cooldown=300.0)
        mon.register_alert_callback(lambda m: calls.append(m))

        for _ in range(5):
            mon.check_capacity("short", 800, 1000)

        # 5 次 check 应只在第一次告警
        assert len(calls) == 1

    def test_cooldown_expires_then_alerts_again(self, monkeypatch):
        """冷却过期后再次告警。"""
        calls: List[CapacityMetrics] = []
        # 短冷却便于测试
        mon = MemoryMonitor(warning_threshold=0.7, alert_cooldown=0.5)
        mon.register_alert_callback(lambda m: calls.append(m))

        # 把"现在"固定为可推进的时间点
        fake_now = [1000.0]
        monkeypatch.setattr("memory.monitor.time.time", lambda: fake_now[0])

        mon.check_capacity("short", 800, 1000)
        fake_now[0] += 0.6  # 超过 0.5s 冷却
        mon.check_capacity("short", 800, 1000)

        assert len(calls) == 2

    def test_callback_failure_does_not_propagate(self, capsys):
        """单个回调抛错不影响其它回调。"""
        mon = MemoryMonitor(warning_threshold=0.7)
        good_calls = []

        def bad_cb(m):
            raise RuntimeError("oops")

        def good_cb(m):
            good_calls.append(m)

        mon.register_alert_callback(bad_cb)
        mon.register_alert_callback(good_cb)

        mon.check_capacity("short", 800, 1000)

        # good_cb 仍被调用
        assert len(good_calls) == 1
        # 错误被吞掉，打印到 stderr（不抛）
        captured = capsys.readouterr()
        assert "oops" in captured.out or "oops" in captured.err

    def test_clear_callbacks(self):
        calls: List[CapacityMetrics] = []
        mon = MemoryMonitor(warning_threshold=0.7)
        mon.register_alert_callback(lambda m: calls.append(m))
        mon.clear_callbacks()

        mon.check_capacity("short", 800, 1000)
        assert calls == []


# ─── check_all + force_alert + get_latest ────────────────────────────────────


class TestBulkAndInspect:
    """批量检查 / 强制告警 / 最近指标查询。"""

    def test_check_all_returns_per_layer(self):
        mon = MemoryMonitor(warning_threshold=0.7)
        out = mon.check_all({
            "short": (800, 1000),       # warning
            "mid": (100, 1000),         # normal
            "long": (950, 1000),        # critical
        })
        assert out["short"].alert_level == AlertLevel.WARNING
        assert out["mid"].alert_level == AlertLevel.NORMAL
        assert out["long"].alert_level == AlertLevel.CRITICAL

    def test_get_latest_returns_most_recent(self):
        mon = MemoryMonitor()
        assert mon.get_latest("short") is None
        m = mon.check_capacity("short", 100, 1000)
        assert mon.get_latest("short") is m

    def test_force_alert_invokes_callback(self):
        calls: List[CapacityMetrics] = []
        mon = MemoryMonitor()
        mon.register_alert_callback(lambda m: calls.append(m))
        mon.force_alert("short", AlertLevel.WARNING, reason="test")
        assert len(calls) == 1
        assert calls[0].alert_level == AlertLevel.WARNING


# ─── 与 ShortTermMemory 的协作（集成烟雾） ──────────────────────────────────


class TestIntegrationWithShortTerm:
    """把监控器接到 ShortTermMemory 的 stats() 上，跑端到端。"""

    def test_alert_fires_when_cache_exceeds_threshold(self, tmp_path):
        from memory.short_term import ShortTermMemory

        stm = ShortTermMemory(root=tmp_path, session_id="s", max_size=10, persist=False)
        mon = MemoryMonitor(warning_threshold=0.7)
        fired: List[CapacityMetrics] = []
        mon.register_alert_callback(lambda m: fired.append(m))

        # 写入 8 条（80%）→ 应触发 WARNING
        for i in range(8):
            stm.set(f"k{i}", f"v{i}")
            s = stm.stats()
            mon.check_capacity(s["layer"], s["size"], s["capacity"])

        assert any(m.alert_level == AlertLevel.WARNING for m in fired)