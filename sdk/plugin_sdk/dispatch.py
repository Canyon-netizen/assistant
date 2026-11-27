"""Hook 事件分发器。

分发事件到注册的钩子。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from plugin_sdk.hooks import HookRegistry

logger = logging.getLogger(__name__)


class HookDispatcher:
    """Hook 事件分发器。"""

    def __init__(self, registry: Optional[HookRegistry] = None):
        self.registry = registry or HookDispatcher._default_registry

    _default_registry = None  # 延迟初始化

    @classmethod
    def set_default_registry(cls, registry: HookRegistry) -> None:
        """设置默认注册表。"""
        cls._default_registry = registry

    async def dispatch(self, topic: str, payload: Dict[str, Any]) -> List[Any]:
        """分发事件到所有注册的钩子。"""
        handlers = self.registry.get_handlers(topic)
        results = []

        for handler in handlers:
            try:
                if asyncio.iscoroutinefunction(handler):
                    result = await handler(payload)
                else:
                    result = handler(payload)
                results.append(result)
            except Exception as e:
                logger.error(f"Hook 执行失败: {topic}, 错误: {e}")
                results.append(None)

        return results

    def dispatch_sync(self, topic: str, payload: Dict[str, Any]) -> List[Any]:
        """同步分发事件。"""
        handlers = self.registry.get_handlers(topic)
        results = []

        for handler in handlers:
            try:
                result = handler(payload)
                results.append(result)
            except Exception as e:
                logger.error(f"Hook 执行失败: {topic}, 错误: {e}")
                results.append(None)

        return results


# 全局实例
hook_dispatcher = HookDispatcher()
