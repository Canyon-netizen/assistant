"""插件存储。

插件专属存储实现。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

STORAGE_ROOT = Path(__file__).resolve().parents[4] / "data" / "plugin_data"
STORAGE_ROOT.mkdir(parents=True, exist_ok=True)


class PluginStorage:
    """插件存储实现。"""

    def __init__(self, plugin_name: str, quota_bytes: int = 5 * 1024 * 1024):
        self.plugin_name = plugin_name
        self.path = STORAGE_ROOT / f"{plugin_name}.json"
        self.quota_bytes = quota_bytes
        self._data: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        """加载数据。"""
        if self.path.exists():
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                logger.warning("插件存储损坏，已重置: %s", self.path)
        return {}

    def _flush(self) -> None:
        """保存数据。"""
        blob = json.dumps(self._data, ensure_ascii=False)
        if len(blob.encode("utf-8")) > self.quota_bytes:
            raise PermissionError(f"存储超出配额: {self.quota_bytes}B")
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(blob, encoding="utf-8")
        tmp.replace(self.path)

    def get(self, key: str, default: Any = None) -> Any:
        """获取值。"""
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        """设置值。"""
        self._data[key] = value
        self._flush()

    def delete(self, key: str) -> bool:
        """删除值。"""
        existed = key in self._data
        self._data.pop(key, None)
        self._flush()
        return existed

    def keys(self) -> List[str]:
        """获取所有键。"""
        return sorted(self._data)

    def size_bytes(self) -> int:
        """获取存储大小。"""
        return len(json.dumps(self._data, ensure_ascii=False).encode("utf-8"))

    def clear(self) -> None:
        """清空存储。"""
        self._data.clear()
        self._flush()

    def to_dict(self) -> Dict[str, Any]:
        """导出为字典。"""
        return dict(self._data)


class StorageManager:
    """存储管理器。"""

    def __init__(self):
        self._storages: Dict[str, PluginStorage] = {}

    def get_storage(self, plugin_name: str, quota_bytes: int = 5 * 1024 * 1024) -> PluginStorage:
        """获取或创建插件存储。"""
        if plugin_name not in self._storages:
            self._storages[plugin_name] = PluginStorage(plugin_name, quota_bytes)
        return self._storages[plugin_name]

    def delete_storage(self, plugin_name: str) -> bool:
        """删除插件存储。"""
        if plugin_name in self._storages:
            del self._storages[plugin_name]
            path = STORAGE_ROOT / f"{plugin_name}.json"
            if path.exists():
                path.unlink()
                return True
        return False


# 全局实例
storage_manager = StorageManager()
