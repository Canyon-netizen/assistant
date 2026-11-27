"""评分一致性检验（Krippendorff's alpha）。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class RatingMatrix:
    """评分矩阵：行=评测项，列=评估者，值=分数。"""
    items: List[str] = field(default_factory=list)
    raters: List[str] = field(default_factory=list)
    _matrix: Dict[Tuple[str, str], float] = field(default_factory=dict)

    def add_rating(self, item: str, rater: str, score: float) -> None:
        """添加一个评分。"""
        if item not in self.items:
            self.items.append(item)
        if rater not in self.raters:
            self.raters.append(rater)
        self._matrix[(item, rater)] = score

    def get_rating(self, item: str, rater: str) -> Optional[float]:
        """获取指定项的评分。"""
        return self._matrix.get((item, rater))

    def get_item_ratings(self, item: str) -> Dict[str, float]:
        """获取某个评测项的所有评分。"""
        return {rater: self._matrix[(item, rater)]
                for rater in self.raters
                if (item, rater) in self._matrix}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "items": self.items,
            "raters": self.raters,
            "matrix": {f"{k[0]}::{k[1]}": v for k, v in self._matrix.items()},
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> RatingMatrix:
        matrix = cls(items=data.get("items", []), raters=data.get("raters", []))
        raw = data.get("matrix", {})
        for key, value in raw.items():
            item, rater = key.split("::")
            matrix._matrix[(item, rater)] = value
        return matrix


class KrippendorffAlpha:
    """Krippendorff's Alpha 计算器。"""

    def __init__(self, scale: str = "interval"):
        """
        初始化。

        Args:
            scale: 评分尺度类型，支持 nominal/ordinal/interval/ratio
        """
        self.scale = scale

    def _nominal_diff(self, v1: float, v2: float) -> float:
        """名义尺度差异。"""
        return 0.0 if v1 == v2 else 1.0

    def _ordinal_diff(self, v1: float, v2: float) -> float:
        """有序尺度差异（需要排序后计算）。"""
        return 0.0 if v1 == v2 else 1.0

    def _interval_diff(self, v1: float, v2: float) -> float:
        """区间尺度差异。"""
        return (v1 - v2) ** 2

    def _ratio_diff(self, v1: float, v2: float) -> float:
        """比率尺度差异。"""
        if v1 == 0 and v2 == 0:
            return 0.0
        return ((v1 - v2) ** 2) / (v1 * v2) if v1 != 0 and v2 != 0 else float('inf')

    def _diff(self, v1: float, v2: float) -> float:
        """根据尺度类型计算差异。"""
        if self.scale == "nominal":
            return self._nominal_diff(v1, v2)
        elif self.scale == "ordinal":
            return self._ordinal_diff(v1, v2)
        elif self.scale == "interval":
            return self._interval_diff(v1, v2)
        elif self.scale == "ratio":
            return self._ratio_diff(v1, v2)
        return self._interval_diff(v1, v2)

    def compute(self, rating_matrix: RatingMatrix) -> float:
        """计算 Krippendorff's Alpha。"""
        items = rating_matrix.items
        raters = rating_matrix.raters

        if not items or not raters:
            return 0.0

        # 收集所有有效评分
        all_ratings = []
        for (item, rater), score in rating_matrix._matrix.items():
            all_ratings.append(score)

        if len(all_ratings) < 2:
            return 1.0  # 只有一个评分，视为完全一致

        # 计算观测到的差异
        observed_diff = 0.0
        n_comparisons = 0

        for item in items:
            ratings = rating_matrix.get_item_ratings(item)
            rater_list = list(ratings.keys())
            for i in range(len(rater_list)):
                for j in range(i + 1, len(rater_list)):
                    r1, r2 = rater_list[i], rater_list[j]
                    v1, v2 = ratings[r1], ratings[r2]
                    observed_diff += self._diff(v1, v2)
                    n_comparisons += 1

        if n_comparisons == 0:
            return 1.0

        # 计算期望差异（使用所有评分对）
        all_ratings_sorted = sorted(all_ratings)
        expected_diff = 0.0
        n_total = len(all_ratings)
        n_expected = n_total * (n_total - 1) // 2

        for i in range(n_total):
            for j in range(i + 1, n_total):
                expected_diff += self._diff(all_ratings_sorted[i], all_ratings_sorted[j])

        # 计算 alpha
        if expected_diff == 0:
            return 1.0 if observed_diff == 0 else 0.0

        alpha = 1.0 - (observed_diff / n_comparisons) / (expected_diff / n_expected)
        return alpha


