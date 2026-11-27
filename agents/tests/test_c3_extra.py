"""Tests for agents.fact_check_extras — C3 补充模块 (C-022~C-030 剩余 7 个 spec)。"""
from __future__ import annotations

import pytest

from agents.fact_check_extras import (
    AntiHallucination,
    CitationGraph,
    ConfusionMatrix,
    ConsistencyReport,
    CrossDocConsistency,
    ExplainabilityEngine,
    Explanation,
    FeedbackSample,
    OnlineLearner,
    ThresholdPolicy,
)


# ────────── C-022 Citation Graph ──────────


class TestCitationGraph:
    def test_add_paper_and_citation(self):
        g = CitationGraph()
        g.add_paper("A", "Paper A")
        g.add_citation("A", "B")
        assert "A" in g.nodes
        assert "B" in g.nodes

    def test_get_cites(self):
        g = CitationGraph()
        g.add_citation("A", "B")
        g.add_citation("A", "C")
        cites = g.get_cites("A")
        assert set(cites) == {"B", "C"}

    def test_get_cited_by(self):
        g = CitationGraph()
        g.add_citation("A", "X")
        g.add_citation("B", "X")
        assert sorted(g.get_cited_by("X")) == ["A", "B"]

    def test_get_impact(self):
        g = CitationGraph()
        g.add_citation("A", "X")
        g.add_citation("B", "X")
        g.add_citation("C", "X")
        assert g.get_impact("X") == 3

    def test_find_path_direct(self):
        g = CitationGraph()
        g.add_citation("A", "B")
        assert g.find_path("A", "B") == ["A", "B"]

    def test_find_path_transitive(self):
        g = CitationGraph()
        g.add_citation("A", "B")
        g.add_citation("B", "C")
        path = g.find_path("A", "C")
        assert path == ["A", "B", "C"]

    def test_find_path_no_path(self):
        g = CitationGraph()
        g.add_paper("A")
        g.add_paper("B")
        assert g.find_path("A", "B") is None


# ────────── C-024 Cross-Doc Consistency ──────────


class TestCrossDocConsistency:
    def test_all_consistent(self):
        c = CrossDocConsistency()
        report = c.check([
            ("doc1", "year", 2023),
            ("doc2", "year", 2023),
        ])
        assert report.is_consistent
        assert report.confidence == 1.0

    def test_conflict_detected(self):
        c = CrossDocConsistency()
        report = c.check([
            ("doc1", "year", 2023),
            ("doc2", "year", 2024),
        ])
        assert not report.is_consistent
        assert len(report.conflicts) == 1

    def test_multiple_conflicts_lower_confidence(self):
        c = CrossDocConsistency()
        report = c.check([
            ("doc1", "year", 2023),
            ("doc2", "year", 2024),
            ("doc1", "author", "alice"),
            ("doc2", "author", "bob"),
        ])
        assert not report.is_consistent
        assert report.confidence < 1.0

    def test_single_claim_no_conflict(self):
        c = CrossDocConsistency()
        report = c.check([("doc1", "year", 2023)])
        assert report.is_consistent


# ────────── C-025 Anti-Hallucination ──────────


class TestAntiHallucination:
    def test_detect_unsupported_year(self):
        h = AntiHallucination()
        text = "DPR 论文发表于 2020 年。"
        sources = []  # 无来源
        flagged = h.detect(text, sources)
        assert len(flagged) > 0

    def test_supported_year_not_flagged(self):
        h = AntiHallucination()
        text = "DPR 发表于 2020 年。"
        sources = ["DPR 论文 2020 年发表"]
        flagged = h.detect(text, sources)
        assert len(flagged) == 0

    def test_no_hallucination_markers(self):
        h = AntiHallucination()
        text = "DPR 是一种检索方法。"
        flagged = h.detect(text, [])
        assert len(flagged) == 0


# ────────── C-027 Explainability ──────────


class TestExplainability:
    def test_basic_explanation(self):
        engine = ExplainabilityEngine()
        exp = engine.explain([
            ("relevance", 0.5, 0.8),
            ("recency", 0.3, 0.6),
            ("authority", 0.2, 0.9),
        ])
        assert exp.decision in ("accept", "reject")
        assert len(exp.factors) == 3
        assert exp.confidence > 0

    def test_decision_accept_when_high(self):
        engine = ExplainabilityEngine()
        exp = engine.explain([("factor", 1.0, 0.9)])
        assert exp.decision == "accept"

    def test_decision_reject_when_low(self):
        engine = ExplainabilityEngine()
        exp = engine.explain([("factor", 1.0, 0.3)])
        assert exp.decision == "reject"

    def test_factors_sorted_by_contribution(self):
        engine = ExplainabilityEngine()
        exp = engine.explain([
            ("low", 0.1, 1.0),    # 0.1
            ("high", 1.0, 0.9),   # 0.9
        ])
        # "high" should be first
        assert exp.factors[0]["name"] == "high"


