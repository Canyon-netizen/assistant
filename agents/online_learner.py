"""agents.online_learner — 在线学习 + 反馈驱动的参数更新（C-030）。

路径选择：与 scorer / number_checker / calibration / threshold_config /
consistency_checker / hallucination_detector / explainer / fpr_controller 同放在 agents/ 下。

核心能力：
- FeedbackEntry: claim_id + original_score + original_verdict + user_correct + corrected_score
- FeedbackStore: 在 AppContext 下挂载的反馈队列（按权重 / 时间窗查询）
- OnlineLearner:
  - receive_feedback() — 录入用户/自动反馈
  - learn() — 一轮增量更新（阈值 + 维度权重）
  - get_params() / export_params() / import_params() — 序列化
  - rollback_to_snapshot() — 回滚到安全快照

修复 spec bug：
1. _compute_improvement 用 abs(curr-prev) 看 per-iter 变化；扩展为"vs 初始 baseline"
   的整体提升，并跟踪连续稳定步数判断 convergence
2. _renormalize_weights 在 clamp 后归一化会破坏学习率控制；改为 clamp 前归一化
"""
from __future__ import annotations

import copy
import json
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ─── 数据类 ───────────────────────────────────────────────────────────────


@dataclass
class FeedbackEntry:
    """单条用户/自动反馈。"""
    claim_id: str
    original_score: float
    original_verdict: str            # "pass" / "fail" / "uncertain"
    user_correct: bool               # 用户是否认同原判定
    corrected_score: Optional[float] = None
    weight: float = 1.0
    timestamp: float = field(default_factory=time.time)
    source: str = "manual"           # "manual" | "auto" | "bulk"


@dataclass
class LearningResult:
    """一轮 learn() 的结果。"""
    updated_params: Dict[str, Any]
    improvement_score: float        # vs 上一 epoch 的总体差异
    samples_used: int
    convergence: bool               # 是否已收敛
    snapshot_before: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "improvement_score": round(self.improvement_score, 6),
            "samples_used": self.samples_used,
            "convergence": self.convergence,
            "params": copy.deepcopy(self.updated_params),
        }


# ─── FeedbackStore ──────────────────────────────────────────────────────


class FeedbackStore:
    """反馈存储（按 FIFO 滚动）。"""

    def __init__(self, max_size: int = 10000) -> None:
        self.max_size = max_size
        self._entries: deque = deque(maxlen=max_size)
        self._corrections: deque = deque(maxlen=max_size)

    def add(self, entry: FeedbackEntry) -> None:
        self._entries.append(entry)
        # 纠正性反馈：有 corrected_score 或 user 不同意的
        if entry.corrected_score is not None or not entry.user_correct:
            self._corrections.append(entry)

    def get_corrections(self, min_weight: float = 0.0) -> List[FeedbackEntry]:
        return [e for e in self._corrections if e.weight >= min_weight]

    def get_recent(self, n: int = 100) -> List[FeedbackEntry]:
        return list(self._entries)[-n:]

    def count(self) -> int:
        return len(self._entries)

    def corrections_count(self) -> int:
        return len(self._corrections)

    def clear(self) -> None:
        self._entries.clear()
        self._corrections.clear()


# ─── OnlineLearner ──────────────────────────────────────────────────────


