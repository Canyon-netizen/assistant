"""app.windows — 多窗口管理模块。

包含：
- multi_window: 多窗口管理
- window_state: 窗口状态持久化
- floating_panel: 浮动面板
- snapshot: 窗口快照
"""
from app.windows.multi_window import MultiWindowManager, get_window_manager
from app.windows.window_state import WindowState, WindowStateManager, get_state_manager
from app.windows.floating_panel import FloatingPanelConfig, FloatingPanelManager, get_floating_panel_manager
from app.windows.snapshot import WindowSnapshot, SnapshotManager, get_snapshot_manager

__all__ = [
    "MultiWindowManager",
    "get_window_manager",
    "WindowState",
    "WindowStateManager",
    "get_state_manager",
    "FloatingPanelConfig",
    "FloatingPanelManager",
    "get_floating_panel_manager",
    "WindowSnapshot",
    "SnapshotManager",
    "get_snapshot_manager",
]
