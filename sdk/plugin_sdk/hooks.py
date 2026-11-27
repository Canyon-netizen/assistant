"""插件 Hook 注册表。

管理插件订阅的事件钩子。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List

logger = logging.getLogger(__name__)


@dataclass
class HookRegistration:
    """Hook 注册。"""
    plugin_name: str
    topic: str
    priority: int = 100
    handler: Callable = field(default=None)


class HookRegistry:
    """Hook 注册表。"""

    def __init__(self):
        self._hooks: Dict[str, List[HookRegistration]] = {}

    def register(self, plugin_name: str, topic: str,
                handler: Callable, priority: int = 100) -> None:
        """注册 Hook。"""
        if topic not in self._hooks:
            self._hooks[topic] = []

        # 检查是否已存在
        for reg in self._hooks[topic]:
            if reg.plugin_name == plugin_name and reg.handler == handler:
                logger.warning(f"Hook 已存在: {plugin_name}.{topic}")
                return

        self._hooks[topic].append(HookRegistration(
            plugin_name=plugin_name,
            topic=topic,
            priority=priority,
            handler=handler,
        ))

        # 按优先级排序
        self._hooks[topic].sort(key=lambda x: x.priority)

    def unregister(self, plugin_name: str, topic: str = None) -> int:
        """注销 Hook。"""
        count = 0
        if topic:
            if topic in self._hooks:
                old_len = len(self._hooks[topic])
                self._hooks[topic] = [
                    r for r in self._hooks[topic]
                    if r.plugin_name != plugin_name
                ]
                count = old_len - len(self._hooks[topic])
        else:
            # 注销所有
            for topic in self._hooks:
                count += self.unregister(plugin_name, topic)

        return count

    def get_handlers(self, topic: str) -> List[Callable]:
        """获取主题的所有处理器。"""
        if topic not in self._hooks:
            return []
        return [r.handler for r in self._hooks[topic]]

    def list_topics(self) -> List[str]:
        """列出所有主题。"""
        return list(self._hooks.keys())

    def list_registrations(self, topic: str = None) -> List[Dict[str, Any]]:
        """列出注册信息。"""
        result = []
        topics = [topic] if topic else self._hooks.keys()

        for t in topics:
            if t in self._hooks:
                for reg in self._hooks[t]:
                    result.append({
                        "plugin": reg.plugin_name,
                        "topic": reg.topic,
                        "priority": reg.priority,
                    })
        return result


# 全局实例
hook_registry = HookRegistry()
