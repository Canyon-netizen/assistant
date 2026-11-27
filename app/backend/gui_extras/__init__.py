"""GUI 收尾（A7-A10）模块聚合导出。"""

from .gui_extras import (
    # A7
    WindowState,
    MultiWindowManager,
    TabManager,
    DragDropHandler,
    Shortcut,
    ShortcutManager,
    WindowStateManager,
    SplitViewLayout,
    # A8
    SystemTray,
    TrayMenu,
    TrayMenuItem,
    Notification,
    NotificationCenter,
    HotkeySummoner,
    AppMenu,
    # A9
    AccessibilitySettings,
    ScreenReaderHints,
    KeyboardNavigator,
    # A10
    Locale,
    load_locales_from_files,
    keys_match,
)

__all__ = [
    "WindowState",
    "MultiWindowManager",
    "TabManager",
    "DragDropHandler",
    "Shortcut",
    "ShortcutManager",
    "WindowStateManager",
    "SplitViewLayout",
    "SystemTray",
    "TrayMenu",
    "TrayMenuItem",
    "Notification",
    "NotificationCenter",
    "HotkeySummoner",
    "AppMenu",
    "AccessibilitySettings",
    "ScreenReaderHints",
    "KeyboardNavigator",
    "Locale",
    "load_locales_from_files",
    "keys_match",
]