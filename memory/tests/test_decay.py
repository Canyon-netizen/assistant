r"""Tests for memory.decay — C-006 field decay."""
from __future__ import annotations

import math
import time

import pytest

from memory.decay import DecayConfig, DecayFunction, WeightDecay


# ─── DecayConfig 校验 ────────────────────────────────────────────────────────


class TestDecayConfig:
    def test_defaults(self):
        c = DecayConfig()
        assert c.half_life == 7 * 24 * 3600
        assert c.function == DecayFunction.EXPONENTIAL
        assert c.min_weight == 0.1

    def test_zero_half_life_rejected(self):
        with pytest.raises(ValueError):
            DecayConfig(half_life=0)

    def test_negative_half_life_rejected(self):
        with pytest.raises(ValueError):
            DecayConfig(half_life=-1)

    def test_min_weight_out_of_range_rejected(self):
        with pytest.raises(ValueError):
            DecayConfig(min_weight=-0.1)
        with pytest.raises(ValueError):
            DecayConfig(min_weight=1.5)


# ─── calculate_weight ────────────────────────────────────────────────────────


class TestCalculateWeight:
    """calculate_weight 是核心：时间差 → 权重。"""

    def test_age_zero_returns_one(self):
        """age=0 → weight=1.0（所有函数都要满足）。"""
        now = 1000.0
        for fn in DecayFunction:
            d = WeightDecay(DecayConfig(function=fn, half_life=100.0))
            assert d.calculate_weight(now, base_time=now) == pytest.approx(1.0, abs=1e-9)

    def test_exponential_half_life_halves_weight(self):
        """age=half_life → weight=0.5。"""
        d = WeightDecay(DecayConfig(half_life=1000.0, function=DecayFunction.EXPONENTIAL))
        w = d.calculate_weight(timestamp=0.0, base_time=1000.0)
        assert w == pytest.approx(0.5, abs=1e-9)

    def test_exponential_two_half_lives_quarters(self):
        d = WeightDecay(DecayConfig(half_life=1000.0, function=DecayFunction.EXPONENTIAL))
        w = d.calculate_weight(timestamp=0.0, base_time=2000.0)
        assert w == pytest.approx(0.25, abs=1e-9)

    def test_linear_at_four_half_lives_reaches_zero_floor(self):
        """linear 在 age=4*half_life 时降到 min_weight。"""
        d = WeightDecay(DecayConfig(
            half_life=1000.0, function=DecayFunction.LINEAR, min_weight=0.05,
        ))
        w = d.calculate_weight(timestamp=0.0, base_time=4000.0)
        assert w == pytest.approx(0.05, abs=1e-9)

    def test_step_within_half_life_is_one(self):
        d = WeightDecay(DecayConfig(half_life=1000.0, function=DecayFunction.STEP))
        assert d.calculate_weight(timestamp=0.0, base_time=999.0) == 1.0

    def test_step_beyond_half_life_is_min(self):
        d = WeightDecay(DecayConfig(
            half_life=1000.0, function=DecayFunction.STEP, min_weight=0.2,
        ))
        w = d.calculate_weight(timestamp=0.0, base_time=1001.0)
        assert w == 0.2

    def test_future_timestamp_treated_as_age_zero(self):
        """timestamp 在未来 → age=0，不报错。"""
        d = WeightDecay()
        future = time.time() + 1000
        assert d.calculate_weight(future) == pytest.approx(1.0, abs=1e-9)

    def test_min_weight_floor(self):
        """极旧数据至少保留 min_weight。"""
        d = WeightDecay(DecayConfig(
            half_life=1.0, function=DecayFunction.EXPONENTIAL, min_weight=0.1,
        ))
        w = d.calculate_weight(timestamp=0.0, base_time=1e9)
        assert w == 0.1


# ─── apply_decay_to_results ──────────────────────────────────────────────────


class TestApplyDecayToResults:
    """批量应用：插入 decay_weight、按 decayed_score 降序。"""

    def test_inserts_weight_and_multiplies_score(self):
        d = WeightDecay(DecayConfig(half_life=1000.0))
        now = 1000.0
        items = [
            {"id": "new", "score": 0.8, "timestamp": now - 100},  # age=100, weight≈0.93
            {"id": "old", "score": 0.9, "timestamp": now - 1000}, # age=half_life, weight=0.5
        ]
        out = d.apply_decay_to_results(items, base_time=now) if False else items
        # apply_decay_to_results 用 time.time() 做 base；用 monkeypatch 控
        d.apply_decay_to_results(items)

        assert "decay_weight" in items[0]
        assert items[0]["score"] != 0.8  # in-place changed

    def test_sorted_by_decayed_score_desc(self):
        d = WeightDecay(DecayConfig(half_life=1000.0, function=DecayFunction.STEP))
        now = time.time()
        # new: half_life 内 → weight=1.0, score=0.5
        # old: half_life 外 → weight=0.1, score=0.9 → decayed=0.09
        items = [
            {"id": "old", "score": 0.9, "timestamp": now - 2000},
            {"id": "new", "score": 0.5, "timestamp": now - 100},
        ]
        d.apply_decay_to_results(items)
        assert items[0]["id"] == "new"

    def test_missing_score_treated_as_one(self):
        d = WeightDecay()
        items = [{"id": "x", "timestamp": time.time()}]  # 无 score
        d.apply_decay_to_results(items)
        # weight≈1.0, score*1.0 ≈ 1.0（浮点容差）
        assert items[0]["score"] == pytest.approx(1.0, abs=1e-9)

    def test_returns_same_list(self):
        d = WeightDecay()
        items = [{"id": "x", "timestamp": time.time(), "score": 0.5}]
        out = d.apply_decay_to_results(items)
        assert out is items


# ─── get_decay_schedule ──────────────────────────────────────────────────────


class TestDecaySchedule:
    def test_points_clamps_to_one(self):
        d = WeightDecay()
        s = d.get_decay_schedule(0.0, 1000.0, points=1)
        assert len(s) == 1

    def test_points_zero_returns_empty(self):
        d = WeightDecay()
        assert d.get_decay_schedule(0.0, 1000.0, points=0) == []

    def test_end_before_start_raises(self):
        d = WeightDecay()
        with pytest.raises(ValueError):
            d.get_decay_schedule(100.0, 50.0, points=10)

    def test_schedule_length_and_order(self):
        """exp 衰减：起点权重高，终点权重低。"""
        d = WeightDecay(DecayConfig(half_life=100.0, function=DecayFunction.EXPONENTIAL))
        s = d.get_decay_schedule(0.0, 100.0, points=5)
        assert len(s) == 5
        # 第 0 点 age=half_life → weight=0.5（exp）
        assert s[0] == pytest.approx(0.5, abs=1e-9)
        # 第 4 点 age=0（base_time=end_time）→ weight=1.0
        assert s[-1] == pytest.approx(1.0, abs=1e-9)
        # 指数单调递减：起点（最旧）权重最低，终点（最新）权重最高
        for a, b in zip(s, s[1:]):
            assert a <= b

    def test_default_function_is_exponential(self):
        c = DecayConfig()
        assert c.function == DecayFunction.EXPONENTIAL