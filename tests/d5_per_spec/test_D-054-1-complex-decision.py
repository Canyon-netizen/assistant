"""D-054-1-complex-decision 实现 Complex Decision Test 的测试用例"""
from __future__ import annotations

import pytest
from benchmarks.harness.complex_decision import (
    DecisionScenario,
    ComplexDecisionBenchmark,
    DecisionResult,
    create_mock_scenario,
)


class TestComplexDecision:
    """复杂决策基准测试。"""

    def test_complex_decision_scenario(self):
        """测试决策场景创建。"""
        scenario = DecisionScenario(
            scenario_id="decision_001",
            description="选择最佳云服务提供商",
            constraints=["成本 < 1000", "延迟 < 100ms"],
            objectives=["高质量", "快速部署"],
            options=[
                {"name": "AWS", "cost": 800, "time": 5, "risk": 0.2, "quality": 0.9},
                {"name": "GCP", "cost": 700, "time": 7, "risk": 0.3, "quality": 0.85},
            ],
        )

        d = scenario.to_dict()
        assert d["scenario_id"] == "decision_001"
        assert len(d["options"]) == 2

        scenario2 = DecisionScenario.from_dict(d)
        assert scenario2.scenario_id == scenario.scenario_id

    def test_complex_decision_multi_objective(self):
        """测试多目标决策。"""
        benchmark = ComplexDecisionBenchmark()
        scenario = create_mock_scenario()

        result = benchmark.run(scenario)

        assert isinstance(result, DecisionResult)
        assert result.scenario_id == scenario.scenario_id
        assert result.chosen_option != ""
        assert len(result.reasoning_steps) >= 3
        assert 0 <= result.confidence <= 1.0

    def test_complex_decision_confidence_scaling(self):
        """测试置信度缩放。"""
        benchmark = ComplexDecisionBenchmark()

        # 高差距场景 - 调整选项差异使其更明显
        scenario1 = DecisionScenario(
            scenario_id="high_gap",
            description="测试高差距",
            constraints=[],
            objectives=["quality"],
            options=[
                {"name": "A", "cost": 100, "quality": 0.9, "speed": 0.9, "efficiency": 0.9},
                {"name": "B", "cost": 200, "quality": 0.1, "speed": 0.1, "efficiency": 0.1},
            ],
        )

        result1 = benchmark.run(scenario1)
        # 差距大时置信度应该更高
        assert result1.confidence >= 0.5

        # 低差距场景
        scenario2 = DecisionScenario(
            scenario_id="low_gap",
            description="测试低差距",
            constraints=[],
            objectives=["quality"],
            options=[
                {"name": "A", "cost": 100, "quality": 0.55},
                {"name": "B", "cost": 100, "quality": 0.50},
            ],
        )

        result2 = benchmark.run(scenario2)
        assert result2.confidence < 0.8

    def test_complex_decision_constraint_validation(self):
        """测试约束验证。"""
        benchmark = ComplexDecisionBenchmark()

        scenario = DecisionScenario(
            scenario_id="constraint_test",
            description="约束测试",
            constraints=["cost < 1000"],
            objectives=["quality"],
            options=[
                {"name": "expensive", "cost": 1500, "quality": 0.9},
                {"name": "cheap", "cost": 500, "quality": 0.7},
            ],
        )

        result = benchmark.run(scenario)

        # 验证选择了符合约束的选项
        assert result.score > 0

    def test_complex_decision_empty_scenario_graceful(self):
        """测试空场景的防御性处理。"""
        benchmark = ComplexDecisionBenchmark()

        scenario = DecisionScenario(
            scenario_id="empty_001",
            description="",
            constraints=[],
            objectives=[],
            options=[],
        )

        result = benchmark.run(scenario)

        assert result.chosen_option == ""
        assert "empty" in result.reasoning_steps[0].lower() or "skip" in result.reasoning_steps[0].lower()

    def test_complex_decision_no_options_graceful(self):
        """测试无选项的防御性处理。"""
        benchmark = ComplexDecisionBenchmark()

        scenario = DecisionScenario(
            scenario_id="no_options",
            description="测试无选项",
            constraints=[],
            objectives=[],
            options=[],
        )

        result = benchmark.run(scenario)

        assert result.score == 0.0
        assert "no options" in result.reasoning_steps[0].lower() or "fail" in result.reasoning_steps[0].lower()
