"""插件存储配额管理。

实现插件存储配额限制。
"""
from __future__ import annotations

from typing import Dict, Optional


class StorageQuota:
    """存储配额。"""

    DEFAULT_QUOTA = 5 * 1024 * 1024  # 5MB
    MAX_QUOTA = 100 * 1024 * 1024  # 100MB

    def __init__(self, plugin_name: str, quota_bytes: int = DEFAULT_QUOTA):
        self.plugin_name = plugin_name
        self.quota_bytes = min(quota_bytes, self.MAX_QUOTA)

    def check(self, current_size: int, add_size: int = 0) -> bool:
        """检查是否超出配额。"""
        return (current_size + add_size) <= self.quota_bytes


class QuotaManager:
    """配额管理器。"""

    def __init__(self):
        self._quotas: Dict[str, StorageQuota] = {}

    def set_quota(self, plugin_name: str, quota_bytes: int) -> None:
        """设置插件配额。"""
        self._quotas[plugin_name] = StorageQuota(plugin_name, quota_bytes)

    def get_quota(self, plugin_name: str) -> StorageQuota:
        """获取插件配额。"""
        if plugin_name not in self._quotas:
            self._quotas[plugin_name] = StorageQuota(plugin_name)
        return self._quotas[plugin_name]

    def check(self, plugin_name: str, current_size: int, add_size: int = 0) -> bool:
        """检查配额。"""
        quota = self.get_quota(plugin_name)
        return quota.check(current_size, add_size)

    def remove_quota(self, plugin_name: str) -> bool:
        """移除配额。"""
        if plugin_name in self._quotas:
            del self._quotas[plugin_name]
            return True
        return False


# 全局实例
quota_manager = QuotaManager()
