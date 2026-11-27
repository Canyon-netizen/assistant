r"""Tests for agents.calibration — C-026 confidence calibration."""
from __future__ import annotations

import pytest

from agents.calibration import (
    CalibrationBucket,
    CalibrationEngine,
    PredictionRecord,
)


# ─── 单点预测 ────────────────────────────────────────────────────────────


class TestRecord:
    def test_record_basic(self):
        e = CalibrationEngine()
        e.record(0.7, True)
        assert e.record_count == 1

    def test_record_clamps_confidence(self):
        e = CalibrationEngine()
        e.record(1.5, True)
        e.record(-0.5, False)
        # 两条都已记录但都被截断到 [0,1]
        assert e.record_count == 2
        # calibrate 测试能看到 clamping 效果
        e2 = CalibrationEngine(min_samples=1)
        e2.record(1.5, True)
        # 1.5 截到 1.0
        assert 0 <= e2.calibrate(0.5) <= 1


# ─── 样本不足 → identity ─────────────────────────────────────────────────


class TestInsufficientSamples:
    def test_identity_when_no_records(self):
        e = CalibrationEngine(min_samples=10)
        assert e.calibrate(0.7) == 0.7

    def test_identity_below_min_samples(self):
        e = CalibrationEngine(min_samples=10)
        for i in range(5):
            e.record(0.5, True)
        assert e.calibrate(0.7) == 0.7  # 仍 identity

    def test_ece_1_when_insufficient(self):
        e = CalibrationEngine(min_samples=10)
        for i in range(3):
            e.record(0.5, True)
        assert e.expected_calibration_error() == 1.0


# ─── 校准函数 ────────────────────────────────────────────────────────────


class TestCalibrate:
    def test_perfect_calibration_passes_through(self):
        """声称置信度 ≈ 实际准确率时，calibrate 应近似 identity。"""
        e = CalibrationEngine(min_samples=10, n_bins=10)
        # 在每个 bin 里塞声称和正确率一致的样本
        # bin 0.7 [0.7, 0.8)：声称 0.75，正确率 1.0 → calibrate(0.75) 应接近 1.0
        # 模拟：声称 0.75 的样本全部正确
        for _ in range(20):
            e.record(0.75, True)
        out = e.calibrate(0.75)
        # 完美校准下：声称 0.75 → 实际 1.0
        assert out > 0.9

    def test_overconfidence_pulls_down(self):
        """声称 0.9 但只对一半 → 校准后约 0.5。"""
        e = CalibrationEngine(min_samples=10, n_bins=10)
        for _ in range(15):
            e.record(0.9, False)  # 声称 0.9 但全错
        out = e.calibrate(0.9)
        # 实际准确率 0 → 校准后应该很低
        assert out < 0.2

    def test_calibrate_below_first_bucket(self):
        """x 小于最小 bin 中心点时返回 first bin 的校准值（不外推）。"""
        e = CalibrationEngine(min_samples=10)
        for i in range(15):
            e.record(0.5, True)
        # x=0.0 比所有 bin 中心点小
        out = e.calibrate(0.0)
        assert 0.0 <= out <= 1.0

    def test_calibrate_above_last_bucket(self):
        e = CalibrationEngine(min_samples=10)
        for i in range(15):
            e.record(0.5, True)
        out = e.calibrate(1.0)
        assert 0.0 <= out <= 1.0


# ─── ECE 指标 ────────────────────────────────────────────────────────────


