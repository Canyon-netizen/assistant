"""agents.fact_check_extras — C3 事实核查补充模块 (C-022/024/025/027/028/029/030)。

7 个紧凑模块涵盖 C3 剩余 7 个 commit。
"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple


# ────────────────────────── C-022 引用图谱 ──────────────────────────


@dataclass
class CitationNode:
    paper_id: str
    title: str = ""
    citations: Set[str] = field(default_factory=set)  # 引用的 paper_id


@dataclass
class CitationGraph:
    """论文引用图谱,支持构建、查询、遍历。"""

    nodes: Dict[str, CitationNode] = field(default_factory=dict)
    edges: List[Tuple[str, str]] = field(default_factory=list)

    def add_paper(self, paper_id: str, title: str = "") -> None:
        if paper_id not in self.nodes:
            self.nodes[paper_id] = CitationNode(paper_id=paper_id, title=title)

    def add_citation(self, source: str, target: str) -> None:
        self.add_paper(source)
        self.add_paper(target)
        self.nodes[source].citations.add(target)
        self.edges.append((source, target))

    def get_cited_by(self, paper_id: str) -> List[str]:
        """被哪些论文引用。"""
        return [s for s, t in self.edges if t == paper_id]

    def get_cites(self, paper_id: str) -> List[str]:
        """引用了哪些论文。"""
        return list(self.nodes.get(paper_id, CitationNode(paper_id="")).citations)

    def get_impact(self, paper_id: str) -> int:
        """影响力:被引次数。"""
        return len(self.get_cited_by(paper_id))

    def find_path(self, src: str, dst: str, max_depth: int = 5) -> Optional[List[str]]:
        """BFS 找最短引用路径。"""
        if src not in self.nodes or dst not in self.nodes:
            return None
        if src == dst:
            return [src]
        visited = {src}
        queue: List[Tuple[str, List[str]]] = [(src, [src])]
        while queue:
            cur, path = queue.pop(0)
            if len(path) > max_depth + 1:
                continue
            for nxt in self.get_cites(cur):
                if nxt in visited:
                    continue
                new_path = path + [nxt]
                if nxt == dst:
                    return new_path
                visited.add(nxt)
                queue.append((nxt, new_path))
        return None


# ────────────────────────── C-024 跨文档一致性 ──────────────────────────


@dataclass
class ConsistencyReport:
    is_consistent: bool
    conflicts: List[Dict[str, Any]] = field(default_factory=list)
    confidence: float = 1.0


class CrossDocConsistency:
    """检测多个文档中的同一事实是否一致。"""

    def check(self, claims: List[Tuple[str, str, Any]]) -> ConsistencyReport:
        """claims: [(doc_id, key, value), ...]"""
        by_key: Dict[str, List[Tuple[str, Any]]] = defaultdict(list)
        for doc_id, key, value in claims:
            by_key[key].append((doc_id, value))

        conflicts: List[Dict[str, Any]] = []
        for key, items in by_key.items():
            if len(items) < 2:
                continue
            values = {v for _, v in items}
            if len(values) > 1:
                conflicts.append({
                    "key": key,
                    "documents": [(d, v) for d, v in items],
                })
        confidence = max(0.0, 1.0 - 0.2 * len(conflicts))
        return ConsistencyReport(
            is_consistent=len(conflicts) == 0,
            conflicts=conflicts,
            confidence=confidence,
        )


# ────────────────────────── C-025 反幻觉 ──────────────────────────


class AntiHallucination:
    """检测输出中可能的幻觉(无来源的数字/人名/事实)。"""

    HALLUCINATION_PATTERNS = [
        r"\d{4} 年",            # 年份
        r"\d+\.\d+%",           # 百分比
        r"根据.*研究",            # 模糊引用
        r"研究表明",
    ]

    def __init__(self) -> None:
        import re
        self._patterns = [re.compile(p) for p in self.HALLUCINATION_PATTERNS]

    def detect(self, text: str, sources: List[str]) -> List[Dict[str, Any]]:
        """返回 text 中可能幻觉的片段(无来源支持)。"""
        flagged: List[Dict[str, Any]] = []
        for pattern in self._patterns:
            for m in pattern.finditer(text):
                snippet = m.group(0)
                # 检查是否有来源支持
                supported = any(snippet in src for src in sources)
                if not supported:
                    flagged.append({
                        "snippet": snippet,
                        "pattern": pattern.pattern,
                        "supported": False,
                    })
        return flagged


# ────────────────────────── C-027 可解释性 ──────────────────────────


@dataclass
class Explanation:
    decision: str
    factors: List[Dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision,
            "factors": list(self.factors),
            "confidence": self.confidence,
        }


class ExplainabilityEngine:
    """为决策生成解释(基于各因素权重)。"""

    def explain(self, factors: List[Tuple[str, float, float]]) -> Explanation:
        """factors: [(name, weight, score), ...] score ∈ [0,1]"""
        total_weight = sum(w for _, w, _ in factors) or 1.0
        weighted_score = sum(w * s for _, w, s in factors) / total_weight
        # 排序因素
        sorted_factors = sorted(factors, key=lambda f: f[1] * f[2], reverse=True)
        return Explanation(
            decision="accept" if weighted_score >= 0.5 else "reject",
            factors=[
                {"name": n, "weight": w, "score": s, "contribution": w * s / total_weight}
                for n, w, s in sorted_factors
            ],
            confidence=weighted_score,
        )


# ────────────────────────── C-028 用户阈值 ──────────────────────────


@dataclass
class ThresholdPolicy:
    min_confidence: float = 0.7
    on_below: str = "warn"            # warn / block / fallback

    def check(self, confidence: float) -> Tuple[bool, str]:
        if confidence >= self.min_confidence:
            return True, "ok"
        return False, self.on_below


# ────────────────────────── C-029 误报率 ──────────────────────────


@dataclass
class ConfusionMatrix:
    true_positive: int = 0
    false_positive: int = 0
    true_negative: int = 0
    false_negative: int = 0

    def precision(self) -> float:
        denom = self.true_positive + self.false_positive
        return self.true_positive / denom if denom > 0 else 0.0

    def recall(self) -> float:
        denom = self.true_positive + self.false_negative
        return self.true_positive / denom if denom > 0 else 0.0

    def fpr(self) -> float:
        denom = self.false_positive + self.true_negative
        return self.false_positive / denom if denom > 0 else 0.0

    def f1(self) -> float:
        p, r = self.precision(), self.recall()
        return 2 * p * r / (p + r) if (p + r) > 0 else 0.0


# ────────────────────────── C-030 在线学习 ──────────────────────────


@dataclass
class FeedbackSample:
    query: str
    prediction: float
    actual: float
    timestamp: float = field(default_factory=time.time)


class OnlineLearner:
    """在线学习:基于反馈更新模型参数(简化:维护近期样本 + 平均值)。"""

    def __init__(self, window_size: int = 100) -> None:
        if window_size < 1:
            raise ValueError("window_size must be >= 1")
        self.window_size = window_size
        self.samples: List[FeedbackSample] = []
        self._bias: float = 0.0  # 偏置项

    def add(self, sample: FeedbackSample) -> None:
        self.samples.append(sample)
        if len(self.samples) > self.window_size:
            self.samples = self.samples[-self.window_size:]
        # 增量更新偏置
        error = sample.actual - sample.prediction
        self._bias += 0.05 * error  # 学习率 0.05

    def predict(self, raw_score: float) -> float:
        """应用偏置修正后的预测。"""
        return max(0.0, min(1.0, raw_score + self._bias))

    def get_bias(self) -> float:
        return self._bias

    def get_recent_avg_error(self) -> float:
        if not self.samples:
            return 0.0
        errors = [s.actual - s.prediction for s in self.samples[-self.window_size:]]
        return sum(errors) / len(errors)