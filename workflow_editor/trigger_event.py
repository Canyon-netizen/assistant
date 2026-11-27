"""工作流触发器 - 事件触发。

支持基于事件的触发机制。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


@dataclass
class EventTriggerConfig:
    """事件触发器配置。"""
    event_type: str = "message"  # message, file_upload, webhook, etc.
    filter: Optional[Dict[str, Any]] = None  # 事件过滤条件


class EventTrigger:
    """事件触发器。"""

    def __init__(self, config: Optional[EventTriggerConfig] = None,
                 on_trigger: Optional[Callable] = None):
        self.config = config or EventTriggerConfig()
        self.on_trigger = on_trigger
        self._subscribers: Dict[str, List[Callable]] = {}

    def subscribe(self, event_type: str, handler: Callable) -> None:
        """订阅事件。"""
        if event_type not in self._subscribers:
            self._subscribers[event_type] = []
        self._subscribers[event_type].append(handler)

    def unsubscribe(self, event_type: str, handler: Callable) -> bool:
        """取消订阅。"""
        if event_type in self._subscribers:
            try:
                self._subscribers[event_type].remove(handler)
                return True
            except ValueError:
                pass
        return False

    async def emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        """发射事件。"""
        # 检查事件类型是否匹配
        if self.config.event_type and event_type != self.config.event_type:
            return

        # 检查过滤条件
        if self.config.filter and not self._matches_filter(payload):
            return

        # 调用触发回调
        if self.on_trigger:
            await self._safe_call(self.on_trigger, event_type, payload)

        # 调用订阅者
        for handler in self._subscribers.get(event_type, []):
            await self._safe_call(handler, event_type, payload)

    def _matches_filter(self, payload: Dict[str, Any]) -> bool:
        """检查负载是否匹配过滤条件。"""
        if not self.config.filter:
            return True

        for key, expected in self.config.filter.items():
            actual = payload.get(key)
            if isinstance(expected, list):
                if actual not in expected:
                    return False
            elif actual != expected:
                return False
        return True

    async def _safe_call(self, func: Callable, *args, **kwargs) -> None:
        """安全地调用函数。"""
        try:
            if asyncio.iscoroutinefunction(func):
                await func(*args, **kwargs)
            else:
                func(*args, **kwargs)
        except Exception as _exc:
            logger.debug("Ignored error in workflow_editor/trigger_event.py:84: %s", _exc)

    def list_subscriptions(self) -> Dict[str, int]:
        """列出所有订阅。"""
        return {event: len(handlers) for event, handlers in self._subscribers.items()}

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        return {
            "event_type": self.config.event_type,
            "filter": self.config.filter,
            "subscriptions": self.list_subscriptions(),
        }
