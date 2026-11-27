"""D-059-1-score-calibration 实现 Score Calibration Test 的测试用例"""

import pytest

from benchmarks.harness.eval_ui_schema import EvalScore
from benchmarks.harness.score_calibration import (
    CalibratedScore,
    AggregatedResult,
    ScoreCalibrator,
    normalize_scores,
)


class TestScoreCalibration:
    """测试分数校准功能。"""

    def test_calibrate_single_dimension(self):
        """测试单维度分数校准。"""
        calibrator = ScoreCalibrator(target_mean=5.0, target_std=1.5)

        raw_scores = [6.0, 7.0, 8.0, 5.0, 4.0]
        result = calibrator.calibrate(raw_scores)

        assert isinstance(result, CalibratedScore)
        assert result.original_scores == raw_scores
        assert result.mean > 0
        assert result.std >= 0
        assert 0 <= result.percentile <= 100
        assert 0 <= result.calibrated_score <= 10

    def test_calibrate_multi_dimension(self):
        """测试多维度分数校准。"""
        calibrator = ScoreCalibrator(target_mean=5.0, target_std=1.5)

        dimension_scores = {
            "accuracy": [7.0, 8.0, 9.0],
            "completeness": [6.0, 7.0, 8.0],
            "reasoning": [5.0, 6.0, 7.0],
            "clarity": [8.0, 9.0, 10.0],
        }

        result = calibrator.calibrate_multi_dimension(dimension_scores)

        assert "accuracy" in result
        assert "completeness" in result
        assert "reasoning" in result
        assert "clarity" in result

        for dim, calibrated in result.items():
            assert isinstance(calibrated, CalibratedScore)
            assert 0 <= calibrated.calibrated_score <= 10

    def test_z_score_calculation(self):
        """测试 Z-score 计算。"""
        calibrator = ScoreCalibrator()

        # With mean=7, std=2, score=9 gives z=1
        raw_scores = [5.0, 7.0, 9.0]
        result = calibrator.calibrate(raw_scores)

        # z_score should be calculated for the first score
        assert isinstance(result.z_score, float)

    def test_percentile_calculation(self):
        """测试百分位数计算。"""
        calibrator = ScoreCalibrator()

        raw_scores = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
        result = calibrator.calibrate(raw_scores)

        # First score (1.0) should be at low percentile
        assert result.percentile > 0
        assert result.percentile < 50

    def test_aggregate_final(self):
        """测试最终聚合功能。"""
        calibrator = ScoreCalibrator()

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
        ]

        result = calibrator.aggregate_final(scores)

        assert isinstance(result, AggregatedResult)
        assert result.question_id != ""
        assert len(result.dimension_scores) > 0
        assert 0 <= result.overall_score <= 10
        assert 0 <= result.confidence <= 1.0
        assert isinstance(result.report, str)
        assert len(result.report) > 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
