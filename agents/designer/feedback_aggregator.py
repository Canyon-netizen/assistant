"""agents.designer.feedback_aggregator — 多源反馈聚合 (C-048-1)。"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional


class FeedbackSource(str, Enum):
    USER_RATING = "user_rating"          # 用户 👍/👎
    AUTO_METRIC = "auto_metric"          # 自动指标(准确率/延迟等)
    IMPLICIT = "implicit"                # 隐式反馈(停留时间/复制等)
    EXTERNAL = "external"                # 外部评测
    HUMAN_REVIEW = "human_review"        # 人类盲评


@dataclass
class FeedbackRecord:
    source: FeedbackSource
    score: float                         # 0-1 标准化分数
    weight: float = 1.0
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


@dataclass
class AggregatedFeedback:
    target: str                         # 被评的项标识(对话/答案 ID 等)
    final_score: float                  # 0-1
    confidence: float                   # 0-1(样本量)
    per_source: Dict[str, float]        # 各 source 平均分
    sample_count: int
    records: List[FeedbackRecord] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target,
            "final_score": self.final_score,
            "confidence": self.confidence,
            "per_source": self.per_source,
            "sample_count": self.sample_count,
        }


class FeedbackAggregator:
    """多源反馈聚合器。

    用法:
        agg = FeedbackAggregator()
        agg.add(record1)
        agg.add(record2)
        result = agg.aggregate(target="answer-123")
    """

    def __init__(self) -> None:
        self._records: Dict[str, List[FeedbackRecord]] = defaultdict(list)

    def add(self, target: str, record: FeedbackRecord) -> None:
        if not 0.0 <= record.score <= 1.0:
            raise ValueError(f"score must be in [0, 1], got {record.score}")
        self._records[target].append(record)

    def add_batch(self, target: str, records: List[FeedbackRecord]) -> None:
        for r in records:
            self.add(target, r)

    def get_records(self, target: str) -> List[FeedbackRecord]:
        return list(self._records.get(target, []))

    def aggregate(self, target: str) -> AggregatedFeedback:
        records = self._records.get(target, [])
        if not records:
            return AggregatedFeedback(
                target=target, final_score=0.0, confidence=0.0,
                per_source={}, sample_count=0,
            )
        # 按 source 分组,组内求加权平均
        source_scores: Dict[FeedbackSource, List[tuple]] = defaultdict(list)
        for r in records:
            source_scores[r.source].append((r.score, r.weight))
        per_source = {}
        for src, items in source_scores.items():
            total = sum(w for _, w in items)
            per_source[src.value] = (
                sum(s * w for s, w in items) / total if total > 0 else 0.0
            )
        # 全局加权平均
        all_total = sum(r.weight for r in records)
        final = (
            sum(r.score * r.weight for r in records) / all_total
            if all_total > 0 else 0.0
        )
        # 置信度 = sigmoid(样本数 - 5)/2 (0-1)
        confidence = min(1.0, len(records) / 10.0)
        return AggregatedFeedback(
            target=target,
            final_score=final,
            confidence=confidence,
            per_source=per_source,
            sample_count=len(records),
            records=list(records),
        )

    def clear(self, target: Optional[str] = None) -> None:
        if target:
            self._records.pop(target, None)
        else:
            self._records.clear()

    def list_targets(self) -> List[str]:
        return list(self._records.keys())