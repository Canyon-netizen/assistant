"""插件权限清单。

定义插件可以请求的权限。
"""
from __future__ import annotations

from typing import Dict, List, Set


class PermissionType:
    """权限类型常量。"""

    # 存储权限
    STORAGE_READ = "storage.read"
    STORAGE_WRITE = "storage.write"

    # 网络权限
    NETWORK_HTTP = "network.http"
    NETWORK_WEBSOCKET = "network.websocket"

    # 文件系统权限
    FILESYSTEM_READ = "filesystem.read"
    FILESYSTEM_WRITE = "filesystem.write"

    # 系统权限
    SYSTEM_EXEC = "system.exec"
    SYSTEM_ENV = "system.env"

    # UI 权限
    UI_MENU = "ui.menu"
    UI_PANEL = "ui.panel"
    UI_DIALOG = "ui.dialog"


# 所有可用的权限及其默认值
AVAILABLE_PERMISSIONS: Dict[str, Dict] = {
    PermissionType.STORAGE_READ: {
        "description": "读取插件存储的数据",
        "default_scope": "plugin-data/*",
    },
    PermissionType.STORAGE_WRITE: {
        "description": "写入插件存储的数据",
        "default_scope": "plugin-data/*",
    },
    PermissionType.NETWORK_HTTP: {
        "description": "发送 HTTP 请求",
        "default_scope": "*",
    },
    PermissionType.NETWORK_WEBSOCKET: {
        "description": "建立 WebSocket 连接",
        "default_scope": "*",
    },
    PermissionType.FILESYSTEM_READ: {
        "description": "读取文件系统",
        "default_scope": "plugin-data/*",
    },
    PermissionType.FILESYSTEM_WRITE: {
        "description": "写入文件系统",
        "default_scope": "plugin-data/*",
    },
    PermissionType.SYSTEM_EXEC: {
        "description": "执行系统命令",
        "default_scope": "",
    },
    PermissionType.SYSTEM_ENV: {
        "description": "读取环境变量",
        "default_scope": "*",
    },
    PermissionType.UI_MENU: {
        "description": "添加菜单项",
        "default_scope": "",
    },
    PermissionType.UI_PANEL: {
        "description": "添加面板",
        "default_scope": "",
    },
    PermissionType.UI_DIALOG: {
        "description": "显示对话框",
        "default_scope": "",
    },
}


class PermissionManifest:
    """权限清单。"""

    def __init__(self):
        self._permissions: Set[str] = set()

    def add(self, permission: str, scope: str = "*") -> None:
        """添加权限。"""
        self._permissions.add(permission)

    def has(self, permission: str) -> bool:
        """检查是否有权限。"""
        return permission in self._permissions

    def list_all(self) -> List[str]:
        """列出所有权限。"""
        return list(self._permissions)


def validate_permission_name(name: str) -> bool:
    """验证权限名称是否有效。"""
    return name in AVAILABLE_PERMISSIONS


def get_permission_description(name: str) -> str:
    """获取权限描述。"""
    return AVAILABLE_PERMISSIONS.get(name, {}).get("description", "")


def get_default_scope(permission: str) -> str:
    """获取权限的默认范围。"""
    return AVAILABLE_PERMISSIONS.get(permission, {}).get("default_scope", "*")
