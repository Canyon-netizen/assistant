"""Tests for agents.designer.ab_testing — A/B testing (C-047-1)."""
from __future__ import annotations

import random
import pytest

from agents.designer.ab_testing import (
    ABTestResult,
    ABTester,
    AllocationStrategy,
    Variant,
)


class TestVariant:
    def test_defaults(self):
        v = Variant(name="A", handler=lambda: "x")
        assert v.weight == 1.0
        assert v.metrics == {}

    def test_record_and_get_metric(self):
        v = Variant(name="A", handler=lambda: "x")
        v.record("latency_ms", 100)
        v.record("latency_ms", 200)
        stats = v.get_metric("latency_ms")
        assert stats["count"] == 2
        assert stats["mean"] == 150
        assert stats["min"] == 100
        assert stats["max"] == 200

    def test_get_metric_empty(self):
        v = Variant(name="A", handler=lambda: "x")
        stats = v.get_metric("missing")
        assert stats["count"] == 0


class TestABTester:
    def test_no_variants_raises(self):
        t = ABTester()
        with pytest.raises(ValueError):
            t.select_variant()

    def test_random_distribution(self):
        t = ABTester(strategy=AllocationStrategy.RANDOM)
        t.add_variant("A", lambda: "a")
        t.add_variant("B", lambda: "b")
        random.seed(42)
        counts = {"A": 0, "B": 0}
        for _ in range(100):
            counts[t.select_variant()] += 1
        assert counts["A"] > 0 and counts["B"] > 0

    def test_round_robin(self):
        t = ABTester(strategy=AllocationStrategy.ROUND_ROBIN)
        t.add_variant("A", lambda: "a")
        t.add_variant("B", lambda: "b")
        order = [t.select_variant() for _ in range(4)]
        assert order == ["A", "B", "A", "B"]

    def test_weighted_distribution(self):
        t = ABTester(strategy=AllocationStrategy.WEIGHTED)
        t.add_variant("A", lambda: "a", weight=1.0)
        t.add_variant("B", lambda: "b", weight=9.0)
        random.seed(0)
        counts = {"A": 0, "B": 0}
        for _ in range(1000):
            counts[t.select_variant()] += 1
        # B 应被选中约 9 倍
        assert counts["B"] > counts["A"] * 3

    def test_run_returns_result(self):
        t = ABTester()
        t.add_variant("A", lambda x: f"a-{x}")
        t.add_variant("B", lambda x: f"b-{x}")
        result = t.run("input")
        assert isinstance(result, ABTestResult)
        assert result.output.startswith(("a-", "b-"))

    def test_record_and_get_winner(self):
        t = ABTester()
        t.add_variant("A", lambda: "x")
        t.add_variant("B", lambda: "x")
        # A 慢,B 快
        for _ in range(5):
            t.record_metric("A", "latency_ms", 200)
            t.record_metric("B", "latency_ms", 100)
        winner = t.get_winner("latency_ms", higher_is_better=False)
        assert winner == "B"

    def test_get_comparison(self):
        t = ABTester()
        t.add_variant("A", lambda: "x")
        t.add_variant("B", lambda: "x")
        t.record_metric("A", "latency_ms", 100)
        t.record_metric("B", "latency_ms", 150)
        comp = t.get_comparison("latency_ms")
        assert "A" in comp and "B" in comp
        assert comp["A"]["mean"] == 100

    def test_thompson_select(self):
        t = ABTester(strategy=AllocationStrategy.THOMPSON)
        t.add_variant("A", lambda: "x")
        t.add_variant("B", lambda: "x")
        # 给 A 多分样本和好的数据
        for _ in range(10):
            t.record_metric("A", "success", 1.0)
            t.record_metric("B", "success", 0.0)
        chosen = t.select_variant()
        assert chosen in ["A", "B"]


class TestIntegrationSmoke:
    def test_full_workflow(self):
        """完整流程:加 variants → run → record → 找出 winner。"""
        t = ABTester(strategy=AllocationStrategy.WEIGHTED)
        t.add_variant("baseline", lambda q: f"baseline:{q}", weight=1.0)
        t.add_variant("treatment", lambda q: f"treatment:{q}", weight=2.0)

        # 跑 10 次
        for i in range(10):
            result = t.run(f"q{i}")
            assert result.chosen in ("baseline", "treatment")

        # 模拟指标记录
        for i in range(10):
            t.record_metric("baseline", "score", 0.5)
            t.record_metric("treatment", "score", 0.8)

        winner = t.get_winner("score")
        assert winner == "treatment"