# ────────── C-028 User Threshold ──────────


class TestThresholdPolicy:
    def test_above_threshold_ok(self):
        p = ThresholdPolicy(min_confidence=0.7)
        ok, action = p.check(0.8)
        assert ok is True
        assert action == "ok"

    def test_below_threshold_warn(self):
        p = ThresholdPolicy(min_confidence=0.7, on_below="warn")
        ok, action = p.check(0.5)
        assert ok is False
        assert action == "warn"

    def test_below_threshold_block(self):
        p = ThresholdPolicy(min_confidence=0.9, on_below="block")
        ok, action = p.check(0.5)
        assert ok is False
        assert action == "block"


# ────────── C-029 Confusion Matrix ──────────


class TestConfusionMatrix:
    def test_precision_recall(self):
        cm = ConfusionMatrix(true_positive=8, false_positive=2, true_negative=90, false_negative=10)
        assert cm.precision() == 0.8
        assert cm.recall() == pytest.approx(8/18, abs=1e-6)

    def test_fpr(self):
        cm = ConfusionMatrix(true_positive=10, false_positive=5, true_negative=85, false_negative=0)
        # FPR = FP / (FP + TN)
        assert cm.fpr() == pytest.approx(5/90, abs=1e-6)

    def test_f1(self):
        cm = ConfusionMatrix(true_positive=10, false_positive=5, true_negative=80, false_negative=5)
        # P = 10/15 = 0.667, R = 10/15 = 0.667
        # F1 = 2*0.667*0.667 / (0.667+0.667) = 0.667
        assert cm.f1() == pytest.approx(0.667, abs=1e-2)

    def test_empty_matrix(self):
        cm = ConfusionMatrix()
        assert cm.precision() == 0.0
        assert cm.recall() == 0.0


# ────────── C-030 Online Learner ──────────


class TestOnlineLearner:
    def test_constructor_rejects_zero_window(self):
        with pytest.raises(ValueError):
            OnlineLearner(window_size=0)

    def test_initial_bias_zero(self):
        l = OnlineLearner()
        assert l.get_bias() == 0.0

    def test_add_sample_updates_bias(self):
        l = OnlineLearner()
        sample = FeedbackSample(query="q", prediction=0.5, actual=0.7)
        l.add(sample)
        assert l.get_bias() > 0  # 正误差 → 偏置增加

    def test_predict_within_range(self):
        l = OnlineLearner()
        l.add(FeedbackSample(query="q", prediction=0.5, actual=0.5))
        for raw in [0.1, 0.5, 0.9]:
            pred = l.predict(raw)
            assert 0.0 <= pred <= 1.0

    def test_window_limit(self):
        l = OnlineLearner(window_size=5)
        for i in range(20):
            l.add(FeedbackSample(query=f"q{i}", prediction=0.5, actual=0.5))
        assert len(l.samples) == 5

    def test_recent_avg_error(self):
        l = OnlineLearner()
        for actual in [0.7, 0.8]:
            l.add(FeedbackSample(query="q", prediction=0.5, actual=actual))
        assert l.get_recent_avg_error() == pytest.approx(0.25, abs=1e-6)


class TestIntegrationSmoke:
    def test_combined_factcheck_workflow(self):
        """C-022 + C-024 + C-029 联合验证。"""
        # 1. 构建引用图
        g = CitationGraph()
        g.add_citation("DPR", "BERT")
        g.add_citation("DPR", "BM25")
        # BERT 和 BM25 各被引 1 次
        assert g.get_impact("BERT") == 1
        assert g.get_impact("BM25") == 1
        # DPR 引了 2 个
        assert len(g.get_cites("DPR")) == 2

        # 2. 跨文档一致性
        c = CrossDocConsistency()
        report = c.check([
            ("paper1", "DPR_year", 2020),
            ("paper2", "DPR_year", 2020),
        ])
        assert report.is_consistent

        # 3. 评估指标
        cm = ConfusionMatrix(true_positive=15, false_positive=3, true_negative=80, false_negative=2)
        assert cm.precision() > 0.8