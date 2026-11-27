"""D-069-1-custom-alerts 测试用例。

测试目标：app/backend/monitoring/monitoring.py 中的 AlertRule 和 RuleEngine
- AlertRule: 自定义告警规则定义
- RuleEngine: 规则评估引擎

依赖：无外部依赖，纯 Python dataclass + json。
"""
from __future__ import annotations

import pytest


# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from app.backend.monitoring.monitoring import AlertRule, RuleEngine

_HAS_MONITORING = True  # 保留标记：各用例里的 skip 分支读起来统一


@pytest.fixture
def rule_engine():
    """创建独立的 RuleEngine 实例。"""
    return RuleEngine()


class TestCustomAlertRule:
    """AlertRule 测试套件。"""

    def test_alert_rule_instantiation(self):
        """验证 AlertRule 可以正常实例化。"""
        rule = AlertRule(
            name="high_error_rate",
            metric="error_rate",
            op="gt",
            threshold=10.0,
            severity="warning"
        )
        assert rule.name == "high_error_rate"
        assert rule.metric == "error_rate"
        assert rule.op == "gt"
        assert rule.threshold == 10.0
        assert rule.severity == "warning"
        assert rule.enabled is True

    def test_alert_rule_defaults(self):
        """验证 AlertRule 默认值正确。"""
        rule = AlertRule(
            name="test_rule",
            metric="latency",
            op="gt",
            threshold=1000.0
        )
        assert rule.severity == "warning"
        assert rule.for_seconds == 0.0
        assert rule.enabled is True

    def test_alert_rule_all_operations(self):
        """验证支持所有操作符。"""
        operations = ["gt", "lt", "eq", "ne"]
        for op in operations:
            rule = AlertRule(
                name=f"rule_{op}",
                metric="value",
                op=op,
                threshold=50.0
            )
            assert rule.op == op

    def test_alert_rule_disabled(self):
        """验证规则可以禁用。"""
        rule = AlertRule(
            name="disabled_rule",
            metric="value",
            op="gt",
            threshold=10.0,
            enabled=False
        )
        assert rule.enabled is False


