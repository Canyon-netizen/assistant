"""工作流上下文存储。

用于在执行过程中存储和传递上下文数据。
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional


@dataclass
class ContextStore:
    """线程安全的上下文存储。"""

    _data: Dict[str, Any] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def set(self, key: str, value: Any) -> None:
        """设置值。"""
        with self._lock:
            self._data[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        """获取值。"""
        with self._lock:
            return self._data.get(key, default)

    def delete(self, key: str) -> bool:
        """删除值。"""
        with self._lock:
            if key in self._data:
                del self._data[key]
                return True
            return False

    def has(self, key: str) -> bool:
        """检查键是否存在。"""
        with self._lock:
            return key in self._data

    def keys(self) -> list:
        """获取所有键。"""
        with self._lock:
            return list(self._data.keys())

    def clear(self) -> None:
        """清空所有数据。"""
        with self._lock:
            self._data.clear()

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        with self._lock:
            return dict(self._data)

    def update(self, data: Dict[str, Any]) -> None:
        """批量更新。"""
        with self._lock:
            self._data.update(data)


class WorkflowContextStore:
    """工作流级别的上下文存储管理器。"""

    def __init__(self, storage_dir: Optional[Path] = None):
        self.storage_dir = storage_dir or Path(__file__).resolve().parents[2] / "data" / "workflow_context"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._stores: Dict[str, ContextStore] = {}
        self._current: Optional[str] = None

    def create_execution_context(self, execution_id: str) -> ContextStore:
        """为执行创建新的上下文存储。"""
        store = ContextStore()
        self._stores[execution_id] = store
        return store

    def get_execution_context(self, execution_id: str) -> Optional[ContextStore]:
        """获取执行上下文。"""
        return self._stores.get(execution_id)

    def delete_execution_context(self, execution_id: str) -> bool:
        """删除执行上下文。"""
        if execution_id in self._stores:
            del self._stores[execution_id]
            return True
        return False

    def set_current(self, execution_id: str) -> None:
        """设置当前执行的上下文。"""
        self._current = execution_id

    def get_current(self) -> Optional[ContextStore]:
        """获取当前执行的上下文。"""
        if self._current:
            return self._stores.get(self._current)
        return None

    def persist(self, execution_id: str) -> None:
        """持久化上下文到磁盘。"""
        store = self._stores.get(execution_id)
        if not store:
            return
        path = self.storage_dir / f"{execution_id}.json"
        path.write_text(
            json.dumps(store.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

    def load(self, execution_id: str) -> Optional[ContextStore]:
        """从磁盘加载上下文。"""
        path = self.storage_dir / f"{execution_id}.json"
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            store = ContextStore()
            store.update(data)
            self._stores[execution_id] = store
            return store
        except (json.JSONDecodeError, OSError):
            return None


# 全局单例
context_store = WorkflowContextStore()
