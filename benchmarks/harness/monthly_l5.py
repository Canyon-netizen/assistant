"""月度 L5 复盘协议：聚合人类专家评测结果，生成月度质量报告。"""
from __future__ import annotations

import random
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from benchmarks.harness.eval_ui_schema import EvalScore


@dataclass
class L5ReviewSession:
    """L5 评审会话。"""
    session_id: str
    date: datetime
    evaluator_id: str
    reviewed_items: List[str] = field(default_factory=list)
    feedback: str = ""

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["date"] = self.date.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> L5ReviewSession:
        if isinstance(data.get("date"), str):
            data["date"] = datetime.fromisoformat(data["date"])
        return cls(**data)


@dataclass
class MonthlyL5Report:
    """月度 L5 报告。"""
    month: str  # format: "2024-01"
    total_questions: int
    total_answers: int
    avg_scores: Dict[str, float]
    dimension_breakdown: Dict[str, Dict[str, float]]
    trend_analysis: Dict[str, Any]
    top_issues: List[str] = field(default_factory=list)
    recommendations: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> MonthlyL5Report:
        return cls(**data)


@dataclass
class TrendAnalysis:
    """趋势分析。"""
    period: str
    score_change: float
    trend_direction: str  # "improving", "stable", "declining"
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> TrendAnalysis:
        return cls(**data)


