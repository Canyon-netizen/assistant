"""agents.designer.confidence — Confidence calibration (C-043-1)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class CalibrationRecord:
    predicted_confidence: float
    actual_correct: bool


@dataclass
class CalibrationStats:
    total: int
    correct: int
    accuracy: float
    avg_confidence: float
    expected_calibration_error: float
    reliability_bins: List[Dict[str, float]] = field(default_factory=list)


class ConfidenceCalibrator:
    """模型置信度校准(温度缩放 / Platt scaling)。"""

    def __init__(self) -> None:
        self._records: List[CalibrationRecord] = []
        self._temperature: float = 1.0

    def record(self, predicted_confidence: float, actual_correct: bool) -> None:
        if not 0.0 <= predicted_confidence <= 1.0:
            raise ValueError("confidence must be in [0, 1]")
        self._records.append(CalibrationRecord(predicted_confidence, actual_correct))

    def calibrate_temperature(self) -> float:
        """用温度缩放校准(返回最优温度)。"""
        if not self._records:
            return 1.0
        best_t, best_ece = 1.0, float("inf")
        for t in [0.5, 0.7, 0.8, 0.9, 1.0, 1.1, 1.3, 1.5, 2.0]:
            self._temperature = t
            ece = self.expected_calibration_error()
            if ece < best_ece:
                best_ece = ece
                best_t = t
        self._temperature = best_t
        return best_t

    def apply_calibration(self, raw_confidence: float) -> float:
        """温度缩放后置信度。"""
        if raw_confidence in (0.0, 1.0):
            return raw_confidence
        logit = math.log(raw_confidence / (1 - raw_confidence))
        scaled = logit / self._temperature
        return 1.0 / (1.0 + math.exp(-scaled))

    def expected_calibration_error(self) -> float:
        """Expected Calibration Error(分 10 桶)。"""
        if not self._records:
            return 0.0
        bins: Dict[int, List[CalibrationRecord]] = {i: [] for i in range(10)}
        for r in self._records:
            bin_idx = min(9, int(r.predicted_confidence * 10))
            bins[bin_idx].append(r)
        ece = 0.0
        n = len(self._records)
        for i, recs in bins.items():
            if not recs:
                continue
            avg_conf = sum(r.predicted_confidence for r in recs) / len(recs)
            accuracy = sum(1 for r in recs if r.actual_correct) / len(recs)
            ece += (len(recs) / n) * abs(avg_conf - accuracy)
        return ece

    def get_stats(self) -> CalibrationStats:
        total = len(self._records)
        correct = sum(1 for r in self._records if r.actual_correct)
        accuracy = correct / total if total > 0 else 0.0
        avg_conf = (
            sum(r.predicted_confidence for r in self._records) / total
            if total > 0 else 0.0
        )
        ece = self.expected_calibration_error()
        # 分桶可靠性
        bins = {i: [] for i in range(10)}
        for r in self._records:
            bins[min(9, int(r.predicted_confidence * 10))].append(r)
        reliability = [
            {
                "bin_low": i / 10,
                "bin_high": (i + 1) / 10,
                "count": len(recs),
                "avg_confidence": sum(r.predicted_confidence for r in recs) / len(recs) if recs else 0,
                "accuracy": sum(1 for r in recs if r.actual_correct) / len(recs) if recs else 0,
            }
            for i, recs in bins.items()
        ]
        return CalibrationStats(
            total=total, correct=correct, accuracy=accuracy,
            avg_confidence=avg_conf, expected_calibration_error=ece,
            reliability_bins=reliability,
        )

    def reset(self) -> None:
        self._records.clear()
        self._temperature = 1.0

    def get_temperature(self) -> float:
        return self._temperature