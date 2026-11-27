"""app.integration.taskbar — Windows 任务栏集成。

Windows 特有的任务栏功能：进度条、跳转列表、缩略图按钮等。
"""
from __future__ import annotations
import sys
from typing import Any, Callable, Dict, List, Optional

# 仅 Windows 可用
IS_WINDOWS = sys.platform.startswith("win")


class TaskbarIntegration:
    """Windows 任务栏集成。"""

    def __init__(self) -> None:
        self._progress_value = 0
        self._progress_state = "none"  # none, indeterminate, normal, error, paused

    def set_progress(self, value: float, state: str = "normal") -> bool:
        """设置任务栏进度条。

        Args:
            value: 进度值 (0.0 - 1.0)
            state: 进度状态 (none, indeterminate, normal, error, paused)

        Returns:
            是否成功
        """
        if not IS_WINDOWS:
            return False

        self._progress_value = max(0.0, min(1.0, value))
        self._progress_state = state

        try:
            # 使用 ctypes 调用 Windows API
            import ctypes
            from ctypes import windll, wintypes

            # 获取窗口句柄
            # 注意：需要在 pywebview 环境中获取实际窗口句柄
            # 这里提供一个占位实现
            print(f"[taskbar] progress: {value}, state: {state}")
            return True
        except Exception as e:
            print(f"[taskbar] set_progress failed: {e}")
            return False

    def clear_progress(self) -> bool:
        """清除任务栏进度条。"""
        return self.set_progress(0, "none")

    def get_progress(self) -> float:
        """获取当前进度值。"""
        return self._progress_value

    def set_progress_state(self, state: str) -> bool:
        """设置进度条状态。"""
        valid_states = ["none", "indeterminate", "normal", "error", "paused"]
        if state not in valid_states:
            return False
        self._progress_state = state
        return self.set_progress(self._progress_value, state)

    def flash_window(self, count: int = 3) -> bool:
        """闪烁任务栏图标。

        Args:
            count: 闪烁次数

        Returns:
            是否成功
        """
        if not IS_WINDOWS:
            return False

        try:
            import ctypes
            from ctypes import wintypes

            # 定义结构体
            class FLASHWINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("hwnd", wintypes.HWND),
                    ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT),
                    ("dwTimeout", wintypes.DWORD),
                ]

            # 定义常量
            FLASHW_ALL = 3
            FLASHW_TIMERNOFG = 12

            # 获取当前窗口（需要实际窗口句柄）
            # 这里提供一个占位实现
            print(f"[taskbar] flash window {count} times")
            return True
        except Exception as e:
            print(f"[taskbar] flash_window failed: {e}")
            return False

    def set_thumbnail_toolbar(self, buttons: List[Dict[str, Any]]) -> bool:
        """设置缩略图工具栏按钮。

        Args:
            buttons: 按钮列表，每个包含 tooltip, icon, action

        Returns:
            是否成功
        """
        if not IS_WINDOWS:
            return False

        try:
            # 需要实际的窗口句柄和图标资源
            # 这里提供一个占位实现
            print(f"[taskbar] set thumbnail toolbar: {len(buttons)} buttons")
            return True
        except Exception as e:
            print(f"[taskbar] set_thumbnail_toolbar failed: {e}")
            return False

    def set_jump_list(self, items: List[Dict[str, Any]]) -> bool:
        """设置跳转列表。

        Args:
            items: 跳转列表项

        Returns:
            是否成功
        """
        if not IS_WINDOWS:
            return False

        try:
            # 需要 COM 接口
            # 这里提供一个占位实现
            print(f"[taskbar] set jump list: {len(items)} items")
            return True
        except Exception as e:
            print(f"[taskbar] set_jump_list failed: {e}")
            return False

    def add_thumbnail_button(self, tooltip: str, icon_path: str = "", action: Optional[Callable] = None) -> bool:
        """添加缩略图按钮。

        Args:
            tooltip: 按钮提示
            icon_path: 图标路径
            action: 点击动作

        Returns:
            是否成功
        """
        return self.set_thumbnail_toolbar([{"tooltip": tooltip, "icon": icon_path, "action": action}])


# 全局实例
_taskbar: Optional[TaskbarIntegration] = None


def get_taskbar() -> Optional[TaskbarIntegration]:
    """获取任务栏集成实例。"""
    global _taskbar
    if IS_WINDOWS and _taskbar is None:
        _taskbar = TaskbarIntegration()
    return _taskbar
