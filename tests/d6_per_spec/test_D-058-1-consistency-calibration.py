"""D-058-1-consistency-calibration 实现 Consistency Calibration Test 的测试用例"""

import pytest

from benchmarks.harness.eval_ui_schema import EvalScore
from benchmarks.harness.consistency import (
    RatingMatrix,
    KrippendorffAlpha,
    Disagreement,
    ConsistencyReport,
    ConsistencyChecker,
)


class TestConsistencyCalibration:
    """测试评分一致性检验。"""

    def test_rating_matrix_construction(self):
        """测试 RatingMatrix 的构建。"""
        matrix = RatingMatrix()

        # Add ratings
        matrix.add_rating("item1", "rater1", 8.0)
        matrix.add_rating("item1", "rater2", 7.5)
        matrix.add_rating("item2", "rater1", 9.0)
        matrix.add_rating("item2", "rater2", 8.5)

        # Check items and raters
        assert len(matrix.items) == 2
        assert "item1" in matrix.items
        assert "item2" in matrix.items
        assert len(matrix.raters) == 2
        assert "rater1" in matrix.raters
        assert "rater2" in matrix.raters

        # Check ratings
        assert matrix.get_rating("item1", "rater1") == 8.0
        assert matrix.get_rating("item1", "rater2") == 7.5

        # Check serialization
        data = matrix.to_dict()
        assert "items" in data
        assert "raters" in data
        assert "matrix" in data

        # Check deserialization
        restored = RatingMatrix.from_dict(data)
        assert restored.get_rating("item1", "rater1") == 8.0

    def test_krippendorff_alpha_perfect_agreement(self):
        """测试 Krippendorff's Alpha 完美一致情况。"""
        matrix = RatingMatrix()

        # Perfect agreement: all raters give same score
        matrix.add_rating("item1", "rater1", 8.0)
        matrix.add_rating("item1", "rater2", 8.0)
        matrix.add_rating("item2", "rater1", 7.0)
        matrix.add_rating("item2", "rater2", 7.0)

        alpha_calc = KrippendorffAlpha(scale="interval")
        alpha = alpha_calc.compute(matrix)

        # Perfect agreement should give alpha = 1.0
        assert alpha == 1.0

    def test_krippendorff_alpha_disagreement(self):
        """测试 Krippendorff's Alpha 不一致情况。"""
        matrix = RatingMatrix()

        # Complete disagreement: raters give opposite scores
        matrix.add_rating("item1", "rater1", 10.0)
        matrix.add_rating("item1", "rater2", 0.0)
        matrix.add_rating("item2", "rater1", 10.0)
        matrix.add_rating("item2", "rater2", 0.0)

        alpha_calc = KrippendorffAlpha(scale="interval")
        alpha = alpha_calc.compute(matrix)

        # Complete disagreement should give alpha close to 0 or negative
        assert alpha <= 0.0

    def test_consistency_checker(self):
        """测试 ConsistencyChecker 的功能。"""
        # Create sample EvalScore objects
        scores = [
            EvalScore(
                score_id="s1",
                answer_id="a1",
                evaluator_id="e1",
                dimension_scores={"accuracy": 8.0, "completeness": 7.0},
                overall_score=7.5,
            ),
            EvalScore(
                score_id="s2",
                answer_id="a1",
                evaluator_id="e2",
                dimension_scores={"accuracy": 7.5, "completeness": 7.5},
                overall_score=7.5,
            ),
            EvalScore(
                score_id="s3",
                answer_id="a2",
                evaluator_id="e1",
                dimension_scores={"accuracy": 9.0, "completeness": 8.0},
                overall_score=8.5,
            ),
            EvalScore(
                score_id="s4",
                answer_id="a2",
                evaluator_id="e2",
                dimension_scores={"accuracy": 8.5, "completeness": 8.0},
                overall_score=8.25,
            ),
        ]

        checker = ConsistencyChecker(scale="interval")
        report = checker.check_consistency(scores)

        # Check report structure
        assert isinstance(report, ConsistencyReport)
        assert report.n_items >= 2
        assert report.n_raters >= 2
        assert 0 <= report.alpha <= 1.0
        assert report.agreement_level in ["excellent", "good", "moderate", "poor", "very_poor"]

    def test_consistency_report(self):
        """测试 ConsistencyReport 的序列化和反序列化。"""
        report = ConsistencyReport(
            alpha=0.75,
            n_items=10,
            n_raters=3,
            agreement_level="good",
            recommendations=["建议重新培训", "检查评分标准"],
        )

        # Test serialization
        data = report.to_dict()
        assert data["alpha"] == 0.75
        assert data["n_items"] == 10
        assert data["n_raters"] == 3
        assert data["agreement_level"] == "good"

        # Test deserialization
        restored = ConsistencyReport.from_dict(data)
        assert restored.alpha == 0.75
        assert restored.n_items == 10


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
