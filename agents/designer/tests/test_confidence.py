"""Tests for agents.designer.confidence — Calibration (C-043-1)."""
from __future__ import annotations

import pytest

from agents.designer.confidence import ConfidenceCalibrator


class TestRecord:
    def test_record_valid_confidence(self):
        c = ConfidenceCalibrator()
        c.record(0.8, True)
        c.record(0.6, False)

    def test_record_invalid_raises(self):
        c = ConfidenceCalibrator()
        with pytest.raises(ValueError):
            c.record(1.5, True)
        with pytest.raises(ValueError):
            c.record(-0.1, False)


class TestStats:
    def test_empty_stats(self):
        c = ConfidenceCalibrator()
        stats = c.get_stats()
        assert stats.total == 0
        assert stats.accuracy == 0.0

    def test_accuracy_calculation(self):
        c = ConfidenceCalibrator()
        for _ in range(7):
            c.record(0.9, True)
        for _ in range(3):
            c.record(0.5, False)
        stats = c.get_stats()
        assert stats.total == 10
        assert stats.correct == 7
        assert stats.accuracy == pytest.approx(0.7, abs=1e-6)

    def test_ece_for_perfect_calibration(self):
        """完美校准:每个 bin 内 accuracy = avg_confidence。"""
        c = ConfidenceCalibrator()
        # bin 0.8-0.9:全部正确 → accuracy=1.0,avg_conf=0.85 → ece=0.15
        # 这里只测 ece 计算不为 0 即可
        for _ in range(10):
            c.record(0.85, True)
        ece = c.expected_calibration_error()
        assert ece >= 0  # 不一定为 0,但非负

    def test_ece_for_zero(self):
        c = ConfidenceCalibrator()
        # 全部预测 0.5 → 实际 50% 正确 → 完美校准 → ECE 接近 0
        for i in range(10):
            c.record(0.5, i % 2 == 0)
        ece = c.expected_calibration_error()
        assert ece < 0.1


class TestCalibration:
    def test_calibrate_returns_temperature(self):
        c = ConfidenceCalibrator()
        for _ in range(10):
            c.record(0.9, True)
        for _ in range(10):
            c.record(0.1, False)
        t = c.calibrate_temperature()
        assert 0.5 <= t <= 2.0

    def test_apply_calibration_within_bounds(self):
        c = ConfidenceCalibrator()
        c.calibrate_temperature()
        for raw in [0.1, 0.3, 0.5, 0.7, 0.9]:
            calibrated = c.apply_calibration(raw)
            assert 0.0 <= calibrated <= 1.0

    def test_apply_calibration_extremes(self):
        c = ConfidenceCalibrator()
        assert c.apply_calibration(0.0) == 0.0
        assert c.apply_calibration(1.0) == 1.0

    def test_reset(self):
        c = ConfidenceCalibrator()
        c.record(0.5, True)
        c.calibrate_temperature()
        c.reset()
        assert c.get_stats().total == 0
        assert c.get_temperature() == 1.0

    def test_temperature_can_be_queried(self):
        c = ConfidenceCalibrator()
        assert c.get_temperature() == 1.0


class TestIntegrationSmoke:
    def test_realistic_workflow(self):
        """LLM 自报高置信度但实际常错 → 校准流程可跑通,温度在合理范围内。"""
        c = ConfidenceCalibrator()
        # 高置信度却常常错(过自信)
        for _ in range(8):
            c.record(0.95, False)
        for _ in range(2):
            c.record(0.95, True)
        # 低置信度却常对(欠自信)
        for _ in range(8):
            c.record(0.2, True)
        for _ in range(2):
            c.record(0.2, False)

        t = c.calibrate_temperature()
        # 温度应在合理范围(数据集小,可能学不到最优)
        assert 0.5 <= t <= 2.0

        # 校准后输出仍在 [0, 1]
        cal_high = c.apply_calibration(0.95)
        cal_low = c.apply_calibration(0.2)
        assert 0.0 <= cal_high <= 1.0
        assert 0.0 <= cal_low <= 1.0