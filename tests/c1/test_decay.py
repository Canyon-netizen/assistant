"""tests/c1/test_decay.py — C-006 字段衰减测试。

测试 WeightDecay 的时间衰减功能。
"""
import pytest
import time
from memory.decay import WeightDecay, DecayConfig, DecayFunction


class TestWeightDecay:
    """权重衰减测试"""

    def test_exponential_decay(self):
        """测试指数衰减"""
        config = DecayConfig(half_life=3600, function=DecayFunction.EXPONENTIAL)
        decay = WeightDecay(config)

        # 当前时间，权重应为 1.0
        weight_now = decay.calculate_weight(time.time())
        assert weight_now == pytest.approx(1.0, abs=0.01)

        # 1小时前（一个半衰期），权重约为 0.5
        weight_hour_ago = decay.calculate_weight(time.time() - 3600)
        assert weight_hour_ago == pytest.approx(0.5, abs=0.01)

        # 2小时前（两个半衰期），权重约为 0.25
        weight_2h_ago = decay.calculate_weight(time.time() - 7200)
        assert weight_2h_ago == pytest.approx(0.25, abs=0.01)

    def test_linear_decay(self):
        """测试线性衰减"""
        config = DecayConfig(half_life=3600, function=DecayFunction.LINEAR)
        decay = WeightDecay(config)

        weight_now = decay.calculate_weight(time.time())
        weight_hour_ago = decay.calculate_weight(time.time() - 3600)

        assert weight_now > weight_hour_ago
        assert weight_now <= 1.0

    def test_step_decay(self):
        """测试阶梯衰减"""
        config = DecayConfig(half_life=3600, function=DecayFunction.STEP)
        decay = WeightDecay(config)

        # 1小时内，权重为 1.0
        weight = decay.calculate_weight(time.time() - 1800)
        assert weight == 1.0

        # 超过1小时，权重为最小值
        weight = decay.calculate_weight(time.time() - 7200)
        assert weight == config.min_weight

    def test_minimum_weight(self):
        """测试最小权重"""
        config = DecayConfig(half_life=3600, min_weight=0.2)
        decay = WeightDecay(config)

        # 非常久远的数据也应该有最小权重
        weight = decay.calculate_weight(time.time() - 86400 * 365)
        assert weight >= 0.2

    def test_apply_decay_to_results(self):
        """测试对结果应用衰减"""
        decay = WeightDecay()
        now = time.time()

        items = [
            {"content": "recent", "timestamp": now},
            {"content": "hour_ago", "timestamp": now - 3600},
            {"content": "old", "timestamp": now - 7200},
        ]

        results = decay.apply_decay_to_results(items)

        # 验证 decay_weight 被添加
        assert "decay_weight" in results[0]
        # 验证排序（最近的应该分数更高）
        assert results[0]["decay_weight"] >= results[1]["decay_weight"]
        assert results[1]["decay_weight"] >= results[2]["decay_weight"]

    def test_get_decay_schedule(self):
        """测试获取衰减时间表"""
        config = DecayConfig(half_life=3600)
        decay = WeightDecay(config)

        start = time.time()
        end = start + 4 * 3600
        schedule = decay.get_decay_schedule(start, end, points=5)

        assert len(schedule) == 5
        # 使用 base_time=end_time，所以越接近 end_time 权重越高（递增）
        for i in range(len(schedule) - 1):
            assert schedule[i] <= schedule[i + 1]
