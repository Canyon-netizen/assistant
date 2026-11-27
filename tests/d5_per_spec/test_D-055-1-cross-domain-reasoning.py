"""D-055-1-cross-domain-reasoning 实现 Cross-Domain Reasoning Test 的测试用例"""
from __future__ import annotations

import pytest
from benchmarks.harness.cross_domain import (
    CrossDomainTask,
    CrossDomainBenchmark,
    CrossDomainResult,
    create_mock_task,
)


class TestCrossDomain:
    """跨域推理基准测试。"""

    def test_cross_domain_task_multi_domain(self):
        """测试多领域任务创建。"""
        task = CrossDomainTask(
            task_id="cross_001",
            domains=["mathematics", "physics", "computer_science"],
            problem="设计机器学习算法处理量子计算优化问题",
            required_knowledge_areas=["quantum", "ML", "optimization"],
        )

        d = task.to_dict()
        assert d["task_id"] == "cross_001"
        assert len(d["domains"]) == 3

        task2 = CrossDomainTask.from_dict(d)
        assert task2.task_id == task.task_id
        assert task2.domains == task.domains

    def test_cross_domain_reasoning_chain(self):
        """测试推理链生成。"""
        benchmark = CrossDomainBenchmark()
        task = create_mock_task()

        result = benchmark.run(task)

        assert isinstance(result, CrossDomainResult)
        assert result.task_id == task.task_id
        assert len(result.reasoning_chain) >= 3

    def test_cross_domain_coverage_scoring(self):
        """测试领域覆盖率评分。"""
        benchmark = CrossDomainBenchmark()

        # 使用与 domain_keywords 匹配的领域
        task = CrossDomainTask(
            task_id="coverage_test",
            domains=["computer_science", "mathematics"],
            problem="使用algorithm和probability理论解决optimization问题涉及statistics和linear algebra计算",
            required_knowledge_areas=["computer_science", "mathematics"],
        )

        result = benchmark.run(task)

        assert result.score >= 0
        assert len(result.domain_coverages) > 0

        # 验证覆盖率为 0-1 之间
        for coverage in result.domain_coverages.values():
            assert 0 <= coverage <= 1

    def test_cross_domain_graceful_degradation(self):
        """测试优雅降级。"""
        benchmark = CrossDomainBenchmark()

        # 空问题
        task_empty = CrossDomainTask(
            task_id="empty_001",
            domains=["computer_science"],
            problem="",
        )

        result_empty = benchmark.run(task_empty)
        assert result_empty.score == 0.0
        assert "empty" in result_empty.reasoning_chain[0].lower() or "skip" in result_empty.reasoning_chain[0].lower()

        # 无领域
        task_no_domain = CrossDomainTask(
            task_id="no_domain_001",
            domains=[],
            problem="Test problem",
        )

        result_no_domain = benchmark.run(task_no_domain)
        assert result_no_domain.score == 0.0

    def test_cross_domain_accuracy_calculation(self):
        """测试准确率计算。"""
        benchmark = CrossDomainBenchmark()

        task = CrossDomainTask(
            task_id="accuracy_test",
            domains=["computer_science", "biology"],
            problem="使用神经网络和基因算法解决生物信息学问题涉及机器学习和DNA分析",
            required_knowledge_areas=["neural networks", "gene", "ML"],
        )

        result = benchmark.run(task)

        assert 0 <= result.accuracy <= 1.0

    def test_cross_domain_reasoning_quality(self):
        """测试推理质量。"""
        benchmark = CrossDomainBenchmark()

        task = CrossDomainTask(
            task_id="quality_test",
            domains=["mathematics", "physics", "chemistry"],
            problem="结合物理和化学原理解决材料科学问题需要数学建模和热力学分析",
            required_knowledge_areas=["physics", "chemistry", "math"],
        )

        result = benchmark.run(task)

        # 验证推理链包含关键步骤
        assert any("分析" in step or "应用" in step for step in result.reasoning_chain)

        # 验证覆盖了多个领域
        assert len(result.domain_coverages) >= 2
