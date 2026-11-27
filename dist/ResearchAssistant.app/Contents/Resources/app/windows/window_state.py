"""app.windows.window_state — 窗口状态持久化（位置/尺寸/最大化）。"""
from __future__ import annotations
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_X = 100
DEFAULT_Y = 100
DEFAULT_WIDTH = 1100
DEFAULT_HEIGHT = 750


@dataclass
class WindowState:
    """窗口状态数据类。"""
    x: int = DEFAULT_X
    y: int = DEFAULT_Y
    width: int = DEFAULT_WIDTH
    height: int = DEFAULT_HEIGHT
    is_maximized: bool = False
    is_fullscreen: bool = False
    is_minimized: bool = False
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "is_maximized": self.is_maximized,
            "is_fullscreen": self.is_fullscreen,
            "is_minimized": self.is_minimized,
            "extra": self.extra,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WindowState":
        """从字典创建。"""
        return cls(
            x=data.get("x", DEFAULT_X),
            y=data.get("y", DEFAULT_Y),
            width=data.get("width", DEFAULT_WIDTH),
            height=data.get("height", DEFAULT_HEIGHT),
            is_maximized=data.get("is_maximized", False),
            is_fullscreen=data.get("is_fullscreen", False),
            is_minimized=data.get("is_minimized", False),
            extra=data.get("extra", {}),
        )


class WindowStateManager:
    """窗口状态管理器：保存/恢复窗口位置和尺寸。"""

    def __init__(self, state_dir: Optional[Path] = None) -> None:
        if state_dir is None:
            state_dir = Path(__file__).resolve().parent.parent / "data"
        self._state_file = state_dir / "window_states.json"
        self._state_dir = state_dir
        self._state_dir.mkdir(parents=True, exist_ok=True)

    def save(self, window_id: str, state: WindowState) -> bool:
        """保存窗口状态。"""
        all_states = self._load_all()
        all_states[window_id] = state.to_dict()
        return self._save_all(all_states)

    def load(self, window_id: str) -> Optional[WindowState]:
        """加载窗口状态。"""
        all_states = self._load_all()
        data = all_states.get(window_id)
        if data is None:
            return None
        return WindowState.from_dict(data)

    def delete(self, window_id: str) -> bool:
        """删除窗口状态。"""
        all_states = self._load_all()
        if window_id in all_states:
            del all_states[window_id]
            return self._save_all(all_states)
        return True

    def clear(self) -> bool:
        """清空所有窗口状态。"""
        return self._save_all({})

    def _load_all(self) -> Dict[str, Any]:
        """加载所有状态。"""
        try:
            if self._state_file.exists():
                return json.loads(self._state_file.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[window_state] load failed: {e}")
        return {}

    def _save_all(self, states: Dict[str, Any]) -> bool:
        """保存所有状态。"""
        try:
            self._state_file.write_text(
                json.dumps(states, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
            return True
        except Exception as e:
            print(f"[window_state] save failed: {e}")
            return False


# 全局实例
_state_manager: Optional[WindowStateManager] = None


def get_state_manager() -> WindowStateManager:
    """获取全局状态管理器。"""
    global _state_manager
    if _state_manager is None:
        _state_manager = WindowStateManager()
    return _state_manager
