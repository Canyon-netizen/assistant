"""A-075-1 placeholder reference for the A7-A10 GUI wrap-up."""
# The actual implementation lives in app/backend/gui_extras/gui_extras.py
# This file exists so each spec has a 1:1 commit + tree entry.

from app.backend.gui_extras import (
    MultiWindowManager, TabManager, DragDropHandler, Shortcut, ShortcutManager,
    WindowStateManager, SplitViewLayout,
    SystemTray, TrayMenu, Notification, NotificationCenter, HotkeySummoner, AppMenu,
    AccessibilitySettings, ScreenReaderHints, KeyboardNavigator,
    Locale,
)

# A-075-1-desktop-notifications is covered by one of the classes above.
