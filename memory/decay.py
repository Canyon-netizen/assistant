"""memory.decay — 字段/记忆条目的时间衰减。

C-006-1 的核心：
- DecayConfig: 半衰期 + 衰减函数类型 + 最小权重
- DecayFunction: exponential / linear / step 三档
- WeightDecay: 单点计算 + 批量应用 + 时间表采样
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class DecayFunction(Enum):
    """衰减曲线族。"""
    EXPONENTIAL = "exponential"  # 默认：0.5^(age/half_life)
    LINEAR = "linear"            # 1 - age / (half_life * 4)，截到 min_weight
    STEP = "step"                # 半衰期内 1.0，否则 min_weight


@dataclass
class DecayConfig:
    """衰减参数。默认值：7 天半衰期 / 指数衰减 / 最小权重 0.1。"""
    half_life: float = 7 * 24 * 3600.0
    function: DecayFunction = DecayFunction.EXPONENTIAL
    min_weight: float = 0.1

    def __post_init__(self) -> None:
        if self.half_life <= 0:
            raise ValueError(f"half_life 必须 > 0，收到 {self.half_life}")
        if not 0 <= self.min_weight <= 1:
            raise ValueError(f"min_weight 必须在 [0,1]，收到 {self.min_weight}")


@dataclass
class DecayedResult:
    """单条结果附带的新权重与原始 score。"""
    item: Dict[str, Any]
    weight: float
    original_score: float
    decayed_score: float


class WeightDecay:
    """按时间衰减权重 / score 的纯函数式计算器。"""

    def __init__(self, config: Optional[DecayConfig] = None) -> None:
        self.config = config or DecayConfig()

    def calculate_weight(
        self,
        timestamp: float,
        base_time: Optional[float] = None,
    ) -> float:
        """按时间戳计算权重。

        Args:
            timestamp: 数据产生时间（epoch 秒）
            base_time: 参考时间；None = 当前时间
        Returns:
            ∈ [min_weight, 1.0]
        """
        if base_time is None:
            base_time = time.time()
        age = max(0.0, base_time - float(timestamp))

        fn = self.config.function
        if fn == DecayFunction.EXPONENTIAL:
            weight = math.pow(0.5, age / self.config.half_life)
        elif fn == DecayFunction.LINEAR:
            weight = max(1.0 - age / (self.config.half_life * 4), self.config.min_weight)
        elif fn == DecayFunction.STEP:
            weight = 1.0 if age < self.config.half_life else self.config.min_weight
        else:  # pragma: no cover
            raise ValueError(f"未知 DecayFunction: {fn}")
        return max(weight, self.config.min_weight)

    def apply_decay_to_results(
        self,
        items: List[Dict[str, Any]],
        timestamp_field: str = "timestamp",
        score_field: str = "score",
        weight_field: str = "decay_weight",
    ) -> List[Dict[str, Any]]:
        """对一批结果套用权重衰减：插入 weight 字段，按 weight*score 重排。

        Args:
            items: 待排序结果列表（每个 dict）
            timestamp_field: 时间戳字段名
            score_field: 原始 score 字段名；缺该字段时按 1.0 处理
            weight_field: 写入的权重字段名（默认 decay_weight）

        Returns:
            同一列表对象，但已按 decayed_score 降序排；调用方可不接收返回值
        """
        base_time = time.time()
        for item in items:
            ts = item.get(timestamp_field, base_time)
            weight = self.calculate_weight(ts, base_time)
            score = float(item.get(score_field, 1.0))
            item[weight_field] = weight
            item[score_field] = score * weight  # in-place 调整 score
        items.sort(key=lambda x: x.get(score_field, 0.0), reverse=True)
        return items

    def get_decay_schedule(
        self,
        start_time: float,
        end_time: float,
        points: int = 10,
    ) -> List[float]:
        """采样 [start_time, end_time] 区间上的权重曲线。

        以 end_time 为基准时间——因为我们想表达"未来某时刻看历史数据的衰减"，
        而不是"现在看未来"。

        Returns:
            长度为 points 的 float 列表，第 i 个是 start_time + i*step 时刻的权重
        """
        if points < 1:
            return []
        if points == 1:
            return [self.calculate_weight(start_time, base_time=end_time)]
        if end_time <= start_time:
            raise ValueError(f"end_time({end_time}) 必须 > start_time({start_time})")
        step = (end_time - start_time) / (points - 1)
        return [
            self.calculate_weight(start_time + step * i, base_time=end_time)
            for i in range(points)
        ]