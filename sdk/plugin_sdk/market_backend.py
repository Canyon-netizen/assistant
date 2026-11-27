"""插件市场后端（Mock）。

提供插件市场的后端 API（模拟实现）。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional


class PluginMarketBackend:
    """插件市场后端（Mock）。"""

    def __init__(self):
        self._plugins: Dict[str, Dict[str, Any]] = {}
        self._reviews: Dict[str, List[Dict[str, Any]]] = {}

    def register_plugin(self, plugin_id: str, metadata: Dict[str, Any]) -> bool:
        """注册插件到市场。"""
        self._plugins[plugin_id] = {
            **metadata,
            "registered_at": time.time(),
            "downloads": 0,
            "rating": 0.0,
        }
        return True

    def unregister_plugin(self, plugin_id: str) -> bool:
        """从市场移除插件。"""
        if plugin_id in self._plugins:
            del self._plugins[plugin_id]
            return True
        return False

    def search_plugins(self, query: str = "", category: str = "") -> List[Dict[str, Any]]:
        """搜索插件。"""
        results = []
        for pid, plugin in self._plugins.items():
            if query and query.lower() not in plugin.get("name", "").lower():
                continue
            if category and plugin.get("category") != category:
                continue
            results.append(plugin)
        return results

    def get_plugin(self, plugin_id: str) -> Optional[Dict[str, Any]]:
        """获取插件信息。"""
        return self._plugins.get(plugin_id)

    def list_plugins(self, sort_by: str = "downloads") -> List[Dict[str, Any]]:
        """列出所有插件。"""
        plugins = list(self._plugins.values())
        if sort_by == "downloads":
            plugins.sort(key=lambda x: x.get("downloads", 0), reverse=True)
        elif sort_by == "rating":
            plugins.sort(key=lambda x: x.get("rating", 0), reverse=True)
        elif sort_by == "recent":
            plugins.sort(key=lambda x: x.get("registered_at", 0), reverse=True)
        return plugins

    def add_review(self, plugin_id: str, user: str, rating: int, comment: str = "") -> bool:
        """添加评论。"""
        if plugin_id not in self._plugins:
            return False
        if plugin_id not in self._reviews:
            self._reviews[plugin_id] = []

        self._reviews[plugin_id].append({
            "user": user,
            "rating": rating,
            "comment": comment,
            "timestamp": time.time(),
        })

        # 更新平均评分
        ratings = [r["rating"] for r in self._reviews[plugin_id]]
        self._plugins[plugin_id]["rating"] = sum(ratings) / len(ratings)
        return True

    def get_reviews(self, plugin_id: str) -> List[Dict[str, Any]]:
        """获取插件评论。"""
        return self._reviews.get(plugin_id, [])


# 全局实例
market_backend = PluginMarketBackend()
