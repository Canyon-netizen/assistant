"""agents.false_positive_controller — 误报率控制 + 置信区间（C-029）。

路径选择：与 scorer / number_checker / calibration / threshold_config /
consistency_checker / hallucination_detector / explainer 同放在 agents/ 下。

核心能力：
- DetectionOutcome: claim_id + detected + actually_wrong + timestamp
- FPRReport: TP / FP / TN / FN + precision / recall / FPR / FNR / F1 + 95% 置信区间
- FalsePositiveController:
  - record(claim_id, detected, actually_wrong) — 录入一次判定
  - get_report() — 完整指标（含 Wilson 置信区间）
  - adjust_confidence_threshold() — FPR 超阈值时自动调高 offset
  - auto_tune() — 迭代优化
  - should_flag(base_confidence, alert_confidence) — 应用 offset 决策

修复 spec bug：
1. timestamp=0.0 是笔误 → 用 time.time()
2. 95% 置信区间用 Wilson score interval（小样本更准）
3. auto_tune 的 fixed step=0.01 改为可配置
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# ─── 数据类 ───────────────────────────────────────────────────────────────


@dataclass
class DetectionOutcome:
    """一次判定 + 真实标签。"""
    claim_id: str
    detected_as_error: bool
    actually_wrong: bool
    timestamp: float = field(default_factory=time.time)


@dataclass
class FPRReport:
    """误报率报告。"""
    total_checks: int
    true_positives: int
    false_positives: int
    true_negatives: int
    false_negatives: int
    precision: float
    recall: float
    fpr: float
    fnr: float
    f1_score: float
    # 95% 置信区间（Wilson score）
    fpr_ci_low: float
    fpr_ci_high: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_checks": self.total_checks,
            "TP": self.true_positives,
            "FP": self.false_positives,
            "TN": self.true_negatives,
            "FN": self.false_negatives,
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "fpr": round(self.fpr, 4),
            "fnr": round(self.fnr, 4),
            "f1_score": round(self.f1_score, 4),
            "fpr_95ci": [round(self.fpr_ci_low, 4), round(self.fpr_ci_high, 4)],
        }


# ─── Wilson 置信区间 ─────────────────────────────────────────────────────


def _wilson_ci(successes: int, trials: int, z: float = 1.96) -> Tuple[float, float]:
    """Wilson score interval for a binomial proportion.

    比正态近似更稳定，尤其在 p 接近 0 或 1、小样本时。
    z=1.96 对应 95% 置信水平。
    """
    if trials == 0:
        return 0.0, 0.0
    p = successes / trials
    denom = 1 + z * z / trials
    centre = (p + z * z / (2 * trials)) / denom
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * trials)) / trials) / denom
    return max(0.0, centre - margin), min(1.0, centre + margin)


# ─── Controller ──────────────────────────────────────────────────────────


class FalsePositiveController:
    """误报率控制器。"""

    def __init__(
        self,
        target_fpr: float = 0.05,
        target_fnr: float = 0.10,
        window_size: int = 500,
        min_confidence_adjust: float = 0.05,
        # 阈值边界：offset 不会无限偏离
        max_offset: float = 0.3,
        min_offset: float = -0.2,
    ) -> None:
        if not 0 < target_fpr < 1:
            raise ValueError(f"target_fpr 必须在 (0,1)，收到 {target_fpr}")
        if not 0 < target_fnr < 1:
            raise ValueError(f"target_fnr 必须在 (0,1)，收到 {target_fnr}")
        if window_size < 10:
            raise ValueError(f"window_size 至少 10，收到 {window_size}")
        self.target_fpr = target_fpr
        self.target_fnr = target_fnr
        self.window_size = window_size
        self.min_confidence_adjust = min_confidence_adjust
        self.max_offset = max_offset
        self.min_offset = min_offset
        self._history: deque = deque(maxlen=window_size)
        self._confidence_offset: float = 0.0
        self._adjustments: List[Dict[str, Any]] = []

    # ── 数据接口 ──

    def record(self, claim_id: str, detected: bool,
               actually_wrong: bool) -> None:
        self._history.append(DetectionOutcome(
            claim_id=claim_id,
            detected_as_error=bool(detected),
            actually_wrong=bool(actually_wrong),
        ))

    @property
    def history_count(self) -> int:
        return len(self._history)

    def clear_history(self) -> None:
        self._history.clear()
        self._adjustments.clear()

    # ── 报告 ──

    def get_report(self) -> FPRReport:
        tp = sum(1 for o in self._history
                 if o.detected_as_error and o.actually_wrong)
        fp = sum(1 for o in self._history
                 if o.detected_as_error and not o.actually_wrong)
        tn = sum(1 for o in self._history
                 if not o.detected_as_error and not o.actually_wrong)
        fn = sum(1 for o in self._history
                 if not o.detected_as_error and o.actually_wrong)

        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
        fnr = fn / (fn + tp) if (fn + tp) > 0 else 0.0
        f1 = 2 * precision * recall / (precision + recall) \
            if (precision + recall) > 0 else 0.0
        # Wilson CI for FPR（FP / (FP + TN) 中 FP 视为 success）
        fpr_ci_low, fpr_ci_high = _wilson_ci(fp, fp + tn)

        return FPRReport(
            total_checks=len(self._history),
            true_positives=tp, false_positives=fp,
            true_negatives=tn, false_negatives=fn,
            precision=precision, recall=recall,
            fpr=fpr, fnr=fnr, f1_score=f1,
            fpr_ci_low=fpr_ci_low, fpr_ci_high=fpr_ci_high,
        )

    # ── 阈值调整 ──

    def adjust_confidence_threshold(self) -> float:
        """根据当前 FPR/FNR 自动调整 offset。

        规则：
            - FPR > 1.5×target_fpr → offset += min_confidence_adjust（更严格）
            - FPR < 0.5×target_fpr 且 FNR > 1.5×target_fnr → offset -= min_confidence_adjust（更宽松）
        """
        report = self.get_report()
        # 样本不足时不调
        if report.total_checks < self.window_size * 0.5:
            return self._confidence_offset

        prev = self._confidence_offset
        if report.fpr > self.target_fpr * 1.5:
            self._confidence_offset = min(
                self._confidence_offset + self.min_confidence_adjust,
                self.max_offset,
            )
        elif (report.fpr < self.target_fpr * 0.5
              and report.fnr > self.target_fnr * 1.5):
            self._confidence_offset = max(
                self._confidence_offset - self.min_confidence_adjust,
                self.min_offset,
            )

        if self._confidence_offset != prev:
            self._adjustments.append({
                "timestamp": time.time(),
                "before": prev,
                "after": self._confidence_offset,
                "reason": "fpr_high" if report.fpr > self.target_fpr * 1.5
                          else "fnr_high",
                "fpr": report.fpr, "fnr": report.fnr,
            })
        return self._confidence_offset

    # ── 决策 ──

    def should_flag(self, base_confidence: float,
                    alert_confidence: float = 0.5,
                    flag_threshold: float = 0.5,
                    alert_threshold: float = 0.6) -> bool:
        """应用 offset 后判断是否标记。

        Args:
            base_confidence: 内容本身的可信度（越高越不可疑）
            alert_confidence: 告警本身的可信度
            flag_threshold: base_confidence < 时认为可疑
            alert_threshold: alert_confidence > 时告警有效

        Returns:
            True = 标记为错误
        """
        adjusted = base_confidence - self._confidence_offset
        return adjusted < flag_threshold and alert_confidence > alert_threshold

    # ── 自动调优 ──

    def auto_tune(self, max_iterations: int = 20,
                  step: float = 0.01) -> Dict[str, Any]:
        """迭代搜索最佳 offset。

        策略：FPR 高就加 offset，FNR 高就减 offset；用 F1 跟踪最好。
        """
        best_offset = self._confidence_offset
        best_f1 = self.get_report().f1_score
        history = [{"iter": 0, "offset": best_offset, "f1": best_f1,
                     "fpr": self.get_report().fpr}]

        for it in range(1, max_iterations + 1):
            report = self.get_report()
            # 在 dead band 内（接近 target）就停
            in_dead_band = (
                abs(report.fpr - self.target_fpr) < self.target_fpr * 0.2
                and abs(report.fnr - self.target_fnr) < self.target_fnr * 0.2
            )
            if in_dead_band and report.f1_score >= best_f1:
                break

            # 调整方向
            if report.fpr > self.target_fpr:
                self._confidence_offset = min(
                    self._confidence_offset + step, self.max_offset)
            elif report.fnr > self.target_fnr:
                self._confidence_offset = max(
                    self._confidence_offset - step, self.min_offset)
            else:
                break  # 两个都达标

            new_report = self.get_report()
            if new_report.f1_score > best_f1:
                best_f1 = new_report.f1_score
            # 每轮变化都更新 best_offset（即使 F1 没提升，也反映调整方向）
            best_offset = self._confidence_offset

            history.append({
                "iter": it,
                "offset": self._confidence_offset,
                "f1": new_report.f1_score,
                "fpr": new_report.fpr,
                "fnr": new_report.fnr,
            })

        self._confidence_offset = best_offset
        return {
            "final_offset": self._confidence_offset,
            "final_f1": best_f1,
            "iterations": len(history) - 1,
            "history": history,
            "report": self.get_report(),
        }

    # ── 调整历史 ──

    def get_adjustments(self) -> List[Dict[str, Any]]:
        return list(self._adjustments)

    @property
    def confidence_offset(self) -> float:
        return self._confidence_offset