"""app.shortcuts — 快捷键模块。

包含：
- global_hotkey: 全局热键
- shortcut_editor: 快捷键编辑器
- chord: 组合键
- profile_switcher: Profile 切换
"""
from app.shortcuts.global_hotkey import GlobalHotkeyManager, get_hotkey_manager
from app.shortcuts.shortcut_editor import Shortcut, ShortcutEditor, get_shortcut_editor
from app.shortcuts.chord import ChordDefinition, ChordManager, get_chord_manager
from app.shortcuts.profile_switcher import Profile, ProfileSwitcher, get_profile_switcher

__all__ = [
    "GlobalHotkeyManager",
    "get_hotkey_manager",
    "Shortcut",
    "ShortcutEditor",
    "get_shortcut_editor",
    "ChordDefinition",
    "ChordManager",
    "get_chord_manager",
    "Profile",
    "ProfileSwitcher",
    "get_profile_switcher",
]
