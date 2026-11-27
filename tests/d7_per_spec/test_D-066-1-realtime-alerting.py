"""D-066-1-realtime-alerting 测试用例。

测试目标：
- app/backend/monitoring/monitoring.py 中的 AlertManager（实时告警通道）
- app/backend/monitor.py 中的 Monitor.alerts()（阈值告警计算）

⚠ **两个实现都测**：AlertManager 是**通道**（订阅 / 触发 / 激活 / 解决），
Monitor.alerts() 是**阈值判定**（错误率 / 延迟 / LLM 错误率 ⇒ 生成告警）。
⚠ 二者不互相替代：通道通了不代表阈值算对了。

依赖：模块不存在时对应部分跳过。
"""
from __future__ import annotations

import pytest


# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from app.backend.monitor import Monitor, get_monitor
from app.backend.monitoring.monitoring import Alert, AlertManager

_HAS_MONITORING = True  # 保留标记：各用例里的 skip 分支读起来统一
_HAS_MONITOR = True


class TestAlertManager:
    """AlertManager（实时告警通道）测试套件。"""

    @pytest.fixture
    def manager(self):
        if not _HAS_MONITORING:
            pytest.skip("app.backend.monitoring.monitoring not available")
        return AlertManager()

    def _alert(self, name="a", severity="warning", message="msg"):
        return Alert(name=name, severity=severity, message=message)

    def test_fire_records_alert(self, manager):
        """fire() 之后 active() 能看到该告警。"""
        manager.fire(self._alert())

        active = manager.active()
        assert len(active) == 1
        assert active[0].name == "a"
        assert active[0].severity == "warning"
        assert active[0].message == "msg"

    def test_subscribe_receives_alert(self, manager):
        """subscribe() 的回调在 fire() 时被调用。"""
        received = []
        manager.subscribe(lambda a: received.append(a))

        manager.fire(self._alert())
        assert len(received) == 1
        assert received[0].name == "a"

    def test_multiple_subscribers(self, manager):
        """多个订阅者都收到告警。"""
        first, second = [], []
        manager.subscribe(first.append)
        manager.subscribe(second.append)

        manager.fire(self._alert())
        assert len(first) == 1
        assert len(second) == 1

    def test_subscriber_exception_does_not_block(self, manager):
        """⚠ 回调抛异常**不阻塞**主流程（也不影响其他订阅者）。"""

        def boom(_alert):
            raise RuntimeError("subscriber failed")

        received = []
        manager.subscribe(boom)
        manager.subscribe(received.append)

        manager.fire(self._alert())  # 不应抛出去
        assert len(received) == 1, "later subscriber should still be called"

    def test_active_filters_by_severity(self, manager):
        """active(severity) 只返回该严重级别的告警。"""
        manager.fire(self._alert(name="w", severity="warning"))
        manager.fire(self._alert(name="e", severity="error"))

        assert len(manager.active("error")) == 1
        assert manager.active("error")[0].name == "e"
        assert len(manager.active("warning")) == 1
        assert len(manager.active()) == 2

    def test_resolve_marks_alert_inactive(self, manager):
        """resolve(name) 把未解决的告警标记为 resolved。"""
        manager.fire(self._alert(name="target"))

        count = manager.resolve("target")
        assert count == 1
        assert manager.active() == []

    def test_resolve_unknown_name(self, manager):
        """resolve 不存在的名字返回 0。"""
        manager.fire(self._alert(name="other"))
        assert manager.resolve("nonexistent") == 0

    def test_resolve_does_not_double_count(self, manager):
        """已 resolved 的告警不会被重复计数。"""
        manager.fire(self._alert(name="x"))
        manager.resolve("x")
        assert manager.resolve("x") == 0

    def test_resolve_matching_name_multiple(self, manager):
        """同名多条告警一次 resolve 全部解决。"""
        manager.fire(self._alert(name="dup"))
        manager.fire(self._alert(name="dup"))

        assert manager.resolve("dup") == 2
        assert manager.active() == []

    def test_alert_metadata(self, manager):
        """Alert 的 metadata 被保留。"""
        a = Alert(name="m", severity="error", message="x", metadata={"k": 1})
        manager.fire(a)
        assert manager.active()[0].metadata == {"k": 1}


