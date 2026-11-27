"""agents.fallback — 多策略降级机制。

按 C-016-1 规格实现。提供：

- FallbackStatus enum: PRIMARY / FALLBACK / FAILED
- FallbackStrategy dataclass: 降级策略(name/handler/timeout/enabled/retry_count)
- FallbackResult dataclass: 降级执行结果(status/strategy_name/result/error/
  attempts/latency_ms)
- FallbackManager: 链式执行多个策略 + 重试 + 超时 + 状态追踪

设计要点：
- 策略按顺序尝试（主策略在前）
- 每个策略有独立超时和重试次数
- 失败自动跳到下一个策略
- 全失败 → FAILED 状态
- 支持 enable/disable 单个策略
- 异常隔离（某个策略失败不影响后续策略）
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union


logger = logging.getLogger(__name__)


# ────────────────────────── 类型 ──────────────────────────


class FallbackStatus(str, Enum):
    """降级状态。"""
    PRIMARY = "primary"     # 主策略
    FALLBACK = "fallback"   # 降级策略
    FAILED = "failed"       # 全部失败


@dataclass
class FallbackStrategy:
    """单个降级策略。"""
    name: str
    handler: Callable[..., Union[Any, Awaitable[Any]]]
    timeout: float = 30.0
    enabled: bool = True
    retry_count: int = 1


@dataclass
class FallbackResult:
    """降级执行结果。"""
    status: FallbackStatus
    strategy_name: str
    result: Any = None
    error: Optional[str] = None
    attempts: int = 0
    latency_ms: float = 0.0
    tried_strategies: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status != FallbackStatus.FAILED

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value,
            "strategy_name": self.strategy_name,
            "result": self.result,
            "error": self.error,
            "attempts": self.attempts,
            "latency_ms": self.latency_ms,
            "tried_strategies": self.tried_strategies,
        }


# ────────────────────────── FallbackManager ──────────────────────────


class FallbackManager:
    """多策略降级管理器。

    用法：
        manager = FallbackManager()
        manager.add_strategy_handler("main", main_handler, timeout=5.0)
        manager.add_strategy_handler("backup", backup_handler, timeout=10.0)
        manager.add_strategy_handler("cache", cache_handler, timeout=1.0)

        # 链式执行：main → backup → cache，失败自动跳下一个
        result = await manager.execute(query="DPR")
        if result.ok:
            print(f"Used {result.strategy_name}: {result.result}")
        else:
            print(f"All failed: {result.error}")

    参数：
        strategies: 初始策略
        default_timeout: 策略默认超时
    """

    def __init__(
        self,
        strategies: Optional[List[FallbackStrategy]] = None,
        default_timeout: float = 30.0,
    ) -> None:
        self.strategies: List[FallbackStrategy] = strategies or []
        self.default_timeout = default_timeout
        self._current_status: FallbackStatus = FallbackStatus.PRIMARY

    # ── 策略管理 ──

    def add_strategy(self, strategy: FallbackStrategy) -> "FallbackManager":
        """添加一个完整策略对象(支持链式)。"""
        if not strategy.name:
            raise ValueError("strategy name must be non-empty")
        self.strategies.append(strategy)
        return self

    def add_strategy_handler(
        self,
        name: str,
        handler: Callable[..., Union[Any, Awaitable[Any]]],
        timeout: Optional[float] = None,
        retry_count: int = 1,
        enabled: bool = True,
    ) -> "FallbackManager":
        """快捷添加策略(支持链式)。"""
        strategy = FallbackStrategy(
            name=name,
            handler=handler,
            timeout=timeout if timeout is not None else self.default_timeout,
            retry_count=retry_count,
            enabled=enabled,
        )
        return self.add_strategy(strategy)

    def disable_strategy(self, name: str) -> bool:
        """禁用指定名称的策略。返回是否找到并禁用。"""
        for s in self.strategies:
            if s.name == name:
                s.enabled = False
                return True
        return False

    def enable_strategy(self, name: str) -> bool:
        """启用指定名称的策略。"""
        for s in self.strategies:
            if s.name == name:
                s.enabled = True
                return True
        return False

    # ── 主入口 ──

    async def execute(self, *args: Any, **kwargs: Any) -> FallbackResult:
        """执行带降级的链式调用。"""
        last_error: Optional[str] = None
        tried: List[str] = []
        active_strategies = [s for s in self.strategies if s.enabled]

        for i, strategy in enumerate(active_strategies):
            tried.append(strategy.name)
            # 设置状态
            self._current_status = FallbackStatus.PRIMARY if i == 0 else FallbackStatus.FALLBACK

            # 该策略内重试
            for attempt in range(strategy.retry_count):
                start = time.time()
                try:
                    result = await asyncio.wait_for(
                        self._call_handler(strategy.handler, *args, **kwargs),
                        timeout=strategy.timeout,
                    )
                    latency_ms = (time.time() - start) * 1000
                    return FallbackResult(
                        status=self._current_status,
                        strategy_name=strategy.name,
                        result=result,
                        attempts=attempt + 1,
                        latency_ms=latency_ms,
                        tried_strategies=tried,
                    )
                except asyncio.TimeoutError:
                    last_error = f"策略 {strategy.name} 超时 (>{strategy.timeout}s)"
                    logger.warning("%s (尝试 %d/%d)", last_error, attempt + 1, strategy.retry_count)
                except asyncio.CancelledError:
                    # 中断 → 直接抛
                    raise
                except Exception as e:
                    last_error = f"策略 {strategy.name} 失败: {type(e).__name__}: {e}"
                    logger.warning("%s (尝试 %d/%d)", last_error, attempt + 1, strategy.retry_count)

                # 重试间隔（最后一次不再 sleep）
                if attempt < strategy.retry_count - 1:
                    await asyncio.sleep(0.5 * (attempt + 1))

        # 全部失败
        self._current_status = FallbackStatus.FAILED
        return FallbackResult(
            status=FallbackStatus.FAILED,
            strategy_name="none",
            result=None,
            error=last_error or "所有策略都失败",
            attempts=len(active_strategies),
            tried_strategies=tried,
        )

    def execute_sync(self, *args: Any, **kwargs: Any) -> FallbackResult:
        """同步入口。"""
        return asyncio.run(self.execute(*args, **kwargs))

    # ── 内部 ──

    async def _call_handler(
        self,
        handler: Callable[..., Union[Any, Awaitable[Any]]],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        result = handler(*args, **kwargs)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    # ── 状态查询 ──

    def get_status(self) -> FallbackStatus:
        return self._current_status

    def reset(self) -> None:
        """重置状态(状态归 PRIMARY,所有策略 enabled)。"""
        self._current_status = FallbackStatus.PRIMARY
        for s in self.strategies:
            s.enabled = True

    def list_strategies(self) -> List[Dict[str, Any]]:
        """列出所有策略及其状态。"""
        return [
            {
                "name": s.name,
                "enabled": s.enabled,
                "timeout": s.timeout,
                "retry_count": s.retry_count,
            }
            for s in self.strategies
        ]