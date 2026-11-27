"""D-060-1-monthly-l5 实现 Monthly L5 Evaluation 的测试用例"""

import pytest
from datetime import datetime

from benchmarks.harness.monthly_l5 import (
    L5ReviewSession,
    MonthlyL5Report,
    TrendAnalysis,
    MonthlyL5Aggregator,
)


class TestMonthlyL5:
    """测试月度 L5 评测功能。"""

    def test_monthly_report_structure(self):
        """测试 MonthlyL5Report 的结构。"""
        report = MonthlyL5Report(
            month="2024-01",
            total_questions=15,
            total_answers=45,
            avg_scores={"overall": 7.5, "accuracy": 8.0},
            dimension_breakdown={
                "accuracy": {"average": 8.0, "min": 5.0, "max": 10.0},
            },
            trend_analysis={
                "period": "2024-01",
                "score_change": 0.5,
                "trend_direction": "improving",
            },
            top_issues=["Issue 1", "Issue 2"],
            recommendations=["Rec 1", "Rec 2"],
        )

        # Test serialization
        data = report.to_dict()
        assert data["month"] == "2024-01"
        assert data["total_questions"] == 15
        assert data["total_answers"] == 45
        assert data["avg_scores"]["overall"] == 7.5

        # Test deserialization
        restored = MonthlyL5Report.from_dict(data)
        assert restored.month == "2024-01"
        assert restored.total_questions == 15

    def test_add_review_and_generate(self):
        """测试添加评审并生成报告。"""
        aggregator = MonthlyL5Aggregator()

        # Add a review session
        review = L5ReviewSession(
            session_id="session_001",
            date=datetime(2024, 1, 15),
            evaluator_id="eval_001",
            reviewed_items=["q001", "q002"],
            feedback="Good progress",
        )
        aggregator.add_review(review)

        # Generate report
        report = aggregator.generate_report("2024-01")

        assert isinstance(report, MonthlyL5Report)
        assert report.month == "2024-01"

    def test_monthly_aggregator_empty(self):
        """测试空聚合器的行为。"""
        aggregator = MonthlyL5Aggregator()

        # Generate report with no data - should return mock data
        report = aggregator.generate_report("2024-06")

        assert isinstance(report, MonthlyL5Report)
        assert report.month == "2024-06"

    def test_trend_analysis(self):
        """测试趋势分析功能。"""
        aggregator = MonthlyL5Aggregator()

        # Add scores for different months
        from benchmarks.harness.eval_ui_schema import EvalScore

        scores_jan = [
            EvalScore(
                score_id="s1",
                answer_id="a1",
                evaluator_id="e1",
                dimension_scores={"accuracy": 7.0},
                overall_score=7.0,
            ),
        ]
        scores_feb = [
            EvalScore(
                score_id="s2",
                answer_id="a2",
                evaluator_id="e1",
                dimension_scores={"accuracy": 8.0},
                overall_score=8.0,
            ),
        ]

        aggregator.add_scores("2024-01", scores_jan)
        aggregator.add_scores("2024-02", scores_feb)

        # Get trend
        trend = aggregator.get_trend(months=2)

        assert isinstance(trend, TrendAnalysis)
        assert trend.period is not None

    def test_monthly_l5_mock_data(self):
        """测试模拟数据生成。"""
        # Test that mock data can be generated
        aggregator = MonthlyL5Aggregator()

        # Generate mock report for a new month
        report = aggregator.generate_report("2024-12")

        assert report.month == "2024-12"
        assert report.total_questions > 0
        assert len(report.avg_scores) > 0
        assert "overall" in report.avg_scores
        assert len(report.recommendations) > 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
