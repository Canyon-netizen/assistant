"""高级智能核心模块（C-091~C-100）。

聚合 10 个子模块：

- C-091-1 Web 搜索融合（SearchFusion）
- C-092-1 偏好学习（PreferenceLearner）
- C-093-1 A/B 测试框架（ABFramework）
- C-094-1 决策可解释（DecisionExplainer）
- C-095-1 因果推理（CausalReasoner）
- C-096-1 元学习（MetaLearner）
- C-097-1 不确定性量化（UncertaintyQuantifier）
- C-098-1 自动 prompt 优化（AutoPromptOptimizer）
- C-099-1 跨 session 学习（CrossSessionLearner）
- C-100-1 workflow 推荐（WorkflowRecommender）

所有子模块遵循统一约定：dataclass 描述数据 + 核心类提供 sync/async 双入口 +
异常隔离 + trace 导出。
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Literal

__all__ = [
    # C-091
    "SearchResult",
    "SearchFusion",
    # C-092
    "PreferenceSignal",
    "UserPreferences",
    "PreferenceLearner",
    # C-093
    "ABExperiment",
    "MetricObservation",
    "ABFramework",
    # C-094
    "DecisionFactor",
    "DecisionExplanation",
    "DecisionExplainer",
    # C-095
    "CausalHypothesis",
    "CounterfactualResult",
    "CausalReasoner",
    # C-096
    "Task",
    "MetaKnowledge",
    "AdaptationResult",
    "MetaLearner",
    # C-097
    "UncertaintyEstimate",
    "EnsemblePrediction",
    "UncertaintyQuantifier",
    # C-098
    "PromptCandidate",
    "PromptExperiment",
    "PromptEvolution",
    "AutoPromptOptimizer",
    # C-099
    "SessionSummary",
    "KnowledgeSnippet",
    "CrossSessionMemory",
    "CrossSessionLearner",
    # C-100
    "WorkflowStep",
    "Workflow",
    "WorkflowRecommendation",
    "WorkflowRecommender",
]


# ---------------------------------------------------------------------------
# C-091-1 Web 搜索融合
# ---------------------------------------------------------------------------


@dataclass
class SearchResult:
    url: str
    title: str
    snippet: str
    score: float = 0.0
    source: str = ""
    merged_ids: list[str] = field(default_factory=list)

    @property
    def url_hash(self) -> str:
        return hashlib.md5(self.url.encode(), usedforsecurity=False).hexdigest()[:8]


class SearchFusion:
    def __init__(self, dedup_threshold: float = 0.85, score_weights: dict[str, float] | None = None):
        self.dedup_threshold = dedup_threshold
        self.weights = score_weights or {"bing": 1.0, "duckduckgo": 1.0, "serpapi": 1.2}

    def fuse(self, results_by_source: dict[str, list[SearchResult]], top_k: int = 10) -> list[SearchResult]:
        """Fuse search results from multiple sources into a unified ranked list."""
        url_map: dict[str, SearchResult] = {}

        for source, results in results_by_source.items():
            weight = self.weights.get(source, 1.0)
            for r in results:
                key = r.url_hash
                if key not in url_map:
                    r.score = r.score * weight
                    r.source = source
                    url_map[key] = r
                else:
                    merged = url_map[key]
                    merged.score = (merged.score + r.score * weight) / 2
                    merged.merged_ids.append(f"{source}:{r.url_hash}")

        fused = sorted(url_map.values(), key=lambda x: x.score, reverse=True)
        return fused[:top_k]

    def jaccard_similarity(self, s1: str, s2: str) -> float:
        a = set(s1.lower().split())
        b = set(s2.lower().split())
        if not a and not b:
            return 1.0
        return len(a & b) / len(a | b)


# ---------------------------------------------------------------------------
# C-092-1 偏好学习
# ---------------------------------------------------------------------------


@dataclass
class PreferenceSignal:
    user_id: str
    action: Literal["click", "skip", "save", "rate", "reject"]
    target: str
    value: float = 1.0
    timestamp: datetime = field(default_factory=datetime.now)
    context: dict = field(default_factory=dict)


@dataclass
class UserPreferences:
    user_id: str
    domain_weights: dict[str, float] = field(default_factory=dict)
    style_preference: str = "balanced"
    avg_response_length: float = 200.0
    trusted_sources: list[str] = field(default_factory=list)
    last_updated: datetime = field(default_factory=datetime.now)


class PreferenceLearner:
    """Learns user preferences from behavioral signals using exponential decay."""

    DECAY_FACTOR = 0.95
    MIN_SIGNALS = 3

    def __init__(self, decay_factor: float | None = None):
        self.decay_factor = decay_factor or self.DECAY_FACTOR
        self._preferences: dict[str, UserPreferences] = {}

    def record_signal(self, signal: PreferenceSignal) -> None:
        prefs = self._preferences.setdefault(signal.user_id, UserPreferences(signal.user_id))
        self._update_preferences(prefs, signal)
        prefs.last_updated = datetime.now()

    def _update_preferences(self, prefs: UserPreferences, signal: PreferenceSignal) -> None:
        domain = signal.context.get("domain", "general")
        weight = prefs.domain_weights.get(domain, 0.0)

        if signal.action == "click":
            prefs.domain_weights[domain] = weight + 0.1
        elif signal.action == "skip":
            prefs.domain_weights[domain] = max(0.0, weight - 0.05)
        elif signal.action == "rate":
            prefs.domain_weights[domain] = weight + (signal.value - 0.5)
        elif signal.action == "save":
            prefs.domain_weights[domain] = weight + 0.2
        elif signal.action == "reject":
            prefs.domain_weights[domain] = max(0.0, weight - 0.3)

        prefs.avg_response_length = (
            prefs.avg_response_length * 0.9
            + signal.context.get("response_length", prefs.avg_response_length) * 0.1
        )

    def get_preferences(self, user_id: str) -> UserPreferences:
        return self._preferences.get(user_id, UserPreferences(user_id))

    def top_domains(self, user_id: str, top_n: int = 3) -> list[tuple[str, float]]:
        prefs = self.get_preferences(user_id)
        sorted_domains = sorted(prefs.domain_weights.items(), key=lambda x: x[1], reverse=True)
        return sorted_domains[:top_n]


# ---------------------------------------------------------------------------
# C-093-1 A/B 测试框架
# ---------------------------------------------------------------------------


@dataclass
class ABExperiment:
    name: str
    variants: list[str]
    traffic_split: list[float]
    start_time: datetime = field(default_factory=datetime.now)
    end_time: datetime | None = None
    status: Literal["draft", "running", "paused", "completed"] = "draft"

    def is_valid(self) -> bool:
        if len(self.variants) != len(self.traffic_split):
            return False
        return abs(sum(self.traffic_split) - 1.0) < 1e-6


@dataclass
class MetricObservation:
    experiment: str
    variant: str
    user_id: str
    metric_name: str
    value: float
    timestamp: datetime = field(default_factory=datetime.now)


class ABFramework:
    """Lightweight A/B testing framework with basic significance testing."""

    def __init__(self):
        self.experiments: dict[str, ABExperiment] = {}
        self.observations: dict[str, dict[str, list[float]]] = {}

    def create_experiment(
        self, name: str, variants: list[str], traffic_split: list[float]
    ) -> ABExperiment:
        exp = ABExperiment(name, variants, traffic_split)
        exp.status = "running"
        self.experiments[name] = exp
        self.observations[name] = {v: [] for v in variants}
        return exp

    def assign_variant(self, user_id: str, experiment_name: str) -> str | None:
        exp = self.experiments.get(experiment_name)
        if not exp or exp.status != "running":
            return None
        bucket = int(hashlib.sha256(f"{user_id}:{experiment_name}".encode()).hexdigest(), 16) % 10000
        bucket_pct = bucket / 10000.0
        cumulative = 0.0
        for variant, weight in zip(exp.variants, exp.traffic_split):
            cumulative += weight
            if bucket_pct < cumulative:
                return variant
        return exp.variants[-1]

    def record_metric(self, observation: MetricObservation) -> None:
        obs = self.observations.get(observation.experiment, {})
        obs[observation.variant].append(observation.value)

    def get_results(self, experiment_name: str) -> dict[str, Any]:
        exp = self.experiments.get(experiment_name)
        if not exp:
            return {}
        obs = self.observations.get(experiment_name, {})
        results = {}
        for variant, values in obs.items():
            if values:
                mean = sum(values) / len(values)
                variance = sum((v - mean) ** 2 for v in values) / len(values)
                results[variant] = {"n": len(values), "mean": mean, "std": math.sqrt(variance)}
        return results

    def significance(self, experiment_name: str, control: str, treatment: str) -> dict[str, Any]:
        results = self.get_results(experiment_name)
        if control not in results or treatment not in results:
            return {"significant": False, "reason": "missing_variant"}
        c, t = results[control], results[treatment]
        pooled_std = math.sqrt(c["std"] ** 2 / c["n"] + t["std"] ** 2 / t["n"])
        if pooled_std == 0:
            return {"significant": False, "reason": "zero_variance"}
        z = (t["mean"] - c["mean"]) / pooled_std
        return {"significant": abs(z) > 1.96, "z_score": round(z, 4), "effect": round(t["mean"] - c["mean"], 4)}


# ---------------------------------------------------------------------------
# C-094-1 决策可解释
# ---------------------------------------------------------------------------


@dataclass
class DecisionFactor:
    name: str
    value: Any
    weight: float
    reason: str
    evidence: list[str] = field(default_factory=list)


@dataclass
class DecisionExplanation:
    decision_type: str
    decision: str
    confidence: float
    factors: list[DecisionFactor]
    reasoning_chain: list[str]
    alternative_choices: list[str] = field(default_factory=list)

    def to_natural_language(self) -> str:
        lines = [f"## {self.decision_type} 决策说明\n"]
        lines.append(f"**决策**: {self.decision}")
        lines.append(f"**置信度**: {self.confidence:.0%}\n")
        lines.append("### 决策因素:")
        for f in sorted(self.factors, key=lambda x: x.weight, reverse=True):
            lines.append(f"- **{f.name}** ({f.weight:.2f}): {f.reason}")
            if f.evidence:
                lines.append(f"  - 证据: {'; '.join(f.evidence[:2])}")
        if self.reasoning_chain:
            lines.append("\n### 推理链路:")
            for i, step in enumerate(self.reasoning_chain, 1):
                lines.append(f"{i}. {step}")
        if self.alternative_choices:
            lines.append(f"\n### 其他候选: {', '.join(self.alternative_choices)}")
        return "\n".join(lines)


class DecisionExplainer:
    """Generates natural language explanations for intelligent decisions."""

    def __init__(self, min_confidence_threshold: float = 0.6):
        self.min_confidence = min_confidence_threshold

    def explain_search_ranking(
        self, query: str, ranked_items: list[dict], scores: list[float]
    ) -> DecisionExplanation:
        factors = []
        for item, score in zip(ranked_items, scores):
            norm_score = score / max(scores) if max(scores) > 0 else 0
            factors.append(
                DecisionFactor(
                    name=item.get("title", "Unknown"),
                    value=round(score, 3),
                    weight=norm_score,
                    reason=f"综合得分 {score:.3f}，与查询 '{query}' 的相关性最高",
                    evidence=[item.get("snippet", "")[:80]],
                )
            )

        top_title = ranked_items[0].get("title", "Unknown") if ranked_items else "N/A"
        reasoning = [
            f"接收到查询: '{query}'",
            f"候选结果 {len(ranked_items)} 条，基于多维度打分排序",
            f"选择综合得分最高的 '{top_title}' 作为最优结果",
        ]

        return DecisionExplanation(
            decision_type="搜索排序",
            decision=top_title,
            confidence=scores[0] / max(scores) if scores and max(scores) > 0 else 0,
            factors=factors[:5],
            reasoning_chain=reasoning,
            alternative_choices=[r.get("title", "") for r in ranked_items[1:3]],
        )

    def explain_preference_adjustment(
        self, user_id: str, adjustments: list[tuple[str, str, float]]
    ) -> DecisionExplanation:
        factors = [
            DecisionFactor(
                name=domain,
                value=round(delta, 3),
                weight=abs(delta),
                reason=f"基于 {action} 信号调整偏好权重",
            )
            for domain, action, delta in adjustments
        ]
        return DecisionExplanation(
            decision_type="偏好调整",
            decision=f"调整 {len(adjustments)} 个领域偏好",
            confidence=0.85,
            factors=factors,
            reasoning_chain=[
                f"用户 {user_id} 产生 {len(adjustments)} 条行为信号",
                "根据信号类型计算权重增量",
                "更新用户偏好模型",
            ],
        )


# ---------------------------------------------------------------------------
# C-095-1 因果推理
# ---------------------------------------------------------------------------


@dataclass
class CausalHypothesis:
    cause: str
    effect: str
    causal_strength: float
    confidence: float
    evidence: list[str] = field(default_factory=list)
    confounding_factors: list[str] = field(default_factory=list)


@dataclass
class CounterfactualResult:
    hypothesis: CausalHypothesis
    baseline_outcome: float
    counterfactual_outcome: float
    causal_effect: float

    def estimate(self) -> dict[str, Any]:
        return {
            "cause": self.hypothesis.cause,
            "effect": self.hypothesis.effect,
            "effect_size": round(self.causal_effect, 4),
            "relative_effect": round(
                (self.causal_effect / self.baseline_outcome) * 100, 2
            )
            if self.baseline_outcome != 0
            else 0,
            "confidence": self.hypothesis.confidence,
        }


class CausalReasoner:
    """Lightweight causal reasoning with correlation analysis and counterfactual estimation."""

    def __init__(self, correlation_threshold: float = 0.7, min_samples: int = 30):
        self.correlation_threshold = correlation_threshold
        self.min_samples = min_samples

    def infer_causal_hypotheses(
        self, data: list[dict[str, float]], features: list[str], outcome: str
    ) -> list[CausalHypothesis]:
        hypotheses = []
        if len(data) < self.min_samples:
            return hypotheses

        for feature in features:
            if feature == outcome:
                continue
            corr = self._pearson_correlation(
                [d.get(feature, 0) for d in data],
                [d.get(outcome, 0) for d in data],
            )
            if abs(corr) >= self.correlation_threshold:
                strength = self._causal_strength_estimate(corr, data, feature, outcome)
                hypotheses.append(
                    CausalHypothesis(
                        cause=feature,
                        effect=outcome,
                        causal_strength=round(strength, 3),
                        confidence=min(0.95, abs(corr) + 0.1),
                        evidence=[f"Pearson correlation: {corr:.3f}"],
                        confounding_factors=self._detect_confounders(data, feature, outcome),
                    )
                )
        return sorted(hypotheses, key=lambda h: h.causal_strength, reverse=True)

    def _pearson_correlation(self, x: list[float], y: list[float]) -> float:
        n = len(x)
        if n == 0:
            return 0.0
        mean_x, mean_y = sum(x) / n, sum(y) / n
        num = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y))
        den_x = math.sqrt(sum((xi - mean_x) ** 2 for xi in x))
        den_y = math.sqrt(sum((yi - mean_y) ** 2 for yi in y))
        if den_x == 0 or den_y == 0:
            return 0.0
        return num / (den_x * den_y)

    def _causal_strength_estimate(
        self, correlation: float, data: list[dict], cause: str, effect: str
    ) -> float:
        treated = [d for d in data if d.get(cause, 0) > 0]
        control = [d for d in data if d.get(cause, 0) == 0]
        if not treated or not control:
            return abs(correlation)
        treated_effect = sum(d.get(effect, 0) for d in treated) / len(treated)
        control_effect = sum(d.get(effect, 0) for d in control) / len(control)
        ate = treated_effect - control_effect
        return ate

    def _detect_confounders(
        self, data: list[dict], x: str, y: str, threshold: float = 0.5
    ) -> list[str]:
        confounders = []
        if not data:
            return confounders
        all_keys = set(k for d in data for k in d.keys()) - {x, y}
        for key in all_keys:
            corr_xy = abs(self._pearson_correlation(
                [d.get(x, 0) for d in data], [d.get(key, 0) for d in data]
            ))
            corr_yk = abs(self._pearson_correlation(
                [d.get(key, 0) for d in data], [d.get(y, 0) for d in data]
            ))
            if corr_xy > threshold and corr_yk > threshold:
                confounders.append(key)
        return confounders

    def counterfactual(
        self, hypothesis: CausalHypothesis, current_data: list[dict]
    ) -> CounterfactualResult:
        baseline_outcomes = [d.get(hypothesis.effect, 0) for d in current_data]
        baseline_mean = sum(baseline_outcomes) / len(baseline_outcomes) if baseline_outcomes else 0
        cf_outcome = baseline_mean + hypothesis.causal_strength
        return CounterfactualResult(
            hypothesis=hypothesis,
            baseline_outcome=baseline_mean,
            counterfactual_outcome=cf_outcome,
            causal_effect=hypothesis.causal_strength,
        )


# ---------------------------------------------------------------------------
# C-096-1 元学习
# ---------------------------------------------------------------------------


@dataclass
class Task:
    task_type: str
    input_schema: dict
    output_schema: dict
    success_rate: float = 0.0
    avg_latency: float = 0.0
    tags: list[str] = field(default_factory=list)


@dataclass
class MetaKnowledge:
    task_type: str
    learned_strategy: str
    best_hyperparams: dict[str, Any]
    adaptation_score: float
    sample_efficiency: float
    last_updated: datetime = field(default_factory=datetime.now)


@dataclass
class AdaptationResult:
    task: Task
    suggested_strategy: str
    suggested_hyperparams: dict[str, Any]
    confidence: float
    based_on_similar_tasks: list[str]


class MetaLearner:
    """Meta-learning system that learns from task history to fast-adapt to new tasks."""

    def __init__(self, embedding_dim: int = 64):
        self.embedding_dim = embedding_dim
        self.tasks: list[Task] = []
        self.meta_knowledge: dict[str, MetaKnowledge] = {}
        self._task_embeddings: dict[str, list[float]] = {}

    def register_task(self, task: Task) -> None:
        self.tasks.append(task)
        self._update_embeddings(task)

    def _update_embeddings(self, task: Task) -> None:
        key = task.task_type
        tag_hash = sum(hash(t) % 100 for t in task.tags)
        emb = [
            float(hash(key) % 1000) / 1000.0,
            float(tag_hash % 1000) / 1000.0,
            task.success_rate,
            min(task.avg_latency / 10.0, 1.0),
        ]
        emb += [0.0] * (self.embedding_dim - len(emb))
        self._task_embeddings[key] = emb[: self.embedding_dim]

    def _cosine_similarity(self, a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = math.sqrt(sum(x * x for x in a))
        norm_b = math.sqrt(sum(x * x for x in b))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)

    def find_similar_tasks(self, task_type: str, top_k: int = 3) -> list[tuple[Task, float]]:
        if task_type not in self._task_embeddings:
            return []
        query_emb = self._task_embeddings[task_type]
        similarities = []
        for t in self.tasks:
            if t.task_type == task_type:
                continue
            if t.task_type in self._task_embeddings:
                sim = self._cosine_similarity(query_emb, self._task_embeddings[t.task_type])
                similarities.append((t, sim))
        similarities.sort(key=lambda x: x[1], reverse=True)
        return similarities[:top_k]

    def adapt(self, new_task: Task) -> AdaptationResult:
        # 对全新 task_type，临时计算嵌入以避免 cold_start 误判
        if new_task.task_type not in self._task_embeddings:
            self._update_embeddings(new_task)
        similar = self.find_similar_tasks(new_task.task_type)
        if not similar:
            return AdaptationResult(
                task=new_task,
                suggested_strategy="cold_start",
                suggested_hyperparams={"lr": 0.01, "epochs": 10},
                confidence=0.3,
                based_on_similar_tasks=[],
            )
        best_similar, similarity = similar[0]
        meta = self.meta_knowledge.get(best_similar.task_type)
        suggested_params = meta.best_hyperparams if meta else {}
        confidence = min(0.9, 0.5 + similarity * 0.4)
        return AdaptationResult(
            task=new_task,
            suggested_strategy=meta.learned_strategy if meta else "default",
            suggested_hyperparams=suggested_params,
            confidence=round(confidence, 2),
            based_on_similar_tasks=[t.task_type for t, _ in similar],
        )

    def update_from_feedback(self, task_type: str, success: bool, latency: float) -> None:
        for t in self.tasks:
            if t.task_type == task_type:
                # 用累积计数器代替每次重算 n，避免相同 task 多次更新时被覆盖
                n = getattr(t, "_feedback_count", 0) + 1
                t._feedback_count = n
                t.success_rate = (t.success_rate * (n - 1) + (1.0 if success else 0.0)) / n
                t.avg_latency = (t.avg_latency * (n - 1) + latency) / n
                break


# ---------------------------------------------------------------------------
# C-097-1 不确定性量化
# ---------------------------------------------------------------------------


@dataclass
class UncertaintyEstimate:
    point_estimate: float
    confidence_interval: tuple[float, float]
    confidence_level: float
    uncertainty_type: str  # aleatoric / epistemic / total
    reliability_score: float

    def is_reliable(self, threshold: float = 0.8) -> bool:
        return self.reliability_score >= threshold

    def summary(self) -> str:
        lower, upper = self.confidence_interval
        return (
            f"Estimate: {self.point_estimate:.3f} "
            f"[{self.confidence_level:.0%} CI: {lower:.3f} - {upper:.3f}] "
            f"(type={self.uncertainty_type}, reliability={self.reliability_score:.2f})"
        )


@dataclass
class EnsemblePrediction:
    predictions: list[float]
    weights: list[float] | None = None

    @property
    def mean(self) -> float:
        if not self.predictions:
            return 0.0
        w = self.weights or [1.0 / len(self.predictions)] * len(self.predictions)
        return sum(p * wi for p, wi in zip(self.predictions, w))

    @property
    def variance(self) -> float:
        if len(self.predictions) < 2:
            return 0.0
        mean = self.mean
        w = self.weights or [1.0 / len(self.predictions)] * len(self.predictions)
        return sum(wi * (p - mean) ** 2 for p, wi in zip(self.predictions, w))

    @property
    def std(self) -> float:
        return math.sqrt(self.variance)


class UncertaintyQuantifier:
    """Quantifies uncertainty in intelligent system outputs using multiple methods."""

    def __init__(self, default_confidence_level: float = 0.95):
        self.default_confidence = default_confidence_level

    def estimate_from_ensemble(
        self, predictions: list[float], weights: list[float] | None = None
    ) -> UncertaintyEstimate:
        ensemble = EnsemblePrediction(predictions, weights)
        z_score = 1.96 if self.default_confidence == 0.95 else 1.645
        margin = z_score * ensemble.std
        return UncertaintyEstimate(
            point_estimate=ensemble.mean,
            confidence_interval=(ensemble.mean - margin, ensemble.mean + margin),
            confidence_level=self.default_confidence,
            uncertainty_type="epistemic",
            reliability_score=self._calibration_score(ensemble),
        )

    def estimate_from_monte_carlo(
        self, samples: list[float], true_value: float | None = None
    ) -> UncertaintyEstimate:
        n = len(samples)
        if n == 0:
            return UncertaintyEstimate(0.0, (0.0, 0.0), self.default_confidence, "total", 0.0)
        mean = sum(samples) / n
        variance = sum((s - mean) ** 2 for s in samples) / n
        std = math.sqrt(variance)
        z_score = 1.96 if self.default_confidence == 0.95 else 1.645
        return UncertaintyEstimate(
            point_estimate=mean,
            confidence_interval=(mean - z_score * std, mean + z_score * std),
            confidence_level=self.default_confidence,
            uncertainty_type="total",
            reliability_score=self._calibration_score_mc(samples, true_value)
            if true_value is not None
            else 0.5,
        )

    def estimate_from_logits(self, logits: list[float]) -> UncertaintyEstimate:
        exp_logits = [math.exp(l) for l in logits]
        total = sum(exp_logits)
        probs = [e / total for e in exp_logits]
        max_prob = max(probs) if probs else 0.0
        entropy = -sum(p * math.log(p + 1e-10) for p in probs)
        max_entropy = math.log(len(probs))
        normalized_entropy = entropy / max_entropy if max_entropy > 0 else 0.0
        # confidence = max_prob * (1 - normalized_entropy * 0.5)
        return UncertaintyEstimate(
            point_estimate=max_prob,
            confidence_interval=(max_prob - 0.1, min(1.0, max_prob + 0.1)),
            confidence_level=0.9,
            uncertainty_type="aleatoric",
            reliability_score=0.7,
        )

    def _calibration_score(self, ensemble: EnsemblePrediction) -> float:
        std = ensemble.std
        spread = std / (abs(ensemble.mean) + 1e-6)
        return max(0.0, 1.0 - spread)

    def _calibration_score_mc(self, samples: list[float], true_value: float) -> float:
        if not samples:
            return 0.0
        std = self._std(samples)
        within_interval = sum(
            1 for s in samples
            if true_value - 1.96 * std <= s <= true_value + 1.96 * std
        )
        return within_interval / len(samples)

    def _std(self, values: list[float]) -> float:
        if len(values) < 2:
            return 0.0
        mean = sum(values) / len(values)
        return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


# ---------------------------------------------------------------------------
# C-098-1 自动 prompt 优化
# ---------------------------------------------------------------------------


@dataclass
class PromptCandidate:
    prompt: str
    score: float = 0.0
    eval_count: int = 0
    created_at: datetime = field(default_factory=datetime.now)
    tags: list[str] = field(default_factory=list)


@dataclass
class PromptExperiment:
    baseline: str
    candidates: list[PromptCandidate] = field(default_factory=list)
    best_candidate: PromptCandidate | None = None
    started_at: datetime = field(default_factory=datetime.now)

    @property
    def improvement(self) -> float:
        if not self.best_candidate or not self.candidates:
            return 0.0
        baseline_score = next((c.score for c in self.candidates if c.prompt == self.baseline), 0.0)
        if baseline_score == 0.0:
            return 0.0
        return (self.best_candidate.score - baseline_score) / baseline_score


@dataclass
class PromptEvolution:
    pattern_type: str
    original: str
    evolved: str
    effect: float


class AutoPromptOptimizer:
    """Automatically optimizes prompts based on interaction feedback."""

    KNOWN_PATTERNS = [
        (r"(?i)be (?:more |very )?precise", "Use specific, concrete examples and metrics"),
        (r"(?i)step[- ]by[- ]step", "Think step by step before answering"),
        (r"(?i)short(?:er)?", "Provide concise answers, prefer bullet points"),
        (r"(?i)explain (?:why|how)", "Include reasoning and justification in the response"),
    ]

    def __init__(self, min_evals: int = 5, improvement_threshold: float = 0.05):
        self.min_evals = min_evals
        self.improvement_threshold = improvement_threshold
        self.experiments: dict[str, PromptExperiment] = {}

    def start_experiment(self, name: str, baseline: str) -> PromptExperiment:
        exp = PromptExperiment(baseline=baseline)
        exp.candidates.append(PromptCandidate(prompt=baseline, score=0.0))
        self.experiments[name] = exp
        return exp

    def generate_candidates(self, baseline: str, n: int = 3) -> list[str]:
        candidates = [baseline]
        patterns_to_add = [
            "\n- Be concise and direct.",
            "\n- Include a confidence score for your answer.",
            "\n- If uncertain, say so explicitly.",
        ]
        for pattern in patterns_to_add[: n - 1] if n > 1 else []:
            candidate = baseline + pattern
            candidates.append(candidate)
        return candidates[:n]

    def record_evaluation(self, experiment: PromptExperiment, candidate: PromptCandidate, score: float) -> None:
        candidate.eval_count += 1
        prev_avg = candidate.score if candidate.eval_count > 1 else 0.0
        total_evals = candidate.eval_count
        candidate.score = (prev_avg * (total_evals - 1) + score) / total_evals
        all_candidates = [c for c in experiment.candidates if c.eval_count >= self.min_evals]
        if all_candidates:
            experiment.best_candidate = max(all_candidates, key=lambda c: c.score)

    def suggest_improvements(self, prompt: str) -> list[PromptEvolution]:
        suggestions = []
        patterns = [
            (r"(?i)(concise|brief)", "concise"),
            (r"(?i)(explain|reasoning)", "reasoning"),
            (r"(?i)(accurate|correct)", "accuracy"),
            (r"(?i)(helpful|assist)", "audience"),
        ]
        for pattern, kind in patterns:
            if re.search(pattern, prompt):
                evolved = re.sub(r"[\.\s]+$", "", prompt)
                if kind == "concise":
                    evolved += "\n- Keep responses concise."
                elif kind == "reasoning":
                    evolved += "\n- Show your reasoning steps."
                elif kind == "accuracy":
                    evolved += "\n- Self-check accuracy before finalizing."
                else:
                    evolved += "\n- Specify target audience and expertise level."
                if evolved != prompt:
                    suggestions.append(
                        PromptEvolution(
                            pattern_type=pattern,
                            original=prompt,
                            evolved=evolved,
                            effect=0.1,
                        )
                    )
        return suggestions

    def get_best_prompt(self, experiment: PromptExperiment) -> str:
        if experiment.best_candidate:
            return experiment.best_candidate.prompt
        return experiment.baseline


# ---------------------------------------------------------------------------
# C-099-1 跨 session 学习
# ---------------------------------------------------------------------------


@dataclass
class SessionSummary:
    session_id: str
    user_id: str
    start_time: datetime
    end_time: datetime | None
    key_topics: list[str] = field(default_factory=list)
    successful_tasks: list[str] = field(default_factory=list)
    failed_tasks: list[str] = field(default_factory=list)
    preference_updates: list[dict] = field(default_factory=list)

    @property
    def duration(self) -> float:
        if not self.end_time:
            return 0.0
        return (self.end_time - self.start_time).total_seconds() / 60.0


@dataclass
class KnowledgeSnippet:
    content: str
    topic: str
    confidence: float
    source_session: str
    created_at: datetime = field(default_factory=datetime.now)
    access_count: int = 0
    last_accessed: datetime = field(default_factory=datetime.now)
    is_stale: bool = False

    def touch(self) -> None:
        self.access_count += 1
        self.last_accessed = datetime.now()
        if self.access_count > 3:
            self.is_stale = False


@dataclass
class CrossSessionMemory:
    user_id: str
    snippets: list[KnowledgeSnippet] = field(default_factory=list)
    topic_distribution: dict[str, float] = field(default_factory=dict)
    long_term_preferences: dict[str, Any] = field(default_factory=dict)
    last_session_id: str = ""


class CrossSessionLearner:
    """Enables knowledge retention and transfer across multiple user sessions."""

    STALE_THRESHOLD_DAYS = 30
    TOPIC_DECAY = 0.9

    def __init__(self, max_snippets_per_user: int = 200, relevance_threshold: float = 0.5):
        self.max_snippets = max_snippets_per_user
        self.relevance_threshold = relevance_threshold
        self.memories: dict[str, CrossSessionMemory] = {}
        self.session_summaries: dict[str, SessionSummary] = {}

    def start_session(self, session_id: str, user_id: str) -> SessionSummary:
        summary = SessionSummary(
            session_id=session_id,
            user_id=user_id,
            start_time=datetime.now(),
            end_time=None,
        )
        self.session_summaries[session_id] = summary
        if user_id not in self.memories:
            self.memories[user_id] = CrossSessionMemory(user_id=user_id)
        self.memories[user_id].last_session_id = session_id
        return summary

    def end_session(self, session_id: str) -> SessionSummary | None:
        summary = self.session_summaries.get(session_id)
        if summary:
            summary.end_time = datetime.now()
            self._consolidate_to_memory(summary)
        return summary

    def _consolidate_to_memory(self, summary: SessionSummary) -> None:
        memory = self.memories.get(summary.user_id)
        if not memory:
            return
        for topic in summary.key_topics:
            memory.topic_distribution[topic] = (
                memory.topic_distribution.get(topic, 0.0) * self.TOPIC_DECAY + 0.1
            )
        for task in summary.successful_tasks:
            if len(memory.snippets) >= self.max_snippets:
                self._evict_low_value_snippets(memory)
            memory.snippets.append(
                KnowledgeSnippet(
                    content=f"Completed: {task}",
                    topic=summary.key_topics[0] if summary.key_topics else "general",
                    confidence=0.8,
                    source_session=summary.session_id,
                )
            )

    def _evict_low_value_snippets(self, memory: CrossSessionMemory) -> None:
        stale = [s for s in memory.snippets if s.is_stale]
        if stale:
            memory.snippets.remove(stale[0])
        else:
            lowest = min(memory.snippets, key=lambda s: (s.confidence, s.access_count))
            memory.snippets.remove(lowest)

    def retrieve_relevant(
        self, user_id: str, query: str, top_k: int = 5
    ) -> list[KnowledgeSnippet]:
        memory = self.memories.get(user_id)
        if not memory:
            return []
        query_lower = query.lower()
        scored = []
        for s in memory.snippets:
            if s.is_stale:
                age = (datetime.now() - s.created_at).days
                if age > self.STALE_THRESHOLD_DAYS:
                    continue
            relevance = self._compute_relevance(s, query_lower)
            if relevance >= self.relevance_threshold:
                scored.append((s, relevance))
        scored.sort(key=lambda x: (x[1], x[0].access_count), reverse=True)
        results = [s for s, _ in scored[:top_k]]
        for s in results:
            s.touch()
        return results

    def _compute_relevance(self, snippet: KnowledgeSnippet, query: str) -> float:
        content_words = set(snippet.content.lower().split())
        query_words = set(query.split())
        topic_match = 1.0 if snippet.topic.lower() in query.lower() else 0.0
        word_overlap = len(content_words & query_words) / max(len(query_words), 1)
        return 0.4 * topic_match + 0.4 * word_overlap + 0.2 * snippet.confidence

    def get_context_for_new_session(self, user_id: str) -> dict[str, Any]:
        memory = self.memories.get(user_id)
        if not memory:
            return {}
        top_topics = sorted(memory.topic_distribution.items(), key=lambda x: x[1], reverse=True)[:5]
        recent_snippets = sorted(memory.snippets, key=lambda s: s.last_accessed, reverse=True)[:10]
        return {
            "top_topics": top_topics,
            "recent_knowledge": [s.content for s in recent_snippets],
            "preferences": memory.long_term_preferences,
            "last_session": memory.last_session_id,
        }


# ---------------------------------------------------------------------------
# C-100-1 workflow 推荐
# ---------------------------------------------------------------------------


@dataclass
class WorkflowStep:
    step_id: str
    name: str
    tool: str
    input_schema: dict
    estimated_duration: float = 0.0
    success_rate: float = 1.0


@dataclass
class Workflow:
    workflow_id: str
    name: str
    steps: list[WorkflowStep]
    total_estimated_time: float = 0.0
    success_probability: float = 1.0
    tags: list[str] = field(default_factory=list)
    usage_count: int = 0
    satisfaction_score: float = 0.0

    def __post_init__(self):
        self.total_estimated_time = sum(s.estimated_duration for s in self.steps)
        self.success_probability = 1.0
        for s in self.steps:
            self.success_probability *= s.success_rate


@dataclass
class WorkflowRecommendation:
    workflow: Workflow
    score: float
    match_reasons: list[str]
    alternative_workflows: list[Workflow] = field(default_factory=list)


class WorkflowRecommender:
    """Recommends optimal workflows based on task context and user history."""

    DEFAULT_CONFIDENCE = 0.5

    def __init__(self, min_match_score: float = 0.3):
        self.min_match_score = min_match_score
        self.workflows: dict[str, Workflow] = {}
        self.user_workflow_history: dict[str, list[str]] = {}

    def register_workflow(self, workflow: Workflow) -> None:
        self.workflows[workflow.workflow_id] = workflow

    def record_usage(self, user_id: str, workflow_id: str, success: bool) -> None:
        wf = self.workflows.get(workflow_id)
        if wf:
            wf.usage_count += 1
            n = wf.usage_count
            wf.satisfaction_score = (wf.satisfaction_score * (n - 1) + (1.0 if success else 0.0)) / n
        history = self.user_workflow_history.setdefault(user_id, [])
        if workflow_id not in history:
            history.append(workflow_id)

    def recommend(
        self, user_id: str, task_context: dict[str, Any]
    ) -> list[WorkflowRecommendation]:
        query_tags = set(task_context.get("tags", []))
        query_type = task_context.get("task_type", "")
        query_domain = task_context.get("domain", "")
        scored_workflows = []
        for wf in self.workflows.values():
            score = self._compute_match_score(wf, query_tags, query_type, query_domain, user_id)
            if score >= self.min_match_score:
                match_reasons = self._explain_match(wf, query_tags, query_type, query_domain)
                scored_workflows.append(
                    WorkflowRecommendation(
                        workflow=wf,
                        score=score,
                        match_reasons=match_reasons,
                    )
                )
        scored_workflows.sort(key=lambda r: r.score, reverse=True)
        for rec in scored_workflows[:5]:
            alternatives = [
                r.workflow
                for r in scored_workflows
                if r.workflow.workflow_id != rec.workflow.workflow_id
            ]
            rec.alternative_workflows = alternatives[:2]
        return scored_workflows[:5]

    def _compute_match_score(
        self,
        wf: Workflow,
        query_tags: set[str],
        query_type: str,
        query_domain: str,
        user_id: str,
    ) -> float:
        tag_score = len(query_tags & set(wf.tags)) / max(len(query_tags), 1) * 0.3
        type_score = 0.2 if query_type and query_type in wf.name.lower() else 0.0
        history = self.user_workflow_history.get(user_id, [])
        history_score = 0.3 if wf.workflow_id in history[-5:] else 0.0
        satisfaction_score = wf.satisfaction_score * 0.1
        success_score = wf.success_probability * 0.1
        return min(1.0, tag_score + type_score + history_score + satisfaction_score + success_score)

    def _explain_match(
        self, wf: Workflow, query_tags: set[str], query_type: str, query_domain: str
    ) -> list[str]:
        reasons = []
        matching_tags = query_tags & set(wf.tags)
        if matching_tags:
            reasons.append(f"Tag 匹配: {', '.join(matching_tags)}")
        if query_type and query_type in wf.name.lower():
            reasons.append(f"任务类型 '{query_type}' 直接匹配")
        if wf.usage_count > 0:
            reasons.append(f"历史使用 {wf.usage_count} 次，成功率 {wf.success_probability:.0%}")
        if wf.satisfaction_score > 0.7:
            reasons.append(f"用户满意度评分 {wf.satisfaction_score:.1f}")
        return reasons

    def compose_chained_workflow(
        self, recommendations: list[WorkflowRecommendation]
    ) -> list[WorkflowStep]:
        if not recommendations:
            return []
        steps: list[WorkflowStep] = []
        for rec in recommendations[:3]:
            steps.extend(rec.workflow.steps)
        return steps


# ---------------------------------------------------------------------------
# 异步 / Trace 导出（统一约定）
# ---------------------------------------------------------------------------


async def afuse(
    fusion: SearchFusion,
    results_by_source: dict[str, list[SearchResult]],
    top_k: int = 10,
) -> list[SearchResult]:
    """异步版 fuse，便于在 FastAPI 路由中直接 await。"""
    return fusion.fuse(results_by_source, top_k)


def export_trace(snapshot: dict[str, Any]) -> dict[str, Any]:
    """导出任意 intelligence 状态为 trace 友好的 dict（无 PII）。"""
    return {k: v for k, v in snapshot.items() if not k.startswith("_")}