class TestRuleEngine:
    """RuleEngine 测试套件。"""

    def test_rule_engine_empty_evaluate(self, rule_engine):
        """验证空引擎评估返回空列表。"""
        result = rule_engine.evaluate({})
        assert result == []

    def test_rule_engine_add_rule(self, rule_engine):
        """验证可以添加规则。"""
        rule = AlertRule(
            name="test_rule",
            metric="cpu",
            op="gt",
            threshold=80.0,
            severity="warning"
        )
        rule_engine.add(rule)

        # 验证规则已添加（评估时应该触发）
        metrics = {"cpu": 90.0}
        triggered = rule_engine.evaluate(metrics)
        assert len(triggered) == 1
        assert triggered[0].name == "test_rule"

    def test_rule_engine_gt_operation(self, rule_engine):
        """验证大于操作符 (gt) 正确工作。"""
        rule = AlertRule(
            name="high_latency",
            metric="latency_ms",
            op="gt",
            threshold=2000.0
        )
        rule_engine.add(rule)

        # 超过阈值 -> 触发
        assert len(rule_engine.evaluate({"latency_ms": 2500.0})) == 1
        # 正好等于阈值 -> 不触发
        assert len(rule_engine.evaluate({"latency_ms": 2000.0})) == 0
        # 低于阈值 -> 不触发
        assert len(rule_engine.evaluate({"latency_ms": 1500.0})) == 0

    def test_rule_engine_lt_operation(self, rule_engine):
        """验证小于操作符 (lt) 正确工作。"""
        rule = AlertRule(
            name="low_memory",
            metric="memory_mb",
            op="lt",
            threshold=100.0
        )
        rule_engine.add(rule)

        # 低于阈值 -> 触发
        assert len(rule_engine.evaluate({"memory_mb": 50.0})) == 1
        # 正好等于阈值 -> 不触发
        assert len(rule_engine.evaluate({"memory_mb": 100.0})) == 0
        # 高于阈值 -> 不触发
        assert len(rule_engine.evaluate({"memory_mb": 200.0})) == 0

    def test_rule_engine_eq_operation(self, rule_engine):
        """验证等于操作符 (eq) 正确工作。"""
        rule = AlertRule(
            name="exact_match",
            metric="status",
            op="eq",
            threshold=500.0
        )
        rule_engine.add(rule)

        # 正好等于 -> 触发
        assert len(rule_engine.evaluate({"status": 500.0})) == 1
        # 不等于 -> 不触发
        assert len(rule_engine.evaluate({"status": 200.0})) == 0

    def test_rule_engine_ne_operation(self, rule_engine):
        """验证不等于操作符 (ne) 正确工作。"""
        rule = AlertRule(
            name="not_healthy",
            metric="health_status",
            op="ne",
            threshold=1.0
        )
        rule_engine.add(rule)

        # 不等于 -> 触发
        assert len(rule_engine.evaluate({"health_status": 0.0})) == 1
        # 等于 -> 不触发
        assert len(rule_engine.evaluate({"health_status": 1.0})) == 0

    def test_rule_engine_disabled_rule_not_triggered(self, rule_engine):
        """验证禁用的规则不会触发。"""
        rule = AlertRule(
            name="disabled_rule",
            metric="value",
            op="gt",
            threshold=10.0,
            enabled=False
        )
        rule_engine.add(rule)

        # 即使值超过阈值也不触发
        assert len(rule_engine.evaluate({"value": 100.0})) == 0

    def test_rule_engine_missing_metric(self, rule_engine):
        """验证缺失的指标不触发任何规则。"""
        rule = AlertRule(
            name="some_rule",
            metric="missing_metric",
            op="gt",
            threshold=10.0
        )
        rule_engine.add(rule)

        # 指标不存在 -> 不触发
        assert len(rule_engine.evaluate({"other_metric": 100.0})) == 0
        assert len(rule_engine.evaluate({})) == 0

    def test_rule_engine_multiple_rules(self, rule_engine):
        """验证多条规则同时评估。"""
        rule_engine.add(AlertRule(name="high_cpu", metric="cpu", op="gt", threshold=80.0))
        rule_engine.add(AlertRule(name="high_mem", metric="memory", op="gt", threshold=90.0))
        rule_engine.add(AlertRule(name="low_disk", metric="disk", op="lt", threshold=10.0))

        # 只有一个指标超过阈值
        metrics = {"cpu": 85.0, "memory": 50.0, "disk": 50.0}
        triggered = rule_engine.evaluate(metrics)
        assert len(triggered) == 1
        assert triggered[0].name == "high_cpu"

    def test_rule_engine_multiple_triggers(self, rule_engine):
        """验证多条规则同时触发。"""
        rule_engine.add(AlertRule(name="rule1", metric="cpu", op="gt", threshold=80.0))
        rule_engine.add(AlertRule(name="rule2", metric="memory", op="gt", threshold=90.0))

        # 两个指标都超过阈值
        metrics = {"cpu": 85.0, "memory": 95.0}
        triggered = rule_engine.evaluate(metrics)
        assert len(triggered) == 2
        rule_names = {r.name for r in triggered}
        assert "rule1" in rule_names
        assert "rule2" in rule_names

    def test_rule_engine_returns_rule_objects(self, rule_engine):
        """验证 evaluate() 返回 AlertRule 对象而非字典。"""
        rule = AlertRule(
            name="test_rule",
            metric="value",
            op="gt",
            threshold=10.0
        )
        rule_engine.add(rule)

        triggered = rule_engine.evaluate({"value": 20.0})
        assert len(triggered) == 1
        # 验证返回的是 AlertRule 对象
        assert isinstance(triggered[0], AlertRule)
        assert triggered[0].name == "test_rule"
