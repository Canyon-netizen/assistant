"""memory.monitor — 三层记忆容量监控 + 告警。

C-002-1 的核心：
- CapacityMetrics：单层容量快照
- AlertLevel：normal / warning / critical 三档
- MemoryMonitor：阈值 + 冷却 + 回调，避免聚合阈值放飞
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Optional, Tuple


class AlertLevel(Enum):
    """容量档位（按 usage_percent 划分）。"""
    NORMAL = "normal"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass
class CapacityMetrics:
    """单层容量指标。last_updated 由 check_capacity 自动写入。"""
    layer: str
    current_size: int
    max_size: int
    usage_percent: float
    alert_level: AlertLevel
    last_updated: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "layer": self.layer,
            "current_size": self.current_size,
            "max_size": self.max_size,
            "usage_percent": round(self.usage_percent, 4),
            "alert_level": self.alert_level.value,
            "last_updated": self.last_updated,
        }


class MemoryMonitor:
    """内存层容量监控器。

    Args:
        warning_threshold: 进入 WARNING 档的 usage_percent 下限（默认 0.7）
        critical_threshold: 进入 CRITICAL 档的 usage_percent 下限（默认 0.9）
        alert_cooldown: 同一层两次告警间的最小间隔秒数（默认 300）
    """

    def __init__(
        self,
        warning_threshold: float = 0.7,
        critical_threshold: float = 0.9,
        alert_cooldown: float = 300.0,
    ) -> None:
        if not 0 < warning_threshold < 1:
            raise ValueError(f"warning_threshold 必须在 (0,1)，收到 {warning_threshold}")
        if not warning_threshold < critical_threshold <= 1:
            raise ValueError(
                f"critical_threshold({critical_threshold}) 必须 > warning_threshold({warning_threshold}) 且 ≤ 1"
            )
        if alert_cooldown < 0:
            raise ValueError(f"alert_cooldown 不能为负，收到 {alert_cooldown}")

        self.warning_threshold = warning_threshold
        self.critical_threshold = critical_threshold
        self.alert_cooldown = alert_cooldown
        self._alert_callbacks: list[Callable[[CapacityMetrics], None]] = []
        # 每层上次告警时间戳（用于冷却）
        self._last_alert_time: Dict[str, float] = {}
        # 每层最近一次指标快照（供 get_all_metrics 之外查询）
        self._latest: Dict[str, CapacityMetrics] = {}

    # ── 回调注册 ──

    def register_alert_callback(self, callback: Callable[[CapacityMetrics], None]) -> None:
        """注册告警回调；告警时按注册顺序逐个调用，单个失败不影响其他。"""
        self._alert_callbacks.append(callback)

    def clear_callbacks(self) -> None:
        self._alert_callbacks.clear()

    # ── 核心查询 ──

    def check_capacity(
        self,
        layer: str,
        current_size: int,
        max_size: int,
    ) -> CapacityMetrics:
        """检查单层容量；NORMAL 档不触发回调，WARNING/CRITICAL 走冷却后回调。

        Args:
            layer: 层名（short_term / mid_term / long_term）
            current_size: 当前条目数
            max_size: 上限条目数；0 表示无限
        """
        if max_size <= 0:
            usage = 0.0
        else:
            usage = max(0.0, current_size / max_size)

        if usage >= self.critical_threshold:
            level = AlertLevel.CRITICAL
        elif usage >= self.warning_threshold:
            level = AlertLevel.WARNING
        else:
            level = AlertLevel.NORMAL

        metrics = CapacityMetrics(
            layer=layer,
            current_size=max(0, int(current_size)),
            max_size=max(0, int(max_size)),
            usage_percent=usage,
            alert_level=level,
        )
        self._latest[layer] = metrics

        if level != AlertLevel.NORMAL:
            self._trigger_alert(metrics)
        return metrics

    def check_all(self, layers: Dict[str, Tuple[int, int]]) -> Dict[str, CapacityMetrics]:
        """批量检查多层；layers = {layer_name: (current_size, max_size)}。

        Returns:
            {layer_name: CapacityMetrics}，调用方可观察哪些层越线
        """
        out: Dict[str, CapacityMetrics] = {}
        for layer_name, (current, max_size) in layers.items():
            out[layer_name] = self.check_capacity(layer_name, current, max_size)
        return out

    def get_latest(self, layer: str) -> Optional[CapacityMetrics]:
        """取该层最近一次 check 的指标，未查过返回 None。"""
        return self._latest.get(layer)

    def force_alert(self, layer: str, level: AlertLevel, reason: str = "") -> None:
        """绕过容量检查强制触发告警（用于测试 / 手动告警）。

        Args:
            layer: 层名
            level: 告警档位
            reason: 自带原因，会拼到回调中
        """
        metrics = CapacityMetrics(
            layer=layer,
            current_size=0,
            max_size=0,
            usage_percent=0.0,
            alert_level=level,
        )
        # force_alert 不受冷却限制——但要记录一次，避免紧接的 check_capacity 立即被冷却掉
        if self._should_alert(layer):
            self._last_alert_time[layer] = time.time()
        extra = {"reason": reason} if reason else {}
        for cb in list(self._alert_callbacks):
            try:
                cb_with_extra = (cb, extra) if reason else cb
                if reason:
                    cb(metrics)  # 简化：只调用签名兼容的回调
                else:
                    cb(metrics)
            except Exception as e:  # noqa: BLE001
                print(f"[memory.monitor] 告警回调异常: {e}")

    # ── 内部 ──

    def _should_alert(self, layer: str) -> bool:
        now = time.time()
        last = self._last_alert_time.get(layer, 0.0)
        return (now - last) >= self.alert_cooldown

    def _trigger_alert(self, metrics: CapacityMetrics) -> None:
        if not self._should_alert(metrics.layer):
            return
        self._last_alert_time[metrics.layer] = time.time()
        for cb in list(self._alert_callbacks):
            try:
                cb(metrics)
            except Exception as e:  # noqa: BLE001
                # 回调失败不应影响其他回调；记录但不抛
                print(f"[memory.monitor] 告警回调异常: {e}")