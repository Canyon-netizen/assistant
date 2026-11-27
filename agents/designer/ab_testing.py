"""agents.designer.ab_testing — A/B testing (C-047-1)。"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional


class AllocationStrategy(str, Enum):
    RANDOM = "random"
    ROUND_ROBIN = "round_robin"
    WEIGHTED = "weighted"
    THOMPSON = "thompson"  # 简化版 bandit


@dataclass
class Variant:
    name: str
    handler: Callable[..., Any]
    weight: float = 1.0
    metrics: Dict[str, List[float]] = field(default_factory=dict)

    def record(self, metric: str, value: float) -> None:
        self.metrics.setdefault(metric, []).append(value)

    def get_metric(self, metric: str) -> Dict[str, float]:
        values = self.metrics.get(metric, [])
        if not values:
            return {"count": 0, "mean": 0.0, "min": 0.0, "max": 0.0}
        return {
            "count": len(values),
            "mean": sum(values) / len(values),
            "min": min(values),
            "max": max(values),
        }


@dataclass
class ABTestResult:
    chosen: str
    output: Any
    allocation_strategy: AllocationStrategy
    timestamp: float = field(default_factory=time.time)


class ABTester:
    """A/B 测试分配器。

    用法:
        tester = ABTester(strategy=AllocationStrategy.WEIGHTED)
        tester.add_variant("A", handler_a, weight=1.0)
        tester.add_variant("B", handler_b, weight=1.0)
        result = tester.run(input_data)
        tester.record_metric(result.chosen, "latency_ms", 100)
    """

    def __init__(self, strategy: AllocationStrategy = AllocationStrategy.RANDOM) -> None:
        self.strategy = strategy
        self.variants: Dict[str, Variant] = {}
        self._round_robin_idx = 0

    def add_variant(self, name: str, handler: Callable, weight: float = 1.0) -> "ABTester":
        self.variants[name] = Variant(name=name, handler=handler, weight=weight)
        return self

    def select_variant(self, context: Optional[Dict[str, Any]] = None) -> str:
        if not self.variants:
            raise ValueError("no variants")
        names = list(self.variants.keys())

        if self.strategy == AllocationStrategy.RANDOM:
            return random.choice(names)

        if self.strategy == AllocationStrategy.ROUND_ROBIN:
            chosen = names[self._round_robin_idx % len(names)]
            self._round_robin_idx += 1
            return chosen

        if self.strategy == AllocationStrategy.WEIGHTED:
            total = sum(v.weight for v in self.variants.values())
            r = random.uniform(0, total)
            cum = 0.0
            for v in self.variants.values():
                cum += v.weight
                if r <= cum:
                    return v.name
            return names[-1]

        if self.strategy == AllocationStrategy.THOMPSON:
            return self._thompson_select(names)

        return names[0]

    def _thompson_select(self, names: List[str]) -> str:
        """简化 Thompson sampling:按历史均值采样。"""
        # 给每个 variant 一个采样得分
        scores = {}
        for name in names:
            v = self.variants[name]
            latencies = v.metrics.get("latency_ms", [])
            successes = v.metrics.get("success", [])
            if not latencies:
                scores[name] = random.uniform(0, 1)
            else:
                avg = sum(latencies) / len(latencies)
                success_rate = (
                    sum(1 for s in successes if s > 0) / len(successes)
                    if successes else 0.5
                )
                # 简单:成功率 + 噪声
                scores[name] = success_rate + random.gauss(0, 0.1)
        return max(scores, key=scores.get)

    def run(self, *args: Any, **kwargs: Any) -> ABTestResult:
        name = self.select_variant()
        variant = self.variants[name]
        output = variant.handler(*args, **kwargs)
        return ABTestResult(
            chosen=name, output=output, allocation_strategy=self.strategy,
        )

    def record_metric(self, variant_name: str, metric: str, value: float) -> None:
        if variant_name in self.variants:
            self.variants[variant_name].record(metric, value)

    def get_comparison(self, metric: str) -> Dict[str, Dict[str, float]]:
        return {
            name: v.get_metric(metric)
            for name, v in self.variants.items()
        }

    def get_winner(self, metric: str, higher_is_better: bool = True) -> Optional[str]:
        """按指标找出表现最好的 variant(必须有数据)。"""
        best_name: Optional[str] = None
        best_value: Optional[float] = None
        for name, v in self.variants.items():
            stats = v.get_metric(metric)
            if stats["count"] == 0:
                continue
            if best_value is None:
                best_value = stats["mean"]
                best_name = name
                continue
            is_better = (
                (higher_is_better and stats["mean"] > best_value) or
                (not higher_is_better and stats["mean"] < best_value)
            )
            if is_better:
                best_value = stats["mean"]
                best_name = name
        return best_name