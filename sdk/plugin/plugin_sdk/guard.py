"""插件权限守卫。

运行时权限检查。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


class PermissionDeniedError(Exception):
    """权限被拒绝错误。"""

    def __init__(self, permission: str, scope: str):
        self.permission = permission
        self.scope = scope
        super().__init__(f"Permission denied: {permission} (scope: {scope})")


class PermissionGuard:
    """权限守卫。"""

    def __init__(self):
        self._granted: Dict[str, Set[str]] = {}  # plugin_name -> {permissions}

    def grant(self, plugin_name: str, permission: str, scope: str = "*") -> None:
        """授予权限。"""
        if plugin_name not in self._granted:
            self._granted[plugin_name] = set()
        self._granted[plugin_name].add(permission)

    def revoke(self, plugin_name: str, permission: str) -> bool:
        """撤销权限。"""
        if plugin_name in self._granted:
            self._granted[plugin_name].discard(permission)
            return True
        return False

    def check(self, plugin_name: str, permission: str, scope: str = "*") -> bool:
        """检查权限。"""
        granted = self._granted.get(plugin_name, set())
        return permission in granted

    def enforce(self, plugin_name: str, permission: str, scope: str = "*") -> None:
        """强制检查权限，不通过则抛异常。"""
        if not self.check(plugin_name, permission, scope):
            raise PermissionDeniedError(permission, scope)

    def list_granted(self, plugin_name: str) -> List[str]:
        """列出授予的权限。"""
        return list(self._granted.get(plugin_name, set()))

    def clear(self, plugin_name: str) -> None:
        """清除插件的所有权限。"""
        self._granted.pop(plugin_name, None)


class GuardedStorage:
    """带权限检查的存储。"""

    def __init__(self, guard: PermissionGuard, plugin_name: str):
        self.guard = guard
        self.plugin_name = plugin_name

    def read(self, key: str) -> Any:
        """读取数据。"""
        self.guard.enforce(self.plugin_name, "storage.read")
        # 实际实现由宿主提供
        return None

    def write(self, key: str, value: Any) -> None:
        """写入数据。"""
        self.guard.enforce(self.plugin_name, "storage.write")
        # 实际实现由宿主提供


class GuardedHTTP:
    """带权限检查的 HTTP 客户端。"""

    def __init__(self, guard: PermissionGuard, plugin_name: str):
        self.guard = guard
        self.plugin_name = plugin_name

    def request(self, method: str, url: str, **kwargs) -> Any:
        """发送请求。"""
        self.guard.enforce(self.plugin_name, "network.http")
        # 实际实现由宿主提供
        return None


# 全局实例
permission_guard = PermissionGuard()