class TestMonitorAlerts:
    """Monitor.alerts()（阈值告警判定）测试套件。"""

    @pytest.fixture
    def monitor(self):
        if not _HAS_MONITOR:
            pytest.skip("app.backend.monitor not available")
        mon = Monitor()
        # 重置所有计数器为 0，确保测试条件可预测
        mon.counters["requests_total"] = 0
        mon.counters["requests_error"] = 0
        mon.counters["llm_calls"] = 0
        mon.counters["llm_errors"] = 0
        mon.counters["skill_calls"] = 0
        mon.llm_elapsed_total = 0.0
        # 清空 deques
        mon.requests.clear()
        mon.errors.clear()
        return mon

    def test_alert_triggered_when_threshold_exceeded(self, monitor):
        """验证错误率超阈值时触发告警。"""
        # 记录 25 个请求，其中 5 个失败（20% 错误率）
        for i in range(25):
            status = 500 if i < 5 else 200
            monitor.record_request("GET", "/api/chat", status, 100.0)

        alerts = monitor.alerts()

        # 验证有 error 级别告警
        error_alerts = [a for a in alerts if a.get("level") == "error"]
        assert len(error_alerts) > 0, "Should trigger error alert when error_rate >= 10%"

        # 验证告警文本包含错误率信息
        assert any("错误率" in a.get("text", "") for a in error_alerts)

    def test_alert_not_triggered_below_threshold(self, monitor):
        """验证错误率低于阈值时不触发告警。"""
        # 记录 25 个请求，全部成功
        for i in range(25):
            monitor.record_request("GET", "/api/chat", 200, 100.0)

        alerts = monitor.alerts()

        # 验证没有错误率告警
        error_alerts = [a for a in alerts if "错误率" in a.get("text", "")]
        assert len(error_alerts) == 0, "Should not trigger alert when error_rate < 10%"

    def test_alert_severity_levels(self, monitor):
        """验证不同 severity 级别的告警。"""
        # 1. 触发 warn 级别：P95 延迟 >= 3000ms
        for i in range(30):
            monitor.record_request("GET", "/api/chat", 200, 3500.0)

        alerts = monitor.alerts()

        # 验证有 warn 级别告警
        warn_alerts = [a for a in alerts if a.get("level") == "warn"]
        assert len(warn_alerts) > 0, "Should trigger warn alert for high latency"

    def test_alert_llm_high_error_rate(self, monitor):
        """验证 LLM 高错误率触发告警。"""
        # 记录 5 次 LLM 调用，4 次失败（80% 错误率）
        for i in range(5):
            ok = i < 1  # 只有第 0 次成功
            monitor.record_llm_call("qwen2.5", 1000.0, ok, "error" if not ok else "")

        alerts = monitor.alerts()

        # 验证有 LLM 错误率告警
        llm_alerts = [a for a in alerts if "LLM" in a.get("text", "")]
        assert len(llm_alerts) > 0, "Should trigger alert for high LLM error rate"

    def test_alert_error_count_threshold(self, monitor):
        """验证错误次数超阈值触发告警。"""
        # 记录同一错误 12 次（超过阈值 10）
        for i in range(12):
            monitor.record_error("TestError", "test error message", context="test")

        alerts = monitor.alerts()

        # 验证有 warn 级别告警
        warn_alerts = [a for a in alerts if a.get("level") == "warn"]
        assert len(warn_alerts) > 0, "Should trigger warn for error count >= 10"

    def test_alert_empty_when_healthy(self, monitor):
        """验证系统健康时无告警。"""
        # 记录少量正常请求
        for i in range(5):
            monitor.record_request("GET", "/api/chat", 200, 100.0)
            monitor.record_llm_call("qwen2.5", 500.0, True)

        alerts = monitor.alerts()

        # 验证没有告警
        assert len(alerts) == 0, "Should have no alerts when system is healthy"

    def test_alert_returns_list_of_dicts(self, monitor):
        """验证 alerts() 返回正确的数据结构。"""
        # 触发一个告警
        for i in range(25):
            status = 500 if i < 5 else 200
            monitor.record_request("GET", "/api/chat", status, 100.0)

        alerts = monitor.alerts()

        # 验证返回类型
        assert isinstance(alerts, list), "alerts() should return a list"

        # 验证每个告警的结构
        for alert in alerts:
            assert isinstance(alert, dict), "Each alert should be a dict"
            assert "level" in alert, "Alert should have 'level'"
            assert "text" in alert, "Alert should have 'text'"
            assert alert["level"] in ("error", "warn"), "Alert level should be error or warn"

    def test_alert_multiple_conditions(self, monitor):
        """验证多个条件同时满足时触发多个告警。"""
        # 触发多个告警条件：
        # 1. 高错误率
        # 2. 高延迟
        # 3. LLM 高错误率
        for i in range(30):
            # 高延迟 + 高错误率
            status = 500 if i < 5 else 200
            monitor.record_request("GET", "/api/chat", status, 3500.0)

        # LLM 高错误率
        for i in range(5):
            ok = i < 1
            monitor.record_llm_call("qwen2.5", 1000.0, ok, "error" if not ok else "")

        alerts = monitor.alerts()

        # 验证至少有 2 个不同类型的告警
        assert len(alerts) >= 2, f"Should trigger multiple alerts, got {len(alerts)}"
