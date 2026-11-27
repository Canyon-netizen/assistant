"""评分校准：将多人评分转换为标准化分数。"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from benchmarks.harness.eval_ui_schema import EvalScore


@dataclass
class CalibratedScore:
    """校准后的分数。"""
    original_scores: List[float]
    mean: float
    std: float
    z_score: float
    percentile: float
    calibrated_score: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> CalibratedScore:
        return cls(**data)


@dataclass
class AggregatedResult:
    """聚合结果。"""
    question_id: str
    dimension_scores: Dict[str, float]
    overall_score: float
    confidence: float
    report: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> AggregatedResult:
        return cls(**data)


class ScoreCalibrator:
    """分数校准器。"""

    def __init__(self, target_mean: float = 5.0, target_std: float = 1.5):
        """
        初始化校准器。

        Args:
            target_mean: 目标均值
            target_std: 目标标准差
        """
        self.target_mean = target_mean
        self.target_std = target_std

    def _calculate_percentile(self, value: float, sorted_data: List[float]) -> float:
        """计算百分位数。"""
        if not sorted_data:
            return 0.0
        n = len(sorted_data)
        count = sum(1 for x in sorted_data if x < value)
        count += sum(0.5 for x in sorted_data if x == value)
        return (count / n) * 100

    def calibrate(self, raw_scores: List[float]) -> CalibratedScore:
        """
        校准单维度分数。

        Args:
            raw_scores: 原始分数列表

        Returns:
            CalibratedScore 对象
        """
        if not raw_scores:
            return CalibratedScore(
                original_scores=[],
                mean=0.0,
                std=0.0,
                z_score=0.0,
                percentile=0.0,
                calibrated_score=self.target_mean,
            )

        if len(raw_scores) == 1:
            # 只有一个分数，直接映射到目标均值
            return CalibratedScore(
                original_scores=raw_scores,
                mean=raw_scores[0],
                std=0.0,
                z_score=0.0,
                percentile=50.0,
                calibrated_score=self.target_mean,
            )

        # 计算统计量
        mean = statistics.mean(raw_scores)
        std = statistics.stdev(raw_scores) if len(raw_scores) > 1 else 0.0

        # 计算 z-score
        if std > 0:
            z_score = (raw_scores[0] - mean) / std  # 使用第一个分数计算 z-score
        else:
            z_score = 0.0

        # 计算百分位数
        sorted_scores = sorted(raw_scores)
        percentile = self._calculate_percentile(raw_scores[0], sorted_scores)

        # 转换为目标分布的分数
        calibrated_score = self.target_mean + z_score * self.target_std
        # 限制在 0-10 范围内
        calibrated_score = max(0.0, min(10.0, calibrated_score))

        return CalibratedScore(
            original_scores=raw_scores,
            mean=mean,
            std=std,
            z_score=z_score,
            percentile=percentile,
            calibrated_score=calibrated_score,
        )

    def calibrate_multi_dimension(
        self, dimension_scores: Dict[str, List[float]]
    ) -> Dict[str, CalibratedScore]:
        """
        多维度分数校准。

        Args:
            dimension_scores: 维度名称到分数列表的映射

        Returns:
            各维度的校准分数
        """
        return {
            dim: self.calibrate(scores)
            for dim, scores in dimension_scores.items()
        }

    def aggregate_final(self, scores: List[EvalScore]) -> AggregatedResult:
        """
        聚合多个 EvalScore 生成最终结果。

        Args:
            scores: 评分列表

        Returns:
            聚合结果
        """
        if not scores:
            return AggregatedResult(
                question_id="",
                dimension_scores={},
                overall_score=0.0,
                confidence=0.0,
                report="无评分数据",
            )

        # 获取 question_id（假设所有分数对应同一问题）
        question_id = scores[0].answer_id.split("_")[0] if scores else ""

        # 收集各维度的分数
        dim_groups: Dict[str, List[float]] = {}
        overall_scores = []

        for score in scores:
            # 收集维度分数
            if hasattr(score, 'dimension_scores') and score.dimension_scores:
                for dim, val in score.dimension_scores.items():
                    if dim not in dim_groups:
                        dim_groups[dim] = []
                    dim_groups[dim].append(val)
            # 收集总分
            if hasattr(score, 'overall_score'):
                overall_scores.append(score.overall_score)

        # 校准各维度
        calibrated_dims = self.calibrate_multi_dimension(dim_groups)
        dimension_scores = {
            dim: cs.calibrated_score
            for dim, cs in calibrated_dims.items()
        }

        # 校准总分
        if overall_scores:
            overall_calibrated = self.calibrate(overall_scores)
            overall_score = overall_calibrated.calibrated_score
        else:
            overall_score = 0.0

        # 计算置信度（基于评估者数量和一致性）
        confidence = min(1.0, len(scores) / 5.0)  # 5 个以上评估者达到满分置信度

        # 生成报告
        report = self._generate_report(scores, dimension_scores, overall_score)

        return AggregatedResult(
            question_id=question_id,
            dimension_scores=dimension_scores,
            overall_score=overall_score,
            confidence=confidence,
            report=report,
        )

    def _generate_report(
        self,
        scores: List[EvalScore],
        dimension_scores: Dict[str, float],
        overall_score: float,
    ) -> str:
        """生成报告文本。"""
        parts = [f"综合得分: {overall_score:.2f}/10"]
        parts.append(f"评估人数: {len(scores)}")

        if dimension_scores:
            dim_parts = []
            for dim, score in dimension_scores.items():
                dim_parts.append(f"{dim}: {score:.2f}")
            parts.append("维度得分: " + ", ".join(dim_parts))

        return "; ".join(parts)


def normalize_scores(
    scores: List[float],
    min_val: float = 0.0,
    max_val: float = 10.0,
) -> List[float]:
    """
    将分数归一化到指定范围。

    Args:
        scores: 原始分数
        min_val: 目标最小值
        max_val: 目标最大值

    Returns:
        归一化后的分数
    """
    if not scores:
        return []

    raw_min = min(scores)
    raw_max = max(scores)

    if raw_max == raw_min:
        # 所有分数相同，返回目标均值
        target_mid = (min_val + max_val) / 2
        return [target_mid] * len(scores)

    normalized = []
    for s in scores:
        scaled = (s - raw_min) / (raw_max - raw_min)
        normalized.append(min_val + scaled * (max_val - min_val))

    return normalized