@dataclass
class Disagreement:
    """评分不一致详情。"""
    item: str
    rater1: str
    rater2: str
    score1: float
    score2: float
    difference: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ConsistencyReport:
    """一致性报告。"""
    alpha: float
    n_items: int
    n_raters: int
    agreement_level: str
    recommendations: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ConsistencyReport:
        return cls(**data)


class ConsistencyChecker:
    """评分一致性检查器。"""

    def __init__(self, scale: str = "interval"):
        self.alpha_calculator = KrippendorffAlpha(scale=scale)

    def check_consistency(self, scores: List[Any]) -> ConsistencyReport:
        """检查评分一致性。"""
        if not scores:
            return ConsistencyReport(
                alpha=0.0,
                n_items=0,
                n_raters=0,
                agreement_level="no_data",
                recommendations=["无评分数据"],
            )

        # 构建评分矩阵
        matrix = RatingMatrix()

        # 从 EvalScore 对象提取评分
        # 假设 scores 是 EvalScore 或类似的评分对象
        # 按 answer_id (item) 和 evaluator_id (rater) 组织
        item_ratings: Dict[str, Dict[str, float]] = {}

        for score in scores:
            # 支持 EvalScore 或字典
            answer_id = score.answer_id if hasattr(score, 'answer_id') else score.get('answer_id', '')
            evaluator_id = score.evaluator_id if hasattr(score, 'evaluator_id') else score.get('evaluator_id', '')
            dimension = score.dimension_scores if hasattr(score, 'dimension_scores') else score.get('dimension_scores', {})
            overall = score.overall_score if hasattr(score, 'overall_score') else score.get('overall_score', 0.0)

            if not answer_id or not evaluator_id:
                continue

            # 使用维度分数或总分
            if dimension:
                # 聚合所有维度分数
                avg_score = sum(dimension.values()) / len(dimension) if dimension else 0.0
            else:
                avg_score = overall

            if answer_id not in item_ratings:
                item_ratings[answer_id] = {}
            item_ratings[answer_id][evaluator_id] = avg_score

        # 填充矩阵
        for item, ratings in item_ratings.items():
            for rater, score in ratings.items():
                matrix.add_rating(item, rater, score)

        # 计算 alpha
        alpha = self.alpha_calculator.compute(matrix)

        # 确定一致性等级
        if alpha >= 0.8:
            level = "excellent"
        elif alpha >= 0.667:
            level = "good"
        elif alpha >= 0.4:
            level = "moderate"
        elif alpha >= 0.2:
            level = "poor"
        else:
            level = "very_poor"

        # 生成建议
        recommendations = []
        if alpha < 0.667:
            recommendations.append("建议重新培训评估者")
            recommendations.append("检查评分标准是否清晰")
        if alpha < 0.4:
            recommendations.append("需要制定更详细的评分细则")
            recommendations.append("考虑增加评估者数量以提高可靠性")

        return ConsistencyReport(
            alpha=alpha,
            n_items=len(matrix.items),
            n_raters=len(matrix.raters),
            agreement_level=level,
            recommendations=recommendations,
        )

    def get_disagreements(self, scores: List[Any]) -> List[Disagreement]:
        """获取评分不一致的详情。"""
        if not scores:
            return []

        # 构建评分矩阵
        matrix = RatingMatrix()

        for score in scores:
            answer_id = score.answer_id if hasattr(score, 'answer_id') else score.get('answer_id', '')
            evaluator_id = score.evaluator_id if hasattr(score, 'evaluator_id') else score.get('evaluator_id', '')
            dimension = score.dimension_scores if hasattr(score, 'dimension_scores') else score.get('dimension_scores', {})
            overall = score.overall_score if hasattr(score, 'overall_score') else score.get('overall_score', 0.0)

            if not answer_id or not evaluator_id:
                continue

            if dimension:
                avg_score = sum(dimension.values()) / len(dimension) if dimension else 0.0
            else:
                avg_score = overall

            matrix.add_rating(answer_id, evaluator_id, avg_score)

        # 找出不一致
        disagreements = []
        for item in matrix.items:
            ratings = matrix.get_item_ratings(item)
            rater_list = list(ratings.keys())
            for i in range(len(rater_list)):
                for j in range(i + 1, len(rater_list)):
                    r1, r2 = rater_list[i], rater_list[j]
                    s1, s2 = ratings[r1], ratings[r2]
                    diff = abs(s1 - s2)
                    if diff > 2.0:  # 阈值
                        disagreements.append(Disagreement(
                            item=item,
                            rater1=r1,
                            rater2=r2,
                            score1=s1,
                            score2=s2,
                            difference=diff,
                        ))

        return disagreements
