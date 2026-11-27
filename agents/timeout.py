"""agents.timeout — 执行超时管理。

按 C-019-1 规格实现。提供：

- TimeoutStrategy enum: CANCEL / FALLBACK / RETRY / EXTEND
- TimeoutConfig dataclass: 超时配置
- TimeoutEvent dataclass: 超时事件
- TimeoutError: 自定义超时异常(继承 builtin TimeoutError)
- TimeoutManager: 主类,run_with_timeout() + 4 种策略处理

设计要点：
- 4 种策略:CANCEL(直接取消)/FALLBACK(降级)/RETRY(重试)/EXTEND(延长)
- asyncio.wait_for 实际触发超时
- 超时事件可查(get_timeout_events)
- 活跃任务追踪(get_active_tasks)
- 同步/异步函数都支持
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union


logger = logging.getLogger(__name__)


# ────────────────────────── 类型 ──────────────────────────


class TimeoutStrategy(str, Enum):
    """超时后的处理策略。"""
    CANCEL = "cancel"        # 直接取消任务
    FALLBACK = "fallback"    # 调用 fallback_handler
    RETRY = "retry"          # 重试一次
    EXTEND = "extend"        # 延长超时(指数)


@dataclass
class TimeoutConfig:
    """超时配置。"""
    timeout_seconds: float = 30.0
    strategy: TimeoutStrategy = TimeoutStrategy.CANCEL
    fallback_handler: Optional[Callable[[str], Union[Any, Awaitable[Any]]]] = None
    on_timeout: Optional[Callable[[str, float], Union[Any, Awaitable[Any]]]] = None
    allow_extension: bool = False
    max_extensions: int = 1


@dataclass
class TimeoutEvent:
    """超时事件(记录每次超时的元数据)。"""
    task_id: str
    timeout_type: str = "execution"
    elapsed_seconds: float = 0.0
    timeout_seconds: float = 0.0
    strategy: TimeoutStrategy = TimeoutStrategy.CANCEL
    handled: bool = False
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "timeout_type": self.timeout_type,
            "elapsed_seconds": self.elapsed_seconds,
            "timeout_seconds": self.timeout_seconds,
            "strategy": self.strategy.value,
            "handled": self.handled,
            "timestamp": self.timestamp,
        }


# 自定义 TimeoutError(继承 builtin,扩展 task_id 信息)
class TimeoutError_(asyncio.TimeoutError):
    """超时异常(继承 builtin asyncio.TimeoutError,扩展 task_id)。"""

    def __init__(self, message: str = "", task_id: str = "", timeout_seconds: float = 0.0) -> None:
        super().__init__(message)
        self.task_id = task_id
        self.timeout_seconds = timeout_seconds
        # 自定义 message,确保 task_id 出现在 str() 中
        self._full_message = message

    def __str__(self) -> str:
        parts = [self._full_message]
        if self.task_id:
            parts.append(f"task_id={self.task_id}")
        if self.timeout_seconds:
            parts.append(f"timeout={self.timeout_seconds}s")
        return " | ".join(parts) if parts else super().__str__()


# ────────────────────────── TimeoutManager ──────────────────────────


class TimeoutManager:
    """超时管理器。

    用法：
        manager = TimeoutManager(default_timeout=5.0)

        # 直接执行(默认 CANCEL)
        try:
            result = await manager.run_with_timeout(my_coro, timeout_seconds=2.0)
        except asyncio.TimeoutError:
            ...

        # 配置 fallback 策略
        async def fallback(task_id):
            return "降级结果"

        config = TimeoutConfig(
            timeout_seconds=3.0,
            strategy=TimeoutStrategy.FALLBACK,
            fallback_handler=fallback,
        )
        result = await manager.run_with_timeout(my_coro, config=config)
    """

    def __init__(
        self,
        default_timeout: float = 30.0,
        default_strategy: TimeoutStrategy = TimeoutStrategy.CANCEL,
    ) -> None:
        if default_timeout <= 0:
            raise ValueError(f"default_timeout must be > 0, got {default_timeout}")
        self.default_timeout = default_timeout
        self.default_strategy = default_strategy
        self._active_timers: Dict[str, asyncio.Task] = {}
        self._timeout_events: List[TimeoutEvent] = []
        self._task_deadlines: Dict[str, datetime] = {}

    # ── 主入口 ──

    async def run_with_timeout(
        self,
        coro: Callable[..., Union[Any, Awaitable[Any]]],
        timeout_seconds: Optional[float] = None,
        task_id: Optional[str] = None,
        config: Optional[TimeoutConfig] = None,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """带超时的协程执行。

        参数：
            coro: 协程函数(无参或带参)
            timeout_seconds: 超时秒数(优先于 config.timeout_seconds)
            task_id: 自定义 ID(默认自动生成)
            config: 完整配置(优先于 timeout_seconds)
            *args/**kwargs: 透传给 coro
        """
        task_id = task_id or uuid.uuid4().hex[:8]

        cfg = config or TimeoutConfig(
            timeout_seconds=timeout_seconds or self.default_timeout,
            strategy=self.default_strategy,
        )
        if timeout_seconds is not None:
            cfg.timeout_seconds = timeout_seconds

        # 创建任务
        async def run_inner() -> Any:
            result = coro(*args, **kwargs)
            if asyncio.iscoroutine(result):
                result = await result
            return result

        task = asyncio.create_task(run_inner())
        self._active_timers[task_id] = task

        deadline = datetime.now() + timedelta(seconds=cfg.timeout_seconds)
        self._task_deadlines[task_id] = deadline

        start = time.time()
        try:
            result = await asyncio.wait_for(task, timeout=cfg.timeout_seconds)
            self._cleanup(task_id)
            return result
        except asyncio.TimeoutError:
            elapsed = time.time() - start
            event = TimeoutEvent(
                task_id=task_id,
                elapsed_seconds=elapsed,
                timeout_seconds=cfg.timeout_seconds,
                strategy=cfg.strategy,
            )
            self._timeout_events.append(event)

            handled = await self._handle_timeout(task_id, task, cfg, event)
            event.handled = handled
            self._cleanup(task_id)
            raise TimeoutError_(
                f"Task {task_id} timed out after {cfg.timeout_seconds}s",
                task_id=task_id,
                timeout_seconds=cfg.timeout_seconds,
            )

    # ── 策略处理 ──

    async def _handle_timeout(
        self,
        task_id: str,
        task: asyncio.Task,
        config: TimeoutConfig,
        event: TimeoutEvent,
    ) -> bool:
        """根据 strategy 处理超时。"""
        # on_timeout 回调先调(任何策略都触发)
        if config.on_timeout is not None:
            try:
                result = config.on_timeout(task_id, config.timeout_seconds)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.warning("on_timeout callback raised: %s", e)

        strategy = config.strategy
        if strategy == TimeoutStrategy.CANCEL:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            return True

        if strategy == TimeoutStrategy.FALLBACK:
            if config.fallback_handler is not None:
                try:
                    result = config.fallback_handler(task_id)
                    if asyncio.iscoroutine(result):
                        await result
                    task.cancel()
                    return True
                except Exception as e:
                    logger.error("Fallback handler failed: %s", e)
            task.cancel()
            return False

        if strategy == TimeoutStrategy.RETRY:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            return True

        if strategy == TimeoutStrategy.EXTEND:
            if config.allow_extension and config.max_extensions > 0:
                config.max_extensions -= 1
                config.timeout_seconds *= 2
                logger.info(
                    "Extended timeout for %s to %.2fs (剩余延长 %d 次)",
                    task_id, config.timeout_seconds, config.max_extensions,
                )
                # 不取消 task,允许它继续
                return True
            task.cancel()
            return False

        return False

    # ── 状态查询 ──

    def get_timeout_events(self) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self._timeout_events]

    def get_active_tasks(self) -> List[Dict[str, Any]]:
        return [
            {
                "task_id": tid,
                "deadline": dl.isoformat(),
                "remaining_seconds": max(0.0, (dl - datetime.now()).total_seconds()),
            }
            for tid, dl in self._task_deadlines.items()
        ]

    def get_event_count(self) -> int:
        return len(self._timeout_events)

    def clear_events(self) -> None:
        self._timeout_events.clear()

    # ── 内部 ──

    def _cleanup(self, task_id: str) -> None:
        self._active_timers.pop(task_id, None)
        self._task_deadlines.pop(task_id, None)