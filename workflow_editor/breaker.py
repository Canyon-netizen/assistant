"""工作流熔断器与限流器。

实现熔断和限流机制，防止系统过载。
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Optional


class CircuitState(str, Enum):
    """熔断器状态。"""
    CLOSED = "closed"  # 正常
    OPEN = "open"  # 熔断
    HALF_OPEN = "half_open"  # 半开


@dataclass
class CircuitBreakerConfig:
    """熔断器配置。"""
    failure_threshold: int = 5  # 失败次数阈值
    success_threshold: int = 2  # 成功次数阈值（从 OPEN 转到 CLOSED）
    timeout: float = 60.0  # 熔断超时（秒）


class CircuitBreaker:
    """熔断器实现。"""

    def __init__(self, name: str, config: Optional[CircuitBreakerConfig] = None):
        self.name = name
        self.config = config or CircuitBreakerConfig()
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._success_count = 0
        self._last_failure_time: Optional[float] = None

    @property
    def state(self) -> CircuitState:
        """获取当前状态。"""
        if self._state == CircuitState.OPEN:
            # 检查是否应该进入半开状态
            if self._last_failure_time:
                if time.time() - self._last_failure_time >= self.config.timeout:
                    self._state = CircuitState.HALF_OPEN
        return self._state

    def record_success(self) -> None:
        """记录成功。"""
        if self._state == CircuitState.HALF_OPEN:
            self._success_count += 1
            if self._success_count >= self.config.success_threshold:
                self._state = CircuitState.CLOSED
                self._failure_count = 0
                self._success_count = 0
        elif self._state == CircuitState.CLOSED:
            self._failure_count = 0
        elif self._state == CircuitState.OPEN:
            # 从 OPEN 转到 HALF_OPEN，开始尝试恢复
            self._state = CircuitState.HALF_OPEN
            self._success_count = 1

    def record_failure(self) -> None:
        """记录失败。"""
        self._failure_count += 1
        self._last_failure_time = time.time()

        if self._state == CircuitState.CLOSED:
            if self._failure_count >= self.config.failure_threshold:
                self._state = CircuitState.OPEN
        elif self._state == CircuitState.HALF_OPEN:
            self._state = CircuitState.OPEN
            self._success_count = 0

    async def call(self, func: Callable, *args, **kwargs) -> Any:
        """通过熔断器调用函数。"""
        if self.state == CircuitState.OPEN:
            raise CircuitBreakerOpenError(f"Circuit {self.name} is OPEN")

        try:
            if asyncio.iscoroutinefunction(func):
                result = await func(*args, **kwargs)
            else:
                result = await asyncio.to_thread(func, *args, **kwargs)
            self.record_success()
            return result
        except Exception as e:
            self.record_failure()
            raise


class CircuitBreakerOpenError(Exception):
    """熔断器打开错误。"""
    pass


@dataclass
class RateLimitConfig:
    """限流配置。"""
    max_calls: int = 100  # 最大调用次数
    period: float = 60.0  # 时间周期（秒）


class RateLimiter:
    """令牌桶限流器。"""

    def __init__(self, name: str, config: Optional[RateLimitConfig] = None):
        self.name = name
        # 支持字典配置或 RateLimitConfig 对象
        if config is None:
            self.config = RateLimitConfig()
        elif isinstance(config, dict):
            self.config = RateLimitConfig(
                max_calls=config.get("max_calls", 100),
                period=config.get("period", 60.0)
            )
        else:
            self.config = config
        self._tokens = self.config.max_calls
        self._last_update = time.time()
        self._lock = None  # 懒初始化，避免无 event loop 时创建失败

    def _ensure_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def acquire(self, tokens: int = 1) -> bool:
        """获取令牌。"""
        async with self._ensure_lock():
            self._refill()

            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False

    def _refill(self) -> None:
        """补充令牌。"""
        now = time.time()
        elapsed = now - self._last_update
        self._last_update = now

        # 补充令牌
        new_tokens = elapsed * (self.config.max_calls / self.config.period)
        self._tokens = min(self.config.max_calls, self._tokens + new_tokens)

    async def wait_for_token(self, tokens: int = 1, timeout: Optional[float] = None) -> bool:
        """等待令牌可用。"""
        start = time.time()
        while True:
            if await self.acquire(tokens):
                return True

            if timeout and (time.time() - start) >= timeout:
                return False

            await asyncio.sleep(0.1)


class BreakerManager:
    """熔断器和限流器管理器。"""

    def __init__(self):
        self._breakers: Dict[str, CircuitBreaker] = {}
        self._limiters: Dict[str, RateLimiter] = {}

    def get_breaker(self, name: str, config: Optional[CircuitBreakerConfig] = None) -> CircuitBreaker:
        """获取或创建熔断器。"""
        if name not in self._breakers:
            self._breakers[name] = CircuitBreaker(name, config)
        return self._breakers[name]

    def get_limiter(self, name: str, config: Optional[RateLimitConfig] = None) -> RateLimiter:
        """获取或创建限流器。"""
        if name not in self._limiters:
            self._limiters[name] = RateLimiter(name, config)
        return self._limiters[name]

    def remove_breaker(self, name: str) -> bool:
        """移除熔断器。"""
        if name in self._breakers:
            del self._breakers[name]
            return True
        return False

    def remove_limiter(self, name: str) -> bool:
        """移除限流器。"""
        if name in self._limiters:
            del self._limiters[name]
            return True
        return False

    def get_status(self) -> Dict[str, Any]:
        """获取所有熔断器和限流器的状态。"""
        return {
            "breakers": {
                name: {"state": b.state.value, "failures": b._failure_count}
                for name, b in self._breakers.items()
            },
            "limiters": {
                name: {"tokens": l._tokens, "max": l.config.max_calls}
                for name, l in self._limiters.items()
            },
        }


# 全局单例
breaker_manager = BreakerManager()
