"""app.windows.multi_window — 多窗口管理。

- 主窗口/设置/历史/调试独立窗口
- 窗口生命周期管理
- 跨窗口通信
"""
from __future__ import annotations
import json
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional

# PyWebView 窗口对象的类型标注（实际是 webview.Window）
Window = Any


class MultiWindowManager:
    """多窗口管理器。"""

    # 窗口类型常量
    MAIN = "main"
    SETTINGS = "settings"
    HISTORY = "history"
    DEBUG = "debug"

    def __init__(self) -> None:
        self._windows: Dict[str, Window] = {}
        self._callbacks: Dict[str, Callable] = {}
        self._lock = threading.Lock()
        self._state_file = Path(__file__).resolve().parent.parent / "data" / "window_layouts.json"
        self._ensure_data_dir()

    def _ensure_data_dir(self) -> None:
        """确保数据目录存在。"""
        self._state_file.parent.mkdir(parents=True, exist_ok=True)

    def register_window(self, window_type: str, window: Window) -> None:
        """注册窗口实例。"""
        with self._lock:
            self._windows[window_type] = window

    def unregister_window(self, window_type: str) -> None:
        """注销窗口实例。"""
        with self._lock:
            self._windows.pop(window_type, None)

    def get_window(self, window_type: str) -> Optional[Window]:
        """获取窗口实例。"""
        with self._lock:
            return self._windows.get(window_type)

    def show_window(self, window_type: str) -> bool:
        """显示指定窗口。"""
        with self._lock:
            window = self._windows.get(window_type)
        if window is None:
            return False
        try:
            window.show()
            window.restore()
            return True
        except Exception as e:
            print(f"[multi_window] show_window({window_type}) failed: {e}")
            return False

    def hide_window(self, window_type: str) -> bool:
        """隐藏指定窗口。"""
        with self._lock:
            window = self._windows.get(window_type)
        if window is None:
            return False
        try:
            window.hide()
            return True
        except Exception as e:
            print(f"[multi_window] hide_window({window_type}) failed: {e}")
            return False

    def close_window(self, window_type: str) -> bool:
        """关闭指定窗口。"""
        with self._lock:
            window = self._windows.pop(window_type, None)
        if window is None:
            return False
        try:
            window.destroy()
            return True
        except Exception as e:
            print(f"[multi_window] close_window({window_type}) failed: {e}")
            return False

    def close_all(self) -> None:
        """关闭所有窗口。"""
        with self._lock:
            windows = list(self._windows.items())
        for window_type, window in windows:
            try:
                window.destroy()
            except Exception as e:
                print(f"[multi_window] close {window_type} failed: {e}")
        with self._lock:
            self._windows.clear()

    def set_callback(self, event: str, callback: Callable) -> None:
        """设置窗口事件回调。"""
        self._callbacks[event] = callback

    def trigger_callback(self, event: str, *args: Any, **kwargs: Any) -> None:
        """触发窗口事件回调。"""
        callback = self._callbacks.get(event)
        if callback is not None:
            try:
                callback(*args, **kwargs)
            except Exception as e:
                print(f"[multi_window] callback {event} failed: {e}")

    def save_layouts(self) -> None:
        """保存所有窗口布局。"""
        layouts = {}
        for window_type, window in self._windows.items():
            try:
                # 尝试获取窗口位置和尺寸（PyWebView 兼容方式）
                # 注意：PyWebView 的窗口位置获取是有限制的
                layouts[window_type] = {
                    "type": window_type,
                    "exists": True,
                }
            except Exception:
                layouts[window_type] = {"type": window_type, "exists": True}
        try:
            self._state_file.write_text(json.dumps(layouts, ensure_ascii=False, indent=2))
        except Exception as e:
            print(f"[multi_window] save_layouts failed: {e}")

    def load_layouts(self) -> Dict[str, Any]:
        """加载窗口布局。"""
        try:
            if self._state_file.exists():
                return json.loads(self._state_file.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[multi_window] load_layouts failed: {e}")
        return {}

    @property
    def window_types(self) -> list[str]:
        """返回所有已注册的窗口类型。"""
        with self._lock:
            return list(self._windows.keys())


# 全局实例
_manager: Optional[MultiWindowManager] = None
_manager_lock = threading.Lock()


def get_window_manager() -> MultiWindowManager:
    """获取全局窗口管理器实例。"""
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = MultiWindowManager()
        return _manager
