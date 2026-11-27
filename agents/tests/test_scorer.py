r"""Tests for agents.scorer — C-021 multi-dim scoring."""
from __future__ import annotations

import pytest

from agents.scorer import (
    DEFAULT_DIMENSIONS,
    MultiDimScore,
    MultiDimScorer,
    Score,
)


# ─── Score 单维度 ────────────────────────────────────────────────────────


class TestScore:
    def test_score_clamped_to_unit(self):
        s = Score(dimension="x", score=1.5, weight=0.5)
        assert s.score == 1.0

        s2 = Score(dimension="x", score=-0.3, weight=0.5)
        assert s2.score == 0.0

    def test_to_dict_round_trip(self):
        s = Score(dimension="acc", score=0.8, weight=0.5, details={"k": "v"})
        d = s.to_dict()
        assert d["dimension"] == "acc"
        assert d["score"] == 0.8
        assert d["details"] == {"k": "v"}


# ─── MultiDimScore 聚合 ──────────────────────────────────────────────────


class TestMultiDimScore:
    def test_overall_clamped(self):
        m = MultiDimScore(overall=2.0, dimensions=[])
        assert m.overall == 1.0

    def test_by_dimension_lookup(self):
        s = Score("acc", 0.8, 0.3)
        m = MultiDimScore(overall=0.5, dimensions=[s])
        assert m.by_dimension("acc") is s
        assert m.by_dimension("ghost") is None

    def test_to_dict(self):
        s = Score("acc", 0.8, 0.3)
        m = MultiDimScore(overall=0.8, dimensions=[s], metadata={"x": 1})
        d = m.to_dict()
        assert d["overall"] == 0.8
        assert d["dimensions"][0]["dimension"] == "acc"
        assert d["metadata"] == {"x": 1}


# ─── MultiDimScorer：构造校验 ──────────────────────────────────────────────


class TestScorerInit:
    def test_default_dimensions_sum_to_one(self):
        m = MultiDimScorer()
        assert abs(sum(m.dimensions.values()) - 1.0) < 1e-6

    def test_custom_dimensions_must_sum_to_one(self):
        with pytest.raises(ValueError):
            MultiDimScorer({"a": 0.5, "b": 0.3})  # 0.8 ≠ 1.0

    def test_accepts_exactly_one_within_tolerance(self):
        s = MultiDimScorer({"a": 0.5, "b": 0.4999999, "c": 1e-7})
        assert abs(sum(s.dimensions.values()) - 1.0) < 1e-6

    def test_rejects_zero_sum(self):
        with pytest.raises(ValueError):
            MultiDimScorer({"a": 0.0, "b": 0.0})


# ─── 各维度默认实现 ──────────────────────────────────────────────────────


class TestDefaultScores:
    def setup_method(self):
        self.s = MultiDimScorer()

    def test_empty_facts_all_one(self):
        """没有 facts 时各维度退化为 1.0（无证据问题）。"""
        r = self.s.score("正文", facts=[])
        for d in r.dimensions:
            assert d.score == 1.0, d.dimension

    def test_accuracy_only_correct(self):
        facts = [{"verdict": True}, {"verdict": True}, {"verdict": False}]
        r = self.s.score("x", facts)
        acc = r.by_dimension("accuracy")
        assert acc.score == pytest.approx(2 / 3)

    def test_completeness(self):
        facts = [{"covered": True}, {"covered": False}, {"covered": True}]
        r = self.s.score("x", facts)
        comp = r.by_dimension("completeness")
        assert comp.score == pytest.approx(2 / 3)

    def test_consistency(self):
        facts = [{"contradiction": False}, {"contradiction": True}]
        r = self.s.score("x", facts)
        cons = r.by_dimension("consistency")
        assert cons.score == 0.5

    def test_verifiability(self):
        facts = [{"source": "x"}, {"source": None}, {"source": ""}]
        r = self.s.score("x", facts)
        ver = r.by_dimension("verifiability")
        # 有 source 视作可验证；None 和空字符串都不可
        assert ver.score == pytest.approx(1 / 3)

    def test_coherence_empty_facts_one(self):
        r = self.s.score("x", facts=[])
        coh = r.by_dimension("coherence")
        assert coh.score == 1.0


# ─── 加权聚合 ──────────────────────────────────────────────────────────────


class TestOverall:
    def test_overall_is_weighted_sum(self):
        # 全部 1.0 → overall = 1.0
        s = MultiDimScorer()
        r = s.score("x", [{"verdict": True, "covered": True,
                            "contradiction": False, "source": "x"}] * 5)
        assert r.overall == pytest.approx(1.0)

    def test_overall_weighted_correctly(self):
        # accuracy=1.0, completeness=0.0, others=1.0
        # 默认权重：acc=0.30, comp=0.20, cons=0.25, ver=0.15, coh=0.10
        # overall = 0.30*1 + 0.20*0 + 0.25*1 + 0.15*1 + 0.10*1 = 0.80
        facts = [{"verdict": True, "covered": False, "contradiction": False,
                  "source": "x"}]
        s = MultiDimScorer()
        r = s.score("x", facts)
        expected = 0.30 + 0.25 + 0.15 + 0.10  # = 0.80
        assert r.overall == pytest.approx(expected)

    def test_custom_weights(self):
        # 只关心 accuracy
        s = MultiDimScorer(dimensions={"accuracy": 1.0})
        facts = [{"verdict": True}, {"verdict": False}]
        r = s.score("x", facts)
        assert r.overall == 0.5


# ─── 自定义维度与降级 ──────────────────────────────────────────────────────


class TestCustomAndFailure:
    def test_missing_method_returns_zero(self):
        s = MultiDimScorer(dimensions={"unknown_dim": 1.0})
        r = s.score("x")
        unknown = r.by_dimension("unknown_dim")
        assert unknown.score == 0.0
        assert unknown.details.get("warning")

    def test_method_exception_recorded(self):
        def bad_method(content, facts):
            raise RuntimeError("boom")
        s = MultiDimScorer(
            dimensions={"x": 1.0},
            score_methods={"x": bad_method},
        )
        r = s.score("x")
        x = r.by_dimension("x")
        assert x.score == 0.0
        assert "boom" in x.details.get("error", "")

    def test_override_method(self):
        # 把 accuracy 改成永远返回 0.5
        s = MultiDimScorer(
            dimensions={"accuracy": 1.0},
            score_methods={"accuracy": lambda c, f: 0.5},
        )
        r = s.score("x", [{"verdict": True}, {"verdict": False}])
        assert r.overall == 0.5

    def test_score_metadata_passes_through(self):
        s = MultiDimScorer()
        r = s.score("x", [], metadata={"src": "test"})
        assert r.metadata == {"src": "test"}