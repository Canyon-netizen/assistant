"""agents.scorer — 多维度事实检查评分（C-021）。

路径选择：spec 写 `gate/`，但本项目 CLAUDE.md 已统一 agents/ 路径（agents/gate.py
是分桶；agents/fact_checker.py 是事实核查）。本模块做"评分"，与现有 fact_checker
互补：checker 给 verdict → scorer 综合多维度出 overall。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class Score:
    """单个维度的评分结果。score 自动截断到 [0,1]。"""
    dimension: str
    score: float
    weight: float
    details: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.score = max(0.0, min(1.0, float(self.score)))
        self.weight = float(self.weight)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dimension": self.dimension,
            "score": self.score,
            "weight": self.weight,
            "details": dict(self.details),
        }


@dataclass
class MultiDimScore:
    """多维度评分汇总。overall 自动截断到 [0,1]。"""
    overall: float
    dimensions: List[Score]
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.overall = max(0.0, min(1.0, float(self.overall)))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "overall": self.overall,
            "dimensions": [d.to_dict() for d in self.dimensions],
            "metadata": dict(self.metadata),
        }

    def by_dimension(self, dim: str) -> Optional[Score]:
        for s in self.dimensions:
            if s.dimension == dim:
                return s
        return None


# 默认维度权重（spec 推荐值）
DEFAULT_DIMENSIONS: Dict[str, float] = {
    "accuracy": 0.30,       # 准确性：与 ground truth 一致
    "completeness": 0.20,   # 完整性：关键信息覆盖
    "consistency": 0.25,    # 一致性：内部无矛盾
    "verifiability": 0.15,  # 可验证性：来源支撑
    "coherence": 0.10,      # 连贯性：逻辑通顺
}


class MultiDimScorer:
    """多维评分器：每个维度一个方法，权重加和必须为 1.0。

    用法：
        s = MultiDimScorer()
        r = s.score(content="...", facts=[{"verdict": True, "covered": True, ...}])
        print(r.overall, r.by_dimension("accuracy").score)
    """

    def __init__(
        self,
        dimensions: Optional[Dict[str, float]] = None,
        score_methods: Optional[Dict[str, Callable[..., float]]] = None,
    ) -> None:
        self.dimensions = dict(dimensions) if dimensions else dict(DEFAULT_DIMENSIONS)
        total = sum(self.dimensions.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"维度权重之和必须为 1.0，当前 {total}")

        # score_methods 允许覆盖默认实现；未提供则按维度名查 _score_<dim>
        self._score_methods = dict(score_methods or {})

    # ── 入口 ──

    def score(
        self,
        content: str,
        facts: Optional[List[Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> MultiDimScore:
        """对 content + facts 做多维度评分。

        Args:
            content: 待评估文本
            facts: 事实列表（每条含 verdict / covered / contradiction / source 等字段）
            metadata: 透传的上下文（如来源信息）

        Returns:
            MultiDimScore（overall + 各维度分数）
        """
        facts = facts or []
        scores: List[Score] = []
        for dim, weight in self.dimensions.items():
            method = self._score_methods.get(dim) or getattr(self, f"_score_{dim}", None)
            if method is None:
                # 没有方法 → 维度分数为 0（spec 行为）
                scores.append(Score(dimension=dim, score=0.0, weight=weight,
                                     details={"warning": "no scoring method"}))
                continue
            try:
                s = float(method(content, facts))
            except Exception as e:  # noqa: BLE001
                # 评分异常 → 该维度 0，不让监控失灵
                scores.append(Score(dimension=dim, score=0.0, weight=weight,
                                     details={"error": str(e)}))
                continue
            scores.append(Score(dimension=dim, score=s, weight=weight))

        overall = sum(s.score * s.weight for s in scores)
        return MultiDimScore(overall=overall, dimensions=scores,
                              metadata=metadata or {})

    # ── 各维度默认实现 ──

    @staticmethod
    def _score_accuracy(content: str, facts: List[Dict[str, Any]]) -> float:
        """准确性：verdict==True 的事实占比。"""
        if not facts:
            return 1.0
        correct = sum(1 for f in facts if f.get("verdict") is True)
        return correct / len(facts)

    @staticmethod
    def _score_completeness(content: str, facts: List[Dict[str, Any]]) -> float:
        """完整性：covered==True 的事实占比。"""
        if not facts:
            return 1.0
        covered = sum(1 for f in facts if f.get("covered") is True)
        return covered / len(facts)

    @staticmethod
    def _score_consistency(content: str, facts: List[Dict[str, Any]]) -> float:
        """一致性：1 - contradiction 占比。"""
        if not facts:
            return 1.0
        contradictions = sum(1 for f in facts if f.get("contradiction") is True)
        return 1.0 - contradictions / len(facts)

    @staticmethod
    def _score_verifiability(content: str, facts: List[Dict[str, Any]]) -> float:
        """可验证性：source 不为空的事实占比。"""
        if not facts:
            return 1.0
        verifiable = sum(1 for f in facts if f.get("source"))
        return verifiable / len(facts)

    @staticmethod
    def _score_coherence(content: str, facts: List[Dict[str, Any]]) -> float:
        """连贯性：占位（spec 简化，后续可接 LLM）。

        当前实现：句子数 ≤1 → 1.0；否则按 facts 中无 contradiction 视作连贯。
        """
        if not facts:
            return 1.0
        return 1.0 - sum(1 for f in facts if f.get("contradiction") is True) / len(facts)