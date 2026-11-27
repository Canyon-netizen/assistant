"""app.windows.snapshot — 窗口快照（保存/恢复整个布局）。

保存窗口位置、尺寸、Tab 状态、浮动面板等完整布局。
"""
from __future__ import annotations
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SNAPSHOT_FILE = Path(__file__).resolve().parents[2] / "data" / "window_snapshots.json"


@dataclass
class WindowSnapshot:
    """窗口快照。"""
    name: str
    description: str = ""
    windows: Dict[str, Any] = field(default_factory=dict)  # 窗口类型 -> 位置/尺寸
    floating_panels: Dict[str, Any] = field(default_factory=dict)
    tabs: List[Dict[str, Any]] = field(default_factory=list)
    is_active: bool = False
    created_at: float = 0


class SnapshotManager:
    """快照管理器：保存/恢复整个窗口布局。"""

    def __init__(self, snapshot_file: Optional[Path] = None) -> None:
        self._file = snapshot_file or SNAPSHOT_FILE
        self._snapshots: Dict[str, WindowSnapshot] = {}
        self._active_snapshot_name: Optional[str] = None
        self._change_callbacks: List[Callable] = []
        self._ensure_data_dir()
        self._load()

    def _ensure_data_dir(self) -> None:
        """确保数据目录存在。"""
        self._file.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> None:
        """加载快照配置。"""
        try:
            if self._file.exists():
                data = json.loads(self._file.read_text(encoding="utf-8"))
                for name, item in data.items():
                    self._snapshots[name] = WindowSnapshot(
                        name=name,
                        description=item.get("description", ""),
                        windows=item.get("windows", {}),
                        floating_panels=item.get("floating_panels", {}),
                        tabs=item.get("tabs", []),
                        is_active=item.get("is_active", False),
                        created_at=item.get("created_at", 0),
                    )
                    if self._snapshots[name].is_active:
                        self._active_snapshot_name = name
        except Exception as e:
            print(f"[snapshot] load failed: {e}")

    def save(self) -> bool:
        """保存快照配置。"""
        data = {}
        for name, snapshot in self._snapshots.items():
            data[name] = {
                "description": snapshot.description,
                "windows": snapshot.windows,
                "floating_panels": snapshot.floating_panels,
                "tabs": snapshot.tabs,
                "is_active": snapshot.is_active,
                "created_at": snapshot.created_at,
            }
        try:
            self._file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except Exception as e:
            print(f"[snapshot] save failed: {e}")
            return False

    def create(self, name: str, description: str = "", windows: Optional[Dict[str, Any]] = None,
               floating_panels: Optional[Dict[str, Any]] = None, tabs: Optional[List[Dict[str, Any]]] = None) -> bool:
        """创建快照。"""
        import time
        if name in self._snapshots:
            return False  # 已存在

        snapshot = WindowSnapshot(
            name=name,
            description=description,
            windows=windows or {},
            floating_panels=floating_panels or {},
            tabs=tabs or [],
            created_at=time.time(),
        )
        self._snapshots[name] = snapshot
        self.save()
        self._notify_change("create", name)
        return True

    def get(self, name: str) -> Optional[WindowSnapshot]:
        """获取快照。"""
        return self._snapshots.get(name)

    def get_all(self) -> List[WindowSnapshot]:
        """获取所有快照。"""
        return list(self._snapshots.values())

    def get_active(self) -> Optional[WindowSnapshot]:
        """获取当前激活的快照。"""
        if self._active_snapshot_name:
            return self._snapshots.get(self._active_snapshot_name)
        return None

    def update(self, name: str, description: str = "", windows: Optional[Dict[str, Any]] = None,
               floating_panels: Optional[Dict[str, Any]] = None, tabs: Optional[List[Dict[str, Any]]] = None) -> bool:
        """更新快照。"""
        if name not in self._snapshots:
            return False
        snapshot = self._snapshots[name]
        if description:
            snapshot.description = description
        if windows is not None:
            snapshot.windows = windows
        if floating_panels is not None:
            snapshot.floating_panels = floating_panels
        if tabs is not None:
            snapshot.tabs = tabs
        self.save()
        self._notify_change("update", name)
        return True

    def delete(self, name: str) -> bool:
        """删除快照。"""
        if name not in self._snapshots:
            return True
        # 如果删除的是当前激活的，取消激活
        if self._active_snapshot_name == name:
            self._active_snapshot_name = None
        del self._snapshots[name]
        self.save()
        self._notify_change("delete", name)
        return True

    def apply(self, name: str) -> Optional[WindowSnapshot]:
        """应用快照（返回快照数据供前端使用）。"""
        snapshot = self._snapshots.get(name)
        if not snapshot:
            return None

        # 取消所有激活状态
        for s in self._snapshots.values():
            s.is_active = False

        # 激活目标快照
        snapshot.is_active = True
        self._active_snapshot_name = name
        self.save()
        self._notify_change("apply", name)
        return snapshot

    def add_change_callback(self, callback: Callable) -> None:
        """添加变更回调。"""
        self._change_callbacks.append(callback)

    def _notify_change(self, event: str, name: str) -> None:
        """通知变更。"""
        for callback in self._change_callbacks:
            try:
                callback(event, name)
            except Exception as e:
                print(f"[snapshot] callback error: {e}")

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（供前端使用）。"""
        return {
            "active": self._active_snapshot_name,
            "snapshots": {
                name: {
                    "description": s.description,
                    "created_at": s.created_at,
                    "is_active": s.is_active,
                }
                for name, s in self._snapshots.items()
            },
        }

    def capture_current(self, name: str, description: str = "", window_states: Optional[Dict[str, Any]] = None,
                       panel_states: Optional[Dict[str, Any]] = None, tab_states: Optional[List[Dict[str, Any]]] = None) -> bool:
        """捕获当前窗口布局为快照。"""
        # 如果已存在则更新
        if name in self._snapshots:
            return self.update(name, description, window_states, panel_states, tab_states)
        return self.create(name, description, window_states, panel_states, tab_states)


# 全局实例
_manager: Optional[SnapshotManager] = None


def get_snapshot_manager() -> SnapshotManager:
    """获取全局快照管理器。"""
    global _manager
    if _manager is None:
        _manager = SnapshotManager()
    return _manager
