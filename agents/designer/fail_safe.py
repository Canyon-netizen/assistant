"""agents.designer.fail_safe — 失败兜底 (C-049-1)。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional


class FailLevel(str, Enum):
    WARN = "warn"               # 仅记录,不阻断
    DEGRADE = "degrade"         # 降级到 backup
    FALLBACK = "fallback"       # 返回默认值
    ABORT = "abort"             # 终止并抛异常


@dataclass
class FailSafeAction:
    level: FailLevel
    handler: Optional[Callable[[Any], Any]] = None
    fallback_value: Any = None
    message: str = ""


@dataclass
class FailEvent:
    target: str
    error: str
    level: FailLevel
    timestamp: float = field(default_factory=time.time)
    action_taken: str = ""


class FailSafe:
    """失败兜底管理器。

    用法:
        safe = FailSafe()
        safe.register("main_handler", FailSafeAction(
            level=FailLevel.FALLBACK,
            fallback_value="默认答案",
        ))
        result = safe.execute("main_handler", risky_fn)
    """

    def __init__(self) -> None:
        self._actions: Dict[str, FailSafeAction] = {}
        self._events: List[FailEvent] = []

    def register(self, target: str, action: FailSafeAction) -> "FailSafe":
        self._actions[target] = action
        return self

    def unregister(self, target: str) -> bool:
        return self._actions.pop(target, None) is not None

    def execute(self, target: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """执行函数,根据 action 兜底。"""
        action = self._actions.get(target)
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            return self._handle_failure(target, fn, args, kwargs, e, action)

    async def execute_async(self, target: str, fn: Callable[..., Awaitable[Any]], *args: Any, **kwargs: Any) -> Any:
        action = self._actions.get(target)
        try:
            result = fn(*args, **kwargs)
            if hasattr(result, "__await__"):
                result = await result
            return result
        except Exception as e:
            return self._handle_failure(target, fn, args, kwargs, e, action)

    def _handle_failure(
        self, target: str, fn: Callable, args: tuple, kwargs: dict,
        error: Exception, action: Optional[FailSafeAction],
    ) -> Any:
        error_msg = f"{type(error).__name__}: {error}"
        if action is None:
            # 默认:warn + 抛出
            self._events.append(FailEvent(
                target=target, error=error_msg, level=FailLevel.WARN,
                action_taken="no action registered",
            ))
            raise

        self._events.append(FailEvent(
            target=target, error=error_msg, level=action.level,
            action_taken=action.message or action.level.value,
        ))

        if action.level == FailLevel.WARN:
            return None
        if action.level == FailLevel.DEGRADE or action.level == FailLevel.FALLBACK:
            if action.handler is not None:
                try:
                    return action.handler(*args, **kwargs)
                except Exception as e2:
                    self._events.append(FailEvent(
                        target=target, error=f"fallback also failed: {e2}",
                        level=FailLevel.WARN,
                    ))
                    return action.fallback_value
            return action.fallback_value
        if action.level == FailLevel.ABORT:
            raise

    def get_events(self, target: Optional[str] = None) -> List[FailEvent]:
        if target is None:
            return list(self._events)
        return [e for e in self._events if e.target == target]

    def clear_events(self) -> None:
        self._events.clear()

    def get_failure_count(self, target: str) -> int:
        return len([e for e in self._events if e.target == target])

    def is_healthy(self, target: str, threshold: int = 5) -> bool:
        """失败次数未超过阈值。"""
        return self.get_failure_count(target) < threshold