"""agents.calibration — 置信度校准（C-026）。

路径选择：与 scorer / number_checker 同放在 agents/ 下。

核心能力：
- PredictionRecord：声称置信度 + 实际正误
- CalibrationBucket：分桶统计（count / correct / 区间中点 / 观测准确率）
- CalibrationEngine：
  - record() — 追加一条预测
  - calibrate() — 声称置信度 → 校准后分数（identity fallback 当样本不足）
  - expected_calibration_error() — ECE 指标
  - get_bucket_stats() — 校准曲线分析
  - reset() — 清空

校准方法：histogram binning + isotonic 累积均值（单调性靠按 claimed 排序 + 累积平均保证）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional


# ─── 数据类 ───────────────────────────────────────────────────────────────


@dataclass
class PredictionRecord:
    """一条预测的声称置信度 + 实际正误。"""
    claimed_confidence: float
    actual_correct: bool


@dataclass
class CalibrationBucket:
    """一个置信度桶的统计。"""
    bin_min: float
    bin_max: float
    count: int = 0
    correct: int = 0

    @property
    def bin_confidence(self) -> float:
        return (self.bin_min + self.bin_max) / 2.0

    @property
    def observed_accuracy(self) -> float:
        return self.correct / self.count if self.count > 0 else 0.0


# ─── 引擎 ─────────────────────────────────────────────────────────────────


class CalibrationEngine:
    """置信度校准引擎。样本数 < min_samples 时直接返回原置信度。"""

    def __init__(self, n_bins: int = 10, min_samples: int = 10) -> None:
        if n_bins < 1:
            raise ValueError(f"n_bins 必须 ≥ 1，收到 {n_bins}")
        if min_samples < 1:
            raise ValueError(f"min_samples 必须 ≥ 1，收到 {min_samples}")
        self.n_bins = n_bins
        self.min_samples = min_samples
        self._records: List[PredictionRecord] = []
        self._buckets: List[CalibrationBucket] = []
        # identity fallback
        self._calibration_fn: Callable[[float], float] = lambda x: float(x)

    # ── 数据接口 ──

    def record(self, claimed_confidence: float, actual_correct: bool) -> None:
        """追加一条预测记录。called_confidence 截断到 [0, 1]。"""
        c = max(0.0, min(1.0, float(claimed_confidence)))
        self._records.append(PredictionRecord(claimed_confidence=c,
                                                actual_correct=bool(actual_correct)))
        # 标记 buckets 失效
        self._buckets = []

    @property
    def record_count(self) -> int:
        return len(self._records)

    def reset(self) -> None:
        """清空所有历史。"""
        self._records.clear()
        self._buckets.clear()
        self._calibration_fn = lambda x: float(x)

    # ── 校准 ──

    def calibrate(self, confidence: float) -> float:
        """把声称置信度 → 校准后分数。样本不足返回 identity。"""
        if len(self._records) < self.min_samples:
            return max(0.0, min(1.0, float(confidence)))
        self._build_calibration_map()
        return max(0.0, min(1.0, self._calibration_fn(float(confidence))))

    def _build_calibration_map(self) -> None:
        """按 claimed 分桶，然后构造 isotonic（累积均值）校准函数。"""
        bin_size = 1.0 / self.n_bins
        self._buckets = [
            CalibrationBucket(bin_min=i * bin_size, bin_max=(i + 1) * bin_size)
            for i in range(self.n_bins)
        ]

        # 边界值 x=1.0 落到最后一桶（闭区间）
        for rec in self._records:
            idx = min(int(rec.claimed_confidence * self.n_bins), self.n_bins - 1)
            bucket = self._buckets[idx]
            bucket.count += 1
            if rec.actual_correct:
                bucket.correct += 1

        valid_buckets = [
            (b.bin_confidence, b.observed_accuracy, b.count)
            for b in self._buckets if b.count > 0
        ]

        if not valid_buckets:
            self._calibration_fn = lambda x: float(x)
            return

        # 按 claimed 升序，构造累积均值（保证单调性）
        valid_buckets.sort(key=lambda x: x[0])
        calibrated: List[tuple] = []
        running_sum = 0.0
        running_count = 0
        for claimed, observed, count in valid_buckets:
            running_sum += observed * count
            running_count += count
            calibrated.append((claimed, running_sum / running_count))

        # 闭区间端点：calibrated[0] 之前取 calibrated[0][1]（截到 ≥0）；
        # calibrated[-1] 之后取 calibrated[-1][1]（截到 ≤1）
        first_x, first_y = calibrated[0]
        last_x, last_y = calibrated[-1]

        def fn(x: float) -> float:
            if x <= first_x:
                return max(0.0, first_y)
            if x >= last_x:
                return min(1.0, last_y)
            for i in range(len(calibrated) - 1):
                x0, y0 = calibrated[i]
                x1, y1 = calibrated[i + 1]
                if x0 <= x < x1:
                    t = (x - x0) / (x1 - x0) if x1 != x0 else 0.0
                    return y0 * (1 - t) + y1 * t
            return x

        self._calibration_fn = fn

    # ── 评估指标 ──

    def expected_calibration_error(self) -> float:
        """计算 ECE：每个 bin 的 |observed - claimed| 按 count 加权求平均。"""
        if len(self._records) < self.min_samples:
            return 1.0
        self._build_calibration_map()
        total = sum(b.count for b in self._buckets)
        if total == 0:
            return 1.0
        ece = 0.0
        for b in self._buckets:
            if b.count > 0:
                ece += (b.count / total) * abs(b.observed_accuracy - b.bin_confidence)
        return ece

    def get_bucket_stats(self) -> List[Dict[str, float]]:
        """每个有数据的桶一条：bin 范围 / count / observed / claimed。"""
        if not self._buckets:
            self._build_calibration_map()
        out: List[Dict[str, float]] = []
        for b in self._buckets:
            if b.count > 0:
                out.append({
                    "bin": f"[{b.bin_min:.1f}, {b.bin_max:.1f})",
                    "count": b.count,
                    "observed_accuracy": round(b.observed_accuracy, 4),
                    "claimed": round(b.bin_confidence, 4),
                    "gap": round(b.observed_accuracy - b.bin_confidence, 4),
                })
        return out

    # ── 持久化辅助 ──

    def to_dict(self) -> Dict[str, object]:
        """导出 records 与配置供持久化（持久化由 caller 负责写盘）。"""
        return {
            "n_bins": self.n_bins,
            "min_samples": self.min_samples,
            "records": [
                {"claimed_confidence": r.claimed_confidence,
                 "actual_correct": r.actual_correct}
                for r in self._records
            ],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "CalibrationEngine":
        eng = cls(
            n_bins=int(data.get("n_bins") or 10),
            min_samples=int(data.get("min_samples") or 10),
        )
        for r in (data.get("records") or []):
            eng.record(r["claimed_confidence"], r["actual_correct"])  # type: ignore
        return eng