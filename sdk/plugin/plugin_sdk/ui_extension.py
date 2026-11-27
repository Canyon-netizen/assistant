"""插件 UI 扩展点。

定义 UI 扩展点。
"""
from __future__ import annotations

from typing import Any, Dict, List


class UIExtensionPoint:
    """UI 扩展点类型。"""
    MENU = "menu"
    PANEL = "panel"
    DIALOG = "dialog"
    SIDEBAR = "sidebar"
    TOOLBAR = "toolbar"


class UIExtension:
    """UI 扩展。"""

    def __init__(self, point: str, title: str, entry: str = "index.html",
                 placement: str = "panel"):
        self.point = point
        self.title = title
        self.entry = entry
        self.placement = placement

    def to_dict(self) -> Dict[str, str]:
        return {
            "point": self.point,
            "title": self.title,
            "entry": self.entry,
            "placement": self.placement,
        }


class UIRegistry:
    """UI 扩展注册表。"""

    def __init__(self):
        self._extensions: Dict[str, List[UIExtension]] = {}

    def register(self, plugin_name: str, extension: UIExtension) -> None:
        """注册 UI 扩展。"""
        if plugin_name not in self._extensions:
            self._extensions[plugin_name] = []
        self._extensions[plugin_name].append(extension)

    def unregister(self, plugin_name: str) -> None:
        """注销插件的所有 UI 扩展。"""
        self._extensions.pop(plugin_name, None)

    def get_extensions(self, point: str) -> List[Dict[str, Any]]:
        """获取指定扩展点的所有扩展。"""
        result = []
        for plugin_name, extensions in self._extensions.items():
            for ext in extensions:
                if ext.point == point:
                    result.append({
                        "plugin": plugin_name,
                        **ext.to_dict(),
                    })
        return result

    def list_all(self) -> Dict[str, List[Dict[str, Any]]]:
        """列出所有扩展。"""
        result = {}
        for plugin_name, extensions in self._extensions.items():
            result[plugin_name] = [ext.to_dict() for ext in extensions]
        return result


# 全局实例
ui_registry = UIRegistry()
