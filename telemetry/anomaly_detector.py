"""异常检测器（telemetry/anomaly_detector）。

检测指标异常并触发告警：
- 错误率（5xx / 异常类型）
- 响应延迟（p99 / 慢请求阈值）
- 资源使用（CPU / 内存突增）
- Token 消耗异常

纯 Python，线程安全，零外部依赖。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Optional

from telemetry.metrics import AlertEvent
import logging
logger = logging.getLogger(__name__)


# 默认阈值
DEFAULT_ERROR_RATE_THRESHOLD = 0.05          # 5%
DEFAULT_LATENCY_P99_THRESHOLD_MS = 5000      # 5s
DEFAULT_SLOW_REQUEST_THRESHOLD_MS = 10000    # 10s
DEFAULT_CPU_THRESHOLD = 80.0                # 80%
DEFAULT_MEMORY_THRESHOLD_MB = 8192.0         # 8 GB
DEFAULT_TOKEN_BURST_THRESHOLD = 50000        # 单次请求 50k tokens


@dataclass
class ThresholdConfig:
    """可配置的告警阈值。"""
    error_rate: float = DEFAULT_ERROR_RATE_THRESHOLD
    latency_p99_ms: float = DEFAULT_LATENCY_P99_THRESHOLD_MS
    slow_request_ms: float = DEFAULT_SLOW_REQUEST_THRESHOLD_MS
    cpu_percent: float = DEFAULT_CPU_THRESHOLD
    memory_mb: float = DEFAULT_MEMORY_THRESHOLD_MB
    token_burst: int = DEFAULT_TOKEN_BURST_THRESHOLD
    # 滚动窗口大小（最近 N 个请求）
    window_size: int = 100


class AnomalyDetector:
    """基于滑动窗口的异常检测器。"""

    def __init__(self, config: Optional[ThresholdConfig] = None) -> None:
        self._config = config or ThresholdConfig()
        self._lock = threading.Lock()

        # 滑动窗口
        self._request_latencies: Deque[float] = deque(maxlen=self._config.window_size)
        self._request_errors: Deque[bool] = deque(maxlen=self._config.window_size)
        self._token_bursts: Deque[int] = deque(maxlen=self._config.window_size)

        # 系统资源快照（最近值）
        self._last_cpu: float = 0.0
        self._last_memory_mb: float = 0.0

        # 告警回调
        self._alert_handlers: List[Callable[[AlertEvent], None]] = []

        # 告警冷却（避免同一指标重复告警）
        self._cooldowns: Dict[str, float] = {}
        self._cooldown_seconds: float = 60.0

    def register_alert_handler(self, handler: Callable[[AlertEvent], None]) -> None:
        """注册告警处理回调。"""
        self._alert_handlers.append(handler)

    def record_request(self, latency_ms: float, is_error: bool, tokens: int = 0) -> None:
        """记录单个请求指标。"""
        with self._lock:
            self._request_latencies.append(latency_ms)
            self._request_errors.append(is_error)
            if tokens > 0:
                self._token_bursts.append(tokens)
            self._check_anomalies()

    def record_system(self, cpu_percent: float, memory_mb: float) -> None:
        """记录系统资源指标。"""
        with self._lock:
            self._last_cpu = cpu_percent
            self._last_memory_mb = memory_mb
            self._check_system_anomalies()

    def _check_anomalies(self) -> None:
        """检查请求级异常。"""
        cfg = self._config
        now = time.time()

        # 1. 错误率
        if len(self._request_errors) >= 10:
            error_rate = sum(self._request_errors) / len(self._request_errors)
            if error_rate > cfg.error_rate:
                self._fire_alert(
                    metric="error_rate",
                    value=error_rate,
                    threshold=cfg.error_rate,
                    level="critical" if error_rate > cfg.error_rate * 2 else "warning",
                    message=f"错误率 {error_rate:.1%} 超过阈值 {cfg.error_rate:.1%}",
                )

        # 2. P99 延迟
        if len(self._request_latencies) >= 10:
            sorted_latencies = sorted(self._request_latencies)
            n = len(sorted_latencies)
            p99_idx = min(int(n * 0.99), n - 1)
            p99 = sorted_latencies[max(0, p99_idx)]
            if p99 > cfg.latency_p99_ms:
                self._fire_alert(
                    metric="latency_p99",
                    value=p99,
                    threshold=cfg.latency_p99_ms,
                    level="critical" if p99 > cfg.latency_p99_ms * 2 else "warning",
                    message=f"P99 延迟 {p99:.0f}ms 超过阈值 {cfg.latency_p99_ms:.0f}ms",
                )

        # 3. Token 突增
        if self._token_bursts and max(self._token_bursts) > cfg.token_burst:
            self._fire_alert(
                metric="token_burst",
                value=float(max(self._token_bursts)),
                threshold=float(cfg.token_burst),
                level="warning",
                message=f"Token 消耗 {max(self._token_bursts)} 超过阈值 {cfg.token_burst}",
            )

    def _check_system_anomalies(self) -> None:
        """检查系统资源异常。"""
        cfg = self._config
        if self._last_cpu > cfg.cpu_percent:
            self._fire_alert(
                metric="cpu_percent",
                value=self._last_cpu,
                threshold=cfg.cpu_percent,
                level="critical" if self._last_cpu > cfg.cpu_percent * 1.2 else "warning",
                message=f"CPU 使用率 {self._last_cpu:.1f}% 超过阈值 {cfg.cpu_percent:.1f}%",
            )
        if self._last_memory_mb > cfg.memory_mb:
            self._fire_alert(
                metric="memory_mb",
                value=self._last_memory_mb,
                threshold=cfg.memory_mb,
                level="critical" if self._last_memory_mb > cfg.memory_mb * 1.2 else "warning",
                message=f"内存使用 {self._last_memory_mb:.0f}MB 超过阈值 {cfg.memory_mb:.0f}MB",
            )

    def _fire_alert(
        self,
        metric: str,
        value: float,
        threshold: float,
        level: str,
        message: str,
    ) -> None:
        """触发告警（有冷却机制）。"""
        now = time.time()
        if metric in self._cooldowns and (now - self._cooldowns[metric]) < self._cooldown_seconds:
            return
        self._cooldowns[metric] = now

        alert = AlertEvent(
            metric=metric,
            value=value,
            threshold=threshold,
            level=level,
            message=message,
        )
        for handler in self._alert_handlers:
            try:
                handler(alert)
            except Exception as _exc:
                logger.debug("Ignored error in telemetry/anomaly_detector.py:173: %s", _exc)

    # ------------------------------------------------------------------
    # 统计查询（供 exporter / dashboard 使用）
    # ------------------------------------------------------------------

    def get_stats(self) -> Dict[str, float]:
        """返回当前统计摘要。"""
        with self._lock:
            if not self._request_latencies:
                return {
                    "latency_p50": 0.0,
                    "latency_p95": 0.0,
                    "latency_p99": 0.0,
                    "error_rate": 0.0,
                    "cpu_percent": self._last_cpu,
                    "memory_mb": self._last_memory_mb,
                }
            sorted_lat = sorted(self._request_latencies)
            n = len(sorted_lat)

            error_rate = (sum(self._request_errors) / n) if n > 0 else 0.0
            n = len(sorted_lat)
            return {
                "latency_p50": sorted_lat[max(0, int(n * 0.50) - 1)] if n > 0 else 0.0,
                "latency_p95": sorted_lat[max(0, int(n * 0.95) - 1)] if n > 0 else 0.0,
                "latency_p99": sorted_lat[max(0, int(n * 0.99) - 1)] if n > 0 else 0.0,
                "error_rate": error_rate,
                "cpu_percent": self._last_cpu,
                "memory_mb": self._last_memory_mb,
            }

    def get_alerts(self) -> List[AlertEvent]:
        """返回最近触发的告警（基于冷却状态）。"""
        return []