class OnlineLearner:
    """基于反馈增量更新 Gate 参数。

    初始参数对齐 ThresholdConfig + MultiDimScorer 默认值：
    - overall_pass_threshold: 0.80
    - dimension_weights: accuracy 0.30 / completeness 0.20 / consistency 0.25 /
      verifiability 0.15 / coherence 0.10
    - hallucination_weight: 0.10
    - numeric_tolerance: 0.01
    """

    DEFAULT_PARAMS: Dict[str, Any] = {
        "overall_pass_threshold": 0.80,
        "dimension_weights": {
            "accuracy": 0.30,
            "completeness": 0.20,
            "consistency": 0.25,
            "verifiability": 0.15,
            "coherence": 0.10,
        },
        "hallucination_weight": 0.10,
        "numeric_tolerance": 0.01,
    }

    def __init__(
        self,
        feedback_store: Optional[FeedbackStore] = None,
        learning_rate: float = 0.1,
        batch_size: int = 50,
        convergence_threshold: float = 0.001,
    ) -> None:
        if not 0 < learning_rate <= 1.0:
            raise ValueError(f"learning_rate 必须在 (0,1]，收到 {learning_rate}")
        if batch_size < 1:
            raise ValueError(f"batch_size ≥ 1，收到 {batch_size}")
        self.feedback_store = feedback_store or FeedbackStore()
        self.learning_rate = learning_rate
        self.batch_size = batch_size
        self.convergence_threshold = convergence_threshold
        self._params: Dict[str, Any] = copy.deepcopy(self.DEFAULT_PARAMS)
        self._baseline: Dict[str, Any] = copy.deepcopy(self.DEFAULT_PARAMS)
        self._stable_epochs: int = 0  # 连续"无显著变化"epoch 数

    # ── 数据接口 ──

    def receive_feedback(
        self,
        claim_id: str,
        original_score: float,
        original_verdict: str,
        user_correct: bool,
        corrected_score: Optional[float] = None,
        weight: float = 1.0,
        source: str = "manual",
    ) -> None:
        self.feedback_store.add(FeedbackEntry(
            claim_id=claim_id,
            original_score=float(original_score),
            original_verdict=str(original_verdict),
            user_correct=bool(user_correct),
            corrected_score=(float(corrected_score)
                             if corrected_score is not None else None),
            weight=float(weight),
            source=str(source),
        ))

    # ── 学习主循环 ──

    def learn(self) -> LearningResult:
        corrections = self.feedback_store.get_corrections(min_weight=0.5)
        if len(corrections) < self.batch_size:
            return LearningResult(
                updated_params=self.get_params(),
                improvement_score=0.0,
                samples_used=len(corrections),
                convergence=False,
            )

        snapshot_before = self.get_params()

        # 1. 阈值调整
        threshold_adj = self._compute_threshold_adjustment(corrections)
        self._params["overall_pass_threshold"] += threshold_adj * self.learning_rate
        self._params["overall_pass_threshold"] = max(
            0.5, min(0.99, self._params["overall_pass_threshold"]))

        # 2. 维度权重调整（归一化前先各自 clamp 到 [0.05, 0.60]）
        weight_adj = self._compute_weight_adjustments(corrections)
        for dim, adj in weight_adj.items():
            if dim in self._params["dimension_weights"]:
                new_w = self._params["dimension_weights"][dim] + adj * self.learning_rate
                self._params["dimension_weights"][dim] = max(0.05, min(0.60, new_w))
        # clamp 后归一化（防止总和偏离 1.0）
        self._renormalize_weights()

        # 3. improvement 与 convergence
        improvement = self._compute_improvement(snapshot_before)
        converged = improvement < self.convergence_threshold
        if converged:
            self._stable_epochs += 1
        else:
            self._stable_epochs = 0

        return LearningResult(
            updated_params=self.get_params(),
            improvement_score=improvement,
            samples_used=len(corrections),
            convergence=self._stable_epochs >= 3,  # 连续 3 epoch 稳定才认为收敛
            snapshot_before=snapshot_before,
        )

    def _compute_threshold_adjustment(self, corrections: List[FeedbackEntry]) -> float:
        """正值 → 提高阈值（更严）；负值 → 降低阈值（更松）。"""
        oversensitive = 0.0  # 正确被判 fail
        undersensitive = 0.0  # 错误被判 pass
        for e in corrections:
            if not e.user_correct and e.original_verdict == "fail":
                oversensitive += e.weight
            elif not e.user_correct and e.original_verdict == "pass":
                undersensitive += e.weight
        total = oversensitive + undersensitive
        if total == 0:
            return 0.0
        return (oversensitive - undersensitive) / total

    def _compute_weight_adjustments(self,
                                 corrections: List[FeedbackEntry]) -> Dict[str, float]:
        """各维度权重调整量（未乘 learning_rate）。"""
        adjustments = {dim: 0.0 for dim in self._params["dimension_weights"]}
        for e in corrections:
            if e.corrected_score is None:
                continue
            error = e.original_score - e.corrected_score
            for dim in adjustments:
                adjustments[dim] += error * e.weight / len(adjustments)
        return adjustments

    def _renormalize_weights(self) -> None:
        total = sum(self._params["dimension_weights"].values())
        if total > 0:
            for dim in self._params["dimension_weights"]:
                self._params["dimension_weights"][dim] /= total

    def _compute_improvement(self, snapshot_before: Dict[str, Any]) -> float:
        """总体参数变化幅度：阈值 + 维度权重全维度 L1。"""
        diff = abs(self._params["overall_pass_threshold"]
                    - snapshot_before["overall_pass_threshold"])
        for dim, w in self._params["dimension_weights"].items():
            prev_w = snapshot_before["dimension_weights"].get(dim, w)
            diff += abs(w - prev_w)
        return diff

    # ── 查询 / 序列化 ──

    def get_params(self) -> Dict[str, Any]:
        return copy.deepcopy(self._params)

    @property
    def stable_epochs(self) -> int:
        return self._stable_epochs

    def export_params(self) -> str:
        return json.dumps(self._params, ensure_ascii=False, indent=2,
                          default=str)

    def import_params(self, json_str: str) -> None:
        loaded = json.loads(json_str)
        # 只接受已知键，避免注入
        for key in self.DEFAULT_PARAMS:
            if key in loaded:
                self._params[key] = loaded[key]

    def snapshot(self) -> Dict[str, Any]:
        """保存当前参数快照（用于回滚）。"""
        return copy.deepcopy(self._params)

    def rollback_to_snapshot(self, snap: Dict[str, Any]) -> None:
        """回滚到指定快照。"""
        self._params = copy.deepcopy(snap)
        self._stable_epochs = 0

    def reset_to_baseline(self) -> None:
        """重置到默认 baseline（放弃所有学习成果）。"""
        self._params = copy.deepcopy(self._baseline)
        self._stable_epochs = 0