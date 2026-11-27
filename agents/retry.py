"""agents.retry — 失败自动重试机制。

按 C-015-1 规格实现。提供：

- RetryStrategy enum: FIXED / LINEAR / EXPONENTIAL / FIBONACCI
- RetryConfig dataclass: 重试配置(max_attempts/base_delay/max_delay/jitter/
  retryable_exceptions/on_retry)
- RetryError: 重试耗尽异常(带 attempts/last_exception)
- RetryManager: 主类,execute_with_retry() 方法
- with_retry() 装饰器:对函数加自动重试

设计要点：
- 支持 sync/async 函数(自动判别)
- 4 种延迟策略(FIXED/LINEAR/EXPONENTIAL/FIBONACCI)
- 抖动(jitter)防止惊群
- 异常类型白名单(retryable_exceptions)控制哪些异常可重试
- 重试回调(on_retry)用于日志/监控
- 统计信息(get_stats/reset_stats)
- 同步/异步双入口
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from enum import Enum
from functools import wraps
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Union
import logging
logger = logging.getLogger(__name__)


# ────────────────────────── 类型 ──────────────────────────


class RetryStrategy(str, Enum):
    """重试延迟策略。"""
    FIXED = "fixed"             # 固定间隔
    LINEAR = "linear"           # 线性递增
    EXPONENTIAL = "exponential"  # 指数退避
    FIBONACCI = "fibonacci"     # 斐波那契


# ────────────────────────── 配置 / 异常 ──────────────────────────


@dataclass
class RetryConfig:
    """重试配置。

    参数：
        max_attempts: 最大尝试次数（含首次）
        base_delay: 基础延迟（秒）
        max_delay: 延迟上限（秒）
        strategy: 延迟策略
        jitter: 是否启用抖动
        jitter_range: 抖动系数范围 (min_factor, max_factor)
        retryable_exceptions: 可重试的异常类型元组
        on_retry: 重试回调 (attempt, exception, delay_seconds) -> None
        non_retryable_status_codes: 不重试的状态码（备用，HTTP 场景）
    """
    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 60.0
    strategy: RetryStrategy = RetryStrategy.EXPONENTIAL
    jitter: bool = True
    jitter_range: Tuple[float, float] = (0.5, 1.5)
    retryable_exceptions: Tuple[type, ...] = (Exception,)
    on_retry: Optional[Callable[[int, Exception, float], None]] = None
    non_retryable_status_codes: Tuple[int, ...] = (400, 401, 403, 404)

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError(f"max_attempts must be >= 1, got {self.max_attempts}")
        if self.base_delay < 0:
            raise ValueError(f"base_delay must be >= 0, got {self.base_delay}")
        if self.max_delay < self.base_delay:
            raise ValueError(f"max_delay ({self.max_delay}) must be >= base_delay ({self.base_delay})")
        if self.jitter_range[0] > self.jitter_range[1]:
            raise ValueError(f"jitter_range min > max: {self.jitter_range}")


class RetryError(Exception):
    """重试耗尽异常。"""

    def __init__(self, attempts: int, last_exception: Optional[Exception] = None) -> None:
        self.attempts = attempts
        self.last_exception = last_exception
        msg = f"Retry failed after {attempts} attempts"
        if last_exception is not None:
            msg += f": {type(last_exception).__name__}: {last_exception}"
        super().__init__(msg)


# ────────────────────────── RetryManager ──────────────────────────


class RetryManager:
    """重试管理器。

    用法：
        config = RetryConfig(max_attempts=3, strategy=RetryStrategy.EXPONENTIAL)
        manager = RetryManager(config)

        # 异步函数
        result = await manager.execute_with_retry(my_async_fn, arg1, kw=value)

        # 同步函数（自动用 asyncio.run 包装）
        result = manager.execute_with_retry_sync(my_sync_fn, arg1)

        # 装饰器用法
        @with_retry(RetryConfig(max_attempts=3))
        async def call_api(): ...

    统计：
        manager.get_stats()  -> {total_attempts, successful_retries, failed_retries}
        manager.reset_stats()
    """

    def __init__(self, config: Optional[RetryConfig] = None) -> None:
        self.config = config or RetryConfig()
        self._stats: Dict[str, int] = {
            "total_attempts": 0,
            "successful_retries": 0,
            "failed_retries": 0,
            "total_delay_ms": 0,
        }

    # ── 延迟计算 ──

    def calculate_delay(self, attempt: int) -> float:
        """根据策略计算第 N 次重试前的延迟(秒)。"""
        base = self.config.base_delay
        strategy = self.config.strategy

        if strategy == RetryStrategy.FIXED:
            delay = base
        elif strategy == RetryStrategy.LINEAR:
            delay = base * attempt
        elif strategy == RetryStrategy.EXPONENTIAL:
            delay = base * (2 ** (attempt - 1))
        elif strategy == RetryStrategy.FIBONACCI:
            delay = base * self._fibonacci(attempt)
        else:
            delay = base

        # 限制最大延迟
        delay = min(delay, self.config.max_delay)

        # 抖动
        if self.config.jitter:
            factor = random.uniform(*self.config.jitter_range)
            delay *= factor

        # 不能为负
        return max(0.0, delay)

    @staticmethod
    def _fibonacci(n: int) -> int:
        """经典斐波那契:F(1)=1, F(2)=1, F(3)=2, F(4)=3, F(5)=5..."""
        if n <= 0:
            return 0
        if n == 1:
            return 1
        a, b = 1, 1  # F(1)=1, F(2)=1
        for _ in range(2, n):
            a, b = b, a + b
        return b

    # ── 执行带重试 ──

    async def execute_with_retry(
        self,
        func: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """异步执行函数，失败时按配置重试。"""
        last_exception: Optional[Exception] = None

        for attempt in range(1, self.config.max_attempts + 1):
            self._stats["total_attempts"] += 1

            try:
                # 判别 sync/async
                if asyncio.iscoroutinefunction(func):
                    result = await func(*args, **kwargs)
                else:
                    result = func(*args, **kwargs)
                    # 协程未 await → 当作 await
                    if asyncio.iscoroutine(result):
                        result = await result

                # 成功
                if attempt > 1:
                    self._stats["successful_retries"] += 1
                return result

            except self.config.retryable_exceptions as e:
                last_exception = e
                # 已是最后尝试 → 抛出
                if attempt >= self.config.max_attempts:
                    self._stats["failed_retries"] += 1
                    break

                delay = self.calculate_delay(attempt)
                self._stats["total_delay_ms"] += int(delay * 1000)

                # 回调
                if self.config.on_retry is not None:
                    try:
                        self.config.on_retry(attempt, e, delay)
                    except Exception as _exc:
                        # 回调失败不阻止重试
                        logger.debug("Ignored error in agents/retry.py:212: %s", _exc)

                if delay > 0:
                    await asyncio.sleep(delay)
            except Exception:
                # 不可重试的异常 → 立即抛出
                raise

        # 重试耗尽
        raise RetryError(self.config.max_attempts, last_exception)

    def execute_with_retry_sync(
        self,
        func: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """同步入口(包 asyncio.run)。"""
        return asyncio.run(self.execute_with_retry(func, *args, **kwargs))

    # ── 统计 ──

    def get_stats(self) -> Dict[str, int]:
        return self._stats.copy()

    def reset_stats(self) -> None:
        self._stats = {
            "total_attempts": 0,
            "successful_retries": 0,
            "failed_retries": 0,
            "total_delay_ms": 0,
        }


# ────────────────────────── 装饰器 ──────────────────────────


def with_retry(config: Optional[RetryConfig] = None) -> Callable[[Callable], Callable]:
    """重试装饰器:对函数加自动重试。

    用法：
        @with_retry()
        async def fetch(): ...

        @with_retry(RetryConfig(max_attempts=5, strategy=RetryStrategy.FIXED))
        def sync_call(): ...
    """

    def decorator(func: Callable) -> Callable:
        # 异步包装
        if asyncio.iscoroutinefunction(func):
            @wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                manager = RetryManager(config)
                return await manager.execute_with_retry(func, *args, **kwargs)
            return async_wrapper

        # 同步包装
        @wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            manager = RetryManager(config)
            return manager.execute_with_retry_sync(func, *args, **kwargs)
        return sync_wrapper

    return decorator