class MonthlyL5Aggregator:
    """月度 L5 聚合器。"""

    def __init__(self):
        self._reviews: List[L5ReviewSession] = []
        self._scores_by_month: Dict[str, List[EvalScore]] = {}

    def add_review(self, review: L5ReviewSession) -> None:
        """添加评审会话。"""
        self._reviews.append(review)

    def add_scores(self, month: str, scores: List[EvalScore]) -> None:
        """添加月度评分数据。"""
        if month not in self._scores_by_month:
            self._scores_by_month[month] = []
        self._scores_by_month[month].extend(scores)

    def generate_report(self, year_month: str) -> MonthlyL5Report:
        """
        生成月度报告。

        Args:
            year_month: 年月，格式 "YYYY-MM"

        Returns:
            月度 L5 报告
        """
        scores = self._scores_by_month.get(year_month, [])

        if not scores:
            # 生成模拟数据用于演示
            return self._generate_mock_report(year_month)

        # 计算统计数据
        total_questions = len(set(s.answer_id.split("_")[0] for s in scores if s.answer_id))
        total_answers = len(scores)

        # 计算各维度平均分
        dim_sums: Dict[str, float] = {}
        dim_counts: Dict[str, int] = {}
        overall_sum = 0.0

        for score in scores:
            overall_sum += score.overall_score

            for dim, val in score.dimension_scores.items():
                dim_sums[dim] = dim_sums.get(dim, 0.0) + val
                dim_counts[dim] = dim_counts.get(dim, 0) + 1

        avg_scores = {}
        if scores:
            avg_scores["overall"] = overall_sum / len(scores)

        for dim, total in dim_sums.items():
            if dim_counts[dim] > 0:
                avg_scores[dim] = total / dim_counts[dim]

        # 维度分解
        dimension_breakdown = {}
        for dim, avg in avg_scores.items():
            dimension_breakdown[dim] = {
                "average": avg,
                "min": min(s.dimension_scores.get(dim, s.overall_score) for s in scores),
                "max": max(s.dimension_scores.get(dim, s.overall_score) for s in scores),
            }

        # 趋势分析
        trend_analysis = self._analyze_trend(year_month)

        # 识别主要问题
        top_issues = self._identify_top_issues(scores)

        # 生成建议
        recommendations = self._generate_recommendations(avg_scores)

        return MonthlyL5Report(
            month=year_month,
            total_questions=total_questions,
            total_answers=total_answers,
            avg_scores=avg_scores,
            dimension_breakdown=dimension_breakdown,
            trend_analysis=asdict(trend_analysis),
            top_issues=top_issues,
            recommendations=recommendations,
        )

    def get_trend(self, months: int) -> TrendAnalysis:
        """
        获取多个月份的趋势。

        Args:
            months: 月份数量

        Returns:
            趋势分析结果
        """
        sorted_months = sorted(self._scores_by_month.keys())

        if len(sorted_months) < 2:
            return TrendAnalysis(
                period=f"{months} months",
                score_change=0.0,
                trend_direction="stable",
                details={"note": "数据不足"},
            )

        # 获取最早和最晚的月份
        first_month = sorted_months[0]
        last_month = sorted_months[-1]

        first_scores = self._scores_by_month.get(first_month, [])
        last_scores = self._scores_by_month.get(last_month, [])

        if not first_scores or not last_scores:
            return TrendAnalysis(
                period=f"{months} months",
                score_change=0.0,
                trend_direction="stable",
                details={"note": "数据不足"},
            )

        first_avg = sum(s.overall_score for s in first_scores) / len(first_scores)
        last_avg = sum(s.overall_score for s in last_scores) / len(last_scores)

        change = last_avg - first_avg

        if change > 0.5:
            direction = "improving"
        elif change < -0.5:
            direction = "declining"
        else:
            direction = "stable"

        return TrendAnalysis(
            period=f"{first_month} to {last_month}",
            score_change=change,
            trend_direction=direction,
            details={
                "first_month_avg": first_avg,
                "last_month_avg": last_avg,
                "month_count": len(sorted_months),
            },
        )

    def _analyze_trend(self, current_month: str) -> TrendAnalysis:
        """分析趋势。"""
        months = sorted(self._scores_by_month.keys())
        if len(months) < 2:
            return TrendAnalysis(
                period=current_month,
                score_change=0.0,
                trend_direction="stable",
                details={"note": "数据不足"},
            )

        # 计算与上月的变化
        current_idx = months.index(current_month) if current_month in months else -1
        if current_idx > 0:
            prev_month = months[current_idx - 1]
            current_scores = self._scores_by_month.get(current_month, [])
            prev_scores = self._scores_by_month.get(prev_month, [])

            if current_scores and prev_scores:
                current_avg = sum(s.overall_score for s in current_scores) / len(current_scores)
                prev_avg = sum(s.overall_score for s in prev_scores) / len(prev_scores)
                change = current_avg - prev_avg
            else:
                change = 0.0
        else:
            change = 0.0

        if change > 0.3:
            direction = "improving"
        elif change < -0.3:
            direction = "declining"
        else:
            direction = "stable"

        return TrendAnalysis(
            period=current_month,
            score_change=change,
            trend_direction=direction,
            details={},
        )

    def _identify_top_issues(self, scores: List[EvalScore]) -> List[str]:
        """识别主要问题。"""
        issues = []

        # 找出平均分最低的维度
        dim_scores: Dict[str, List[float]] = {}
        for score in scores:
            for dim, val in score.dimension_scores.items():
                dim_scores.setdefault(dim, []).append(val)

        if dim_scores:
            dim_avgs = {dim: sum(vals) / len(vals) for dim, vals in dim_scores.items()}
            lowest_dim = min(dim_avgs, key=dim_avgs.get)
            if dim_avgs[lowest_dim] < 6.0:
                issues.append(f"维度 '{lowest_dim}' 平均分偏低 ({dim_avgs[lowest_dim]:.2f})")

        # 找出评分差异过大的情况
        overall_scores = [s.overall_score for s in scores]
        if len(overall_scores) > 1:
            import statistics
            try:
                std = statistics.stdev(overall_scores)
                if std > 2.0:
                    issues.append(f"评分标准差较大 ({std:.2f})，评估一致性需改进")
            except statistics.StatisticsError:
                pass

        return issues[:3]  # 最多返回 3 个问题

    def _generate_recommendations(self, avg_scores: Dict[str, float]) -> List[str]:
        """生成建议。"""
        recommendations = []

        overall = avg_scores.get("overall", 0.0)

        if overall < 6.0:
            recommendations.append("整体得分偏低，建议加强模型训练")
        elif overall < 7.5:
            recommendations.append("整体表现良好，但有提升空间")

        # 针对低分维度给出建议
        for dim, avg in avg_scores.items():
            if dim != "overall" and avg < 6.0:
                recommendations.append(f"针对 '{dim}' 维度的改进建议：加强相关能力")

        if not recommendations:
            recommendations.append("继续保持当前表现")

        return recommendations

    def _generate_mock_report(self, year_month: str) -> MonthlyL5Report:
        """生成模拟报告（用于演示）。"""
        random.seed(hash(year_month) % (2**32))

        # 模拟一些合理的分数
        avg_overall = 6.5 + random.random() * 2

        return MonthlyL5Report(
            month=year_month,
            total_questions=random.randint(10, 30),
            total_answers=random.randint(30, 100),
            avg_scores={
                "overall": round(avg_overall, 2),
                "accuracy": round(avg_overall + random.uniform(-0.5, 0.5), 2),
                "completeness": round(avg_overall + random.uniform(-0.5, 0.5), 2),
                "reasoning": round(avg_overall + random.uniform(-0.5, 0.5), 2),
                "clarity": round(avg_overall + random.uniform(-0.5, 0.5), 2),
            },
            dimension_breakdown={
                "accuracy": {"average": avg_overall + 0.2, "min": 4.0, "max": 9.5},
                "completeness": {"average": avg_overall - 0.1, "min": 3.5, "max": 9.0},
                "reasoning": {"average": avg_overall + 0.1, "min": 4.0, "max": 9.0},
                "clarity": {"average": avg_overall + 0.3, "min": 4.5, "max": 9.5},
            },
            trend_analysis={
                "period": year_month,
                "score_change": round(random.uniform(-0.5, 0.5), 2),
                "trend_direction": random.choice(["improving", "stable", "declining"]),
                "details": {"note": "mock data"},
            },
            top_issues=[
                "部分维度评分一致性有待提高",
                "复杂问题的回答质量波动较大",
            ],
            recommendations=[
                "建议增加评估者培训",
                "关注复杂问题的回答质量",
            ],
        )