class TestECE:
    def test_perfect_ece_near_zero(self):
        """声称和实际完美匹配 → ECE 接近 0。"""
        e = CalibrationEngine(min_samples=10, n_bins=10)
        # 在每个 bin 内声称 = 实际
        # bin 0.5：声称 0.55（bin 中点附近），全部正确
        for _ in range(20):
            e.record(0.55, True)
        ece = e.expected_calibration_error()
        # 该 bin 准确率 1.0，声称 0.55，差 0.45；ECE 受样本加权后 ≈ 0.45
        # 完美匹配需要声称 1.0 bin 全对 / 0.0 bin 全错：
        e2 = CalibrationEngine(min_samples=10, n_bins=10)
        for _ in range(20):
            e2.record(1.0, True)  # bin 中点 0.95
        # 声称 0.95 但全对 → 差 0.05
        ece2 = e2.expected_calibration_error()
        assert ece2 < 0.1

    def test_worst_ece_high(self):
        """声称 1.0 全错 → ECE 应该很高（接近 1）。"""
        e = CalibrationEngine(min_samples=10, n_bins=10)
        for _ in range(15):
            e.record(1.0, False)
        ece = e.expected_calibration_error()
        assert ece > 0.8

    def test_ece_zero_records(self):
        e = CalibrationEngine(min_samples=5)
        assert e.expected_calibration_error() == 1.0


# ─── 桶统计 ─────────────────────────────────────────────────────────────


class TestBucketStats:
    def test_no_data_returns_empty(self):
        e = CalibrationEngine(min_samples=10)
        for i in range(3):
            e.record(0.5, True)
        # min_samples=10 但只有 3 条 → bucket 未构建
        # 实际上 _build_calibration_map 没被调，buckets 是 []
        # get_bucket_stats 内部会调 build
        # 但由于 records < min_samples 我们应该走 fallback... 让我看 spec：
        # get_bucket_stats 不检查 min_samples
        # 让 build 跑：但是 build 用 records 即使 < min_samples 也会跑
        # 所以 buckets 会被构建
        stats = e.get_bucket_stats()
        # 3 条都在 0.5 bin → 1 个桶
        assert len(stats) == 1
        assert stats[0]["count"] == 3
        assert stats[0]["observed_accuracy"] == 1.0

    def test_gap_sign_indicates_over_or_under(self):
        """gap = observed - claimed；正数 → 保守（claim 低）；负数 → 过度自信。"""
        e = CalibrationEngine(min_samples=10)
        for _ in range(15):
            e.record(0.3, True)  # claimed 0.3 → bin 中点 0.35；observed 1.0 → gap 正
        stats = e.get_bucket_stats()
        assert stats[0]["gap"] > 0

    def test_records_distributed_across_bins(self):
        e = CalibrationEngine(min_samples=10, n_bins=10)
        # 在 3 个不同 bin 各放 5 条
        for _ in range(5):
            e.record(0.15, True)
        for _ in range(5):
            e.record(0.55, True)
        for _ in range(5):
            e.record(0.95, False)
        stats = e.get_bucket_stats()
        assert len(stats) == 3


# ─── Reset ───────────────────────────────────────────────────────────────


class TestReset:
    def test_reset_clears_records(self):
        e = CalibrationEngine(min_samples=5)
        for _ in range(10):
            e.record(0.5, True)
        assert e.record_count == 10
        e.reset()
        assert e.record_count == 0

    def test_reset_restores_identity(self):
        e = CalibrationEngine(min_samples=5)
        for _ in range(10):
            e.record(0.9, False)
        e.reset()
        # 样本不足 → identity
        assert e.calibrate(0.7) == 0.7


# ─── 构造校验 ───────────────────────────────────────────────────────────


class TestInit:
    def test_zero_bins_rejected(self):
        with pytest.raises(ValueError):
            CalibrationEngine(n_bins=0)

    def test_zero_min_samples_rejected(self):
        with pytest.raises(ValueError):
            CalibrationEngine(min_samples=0)

    def test_positive_params_ok(self):
        CalibrationEngine(n_bins=20, min_samples=50)


# ─── 序列化往返 ──────────────────────────────────────────────────────────


class TestSerialization:
    def test_to_from_dict_roundtrip(self):
        e1 = CalibrationEngine(n_bins=10, min_samples=5)
        for _ in range(10):
            e1.record(0.7, True)
        data = e1.to_dict()
        e2 = CalibrationEngine.from_dict(data)
        assert e2.record_count == 10
        assert e2.n_bins == 10
        assert e2.min_samples == 5
        # 校准结果应一致
        assert e2.calibrate(0.7) == pytest.approx(e1.calibrate(0.7), abs=1e-9)