"""A7-A10 GUI 收尾模块（纯 Python，便于测试 & 后端职责）。

A7 多窗口/Tab/拖拽/快捷键
- MultiWindowManager：多窗口生命周期
- TabManager：tab 状态管理
- DragDropHandler：消息/文件拖放
- ShortcutManager：全局 + 自定义快捷键
- WindowStateManager：窗口大小/位置记忆
- SplitViewLayout：分屏视图

A8 系统集成
- SystemTray：托盘图标 + 菜单
- NotificationCenter：桌面通知 + 持久化
- HotkeySummoner：全局唤起热键
- AppMenu：应用菜单

A9 无障碍
- AccessibilitySettings：高对比度 / 字号 / 减少动画
- ScreenReaderHints：ARIA 标签 + 语义结构
- KeyboardNavigator：键盘焦点环 + 跳读

A10 国际化
- Locale：locale 文件加载 + t() 取词 + data-i18n 应用 + 格式化
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

__all__ = [
    # A7
    "WindowState",
    "MultiWindowManager",
    "TabManager",
    "DragDropHandler",
    "Shortcut",
    "ShortcutManager",
    "WindowStateManager",
    "SplitViewLayout",
    # A8
    "SystemTray",
    "TrayMenu",
    "Notification",
    "NotificationCenter",
    "HotkeySummoner",
    "AppMenu",
    # A9
    "AccessibilitySettings",
    "ScreenReaderHints",
    "KeyboardNavigator",
    # A10
    "Locale",
]


# ---------------------------------------------------------------------------
# A7 Multi-Window / Tab / Drag / Shortcuts
# ---------------------------------------------------------------------------


@dataclass
class WindowState:
    window_id: str
    x: int = 0
    y: int = 0
    width: int = 800
    height: int = 600
    is_maximized: bool = False
    is_minimized: bool = False


class MultiWindowManager:
    """多窗口生命周期管理。"""

    def __init__(self):
        self.windows: dict[str, WindowState] = {}

    def create(self, window_id: str, **attrs: Any) -> WindowState:
        state = WindowState(window_id=window_id, **attrs)
        self.windows[window_id] = state
        return state

    def close(self, window_id: str) -> bool:
        return self.windows.pop(window_id, None) is not None

    def get(self, window_id: str) -> WindowState | None:
        return self.windows.get(window_id)

    def list_ids(self) -> list[str]:
        return list(self.windows.keys())


class TabManager:
    """Tab 状态管理（顺序、激活、关闭）。"""

    def __init__(self, max_tabs: int = 10):
        self.max_tabs = max_tabs
        self._tabs: list[str] = []
        self._active: str | None = None

    def add(self, tab_id: str) -> bool:
        if len(self._tabs) >= self.max_tabs:
            return False
        self._tabs.append(tab_id)
        if self._active is None:
            self._active = tab_id
        return True

    def close(self, tab_id: str) -> bool:
        if tab_id not in self._tabs:
            return False
        idx = self._tabs.index(tab_id)
        self._tabs.remove(tab_id)
        if self._active == tab_id:
            self._active = self._tabs[min(idx, len(self._tabs) - 1)] if self._tabs else None
        return True

    def activate(self, tab_id: str) -> bool:
        if tab_id not in self._tabs:
            return False
        self._active = tab_id
        return True

    @property
    def active(self) -> str | None:
        return self._active

    def list(self) -> list[str]:
        return list(self._tabs)


class DragDropHandler:
    """拖放处理器（消息 + 文件）。"""

    def __init__(self):
        self._dropped_messages: list[dict[str, Any]] = []
        self._dropped_files: list[dict[str, Any]] = []

    def drop_message(self, source: str, target: str) -> None:
        self._dropped_messages.append({"source": source, "target": target})

    def drop_file(self, file_path: str, target: str) -> None:
        self._dropped_files.append({"file": file_path, "target": target})

    def history_messages(self) -> list[dict[str, Any]]:
        return list(self._dropped_messages)

    def history_files(self) -> list[dict[str, Any]]:
        return list(self._dropped_files)


@dataclass
class Shortcut:
    keys: str  # e.g. "Ctrl+K"
    name: str
    action: str
    enabled: bool = True
    is_global: bool = False


class ShortcutManager:
    """快捷键管理：检测冲突 + 注册。"""

    def __init__(self):
        self._shortcuts: dict[str, Shortcut] = {}

    def register(self, shortcut: Shortcut) -> bool:
        if shortcut.keys in self._shortcuts:
            # 冲突：返回 False，让调用方决定
            return False
        self._shortcuts[shortcut.keys] = shortcut
        return True

    def unregister(self, keys: str) -> bool:
        return self._shortcuts.pop(keys, None) is not None

    def disable(self, keys: str) -> None:
        if keys in self._shortcuts:
            self._shortcuts[keys].enabled = False

    def conflicts(self) -> list[tuple[str, str]]:
        """检测冲突：返回 [(keys, conflict_with_keys)] 列表。"""
        items = list(self._shortcuts.items())
        conflicts: list[tuple[str, str]] = []
        for i, (k1, s1) in enumerate(items):
            for k2, s2 in items[i + 1:]:
                if s1.is_global and s2.is_global and k1 == k2:
                    conflicts.append((k1, k2))
        return conflicts

    def get(self, keys: str) -> Shortcut | None:
        return self._shortcuts.get(keys)


@dataclass
class PersistedWindow:
    window_id: str
    x: int
    y: int
    width: int
    height: int
    is_maximized: bool = False


class WindowStateManager:
    """窗口状态记忆（大小/位置/最大化）。"""

    def __init__(self):
        self._states: dict[str, PersistedWindow] = {}

    def save(self, state: WindowState) -> None:
        self._states[state.window_id] = PersistedWindow(
            window_id=state.window_id,
            x=state.x, y=state.y,
            width=state.width, height=state.height,
            is_maximized=state.is_maximized,
        )

    def restore(self, window_id: str) -> PersistedWindow | None:
        return self._states.get(window_id)

    def clear(self, window_id: str) -> None:
        self._states.pop(window_id, None)


class SplitViewLayout:
    """分屏视图（左右/上下分割）。"""

    def __init__(self, orientation: Literal["horizontal", "vertical"] = "horizontal"):
        self.orientation = orientation
        self._panels: list[dict[str, Any]] = []

    def add_panel(self, panel_id: str, weight: float = 1.0) -> None:
        self._panels.append({"id": panel_id, "weight": weight})

    def remove_panel(self, panel_id: str) -> bool:
        for i, p in enumerate(self._panels):
            if p["id"] == panel_id:
                self._panels.pop(i)
                return True
        return False

    def panels(self) -> list[dict[str, Any]]:
        return list(self._panels)

    def normalize_weights(self) -> list[float]:
        total = sum(p["weight"] for p in self._panels)
        if total == 0:
            return [0.0 for _ in self._panels]
        return [p["weight"] / total for p in self._panels]


# ---------------------------------------------------------------------------
# A8 System Integration
# ---------------------------------------------------------------------------


@dataclass
class TrayMenuItem:
    label: str
    action: str
    enabled: bool = True


class SystemTray:
    """系统托盘（模拟实现）。"""

    def __init__(self):
        self._visible: bool = False
        self._icon: str | None = None
        self._tooltip: str = ""

    def show(self, icon: str = "default", tooltip: str = "Assistant") -> None:
        self._visible = True
        self._icon = icon
        self._tooltip = tooltip

    def hide(self) -> None:
        self._visible = False

    @property
    def visible(self) -> bool:
        return self._visible

    @property
    def icon(self) -> str | None:
        return self._icon

    @property
    def tooltip(self) -> str:
        return self._tooltip


class TrayMenu:
    """托盘菜单。"""

    def __init__(self):
        self._items: list[TrayMenuItem] = []

    def add(self, label: str, action: str, enabled: bool = True) -> None:
        self._items.append(TrayMenuItem(label=label, action=action, enabled=enabled))

    def remove(self, label: str) -> bool:
        for i, item in enumerate(self._items):
            if item.label == label:
                self._items.pop(i)
                return True
        return False

    def items(self) -> list[TrayMenuItem]:
        return list(self._items)

    def find_by_action(self, action: str) -> TrayMenuItem | None:
        for item in self._items:
            if item.action == action:
                return item
        return None


@dataclass
class Notification:
    title: str
    body: str
    severity: Literal["info", "warning", "error", "success"] = "info"
    timestamp: float = field(default_factory=lambda: datetime.now().timestamp())
    dismissed: bool = False


class NotificationCenter:
    """桌面通知中心（内存 + 持久化钩子）。"""

    def __init__(self, max_recent: int = 50):
        self._notifications: list[Notification] = []
        self._max_recent = max_recent

    def push(self, notification: Notification) -> None:
        self._notifications.append(notification)
        if len(self._notifications) > self._max_recent:
            self._notifications = self._notifications[-self._max_recent:]

    def dismiss(self, timestamp: float) -> bool:
        for n in self._notifications:
            if n.timestamp == timestamp and not n.dismissed:
                n.dismissed = True
                return True
        return False

    def active(self) -> list[Notification]:
        return [n for n in self._notifications if not n.dismissed]

    def all(self) -> list[Notification]:
        return list(self._notifications)


class HotkeySummoner:
    """全局唤起热键（Ctrl+Shift+A 之类）。"""

    def __init__(self, default_binding: str = "Ctrl+Shift+A"):
        self.binding = default_binding
        self._enabled: bool = False
        self._summon_count: int = 0

    def enable(self) -> None:
        self._enabled = True

    def disable(self) -> None:
        self._enabled = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    def summon(self) -> bool:
        if not self._enabled:
            return False
        self._summon_count += 1
        return True

    @property
    def summon_count(self) -> int:
        return self._summon_count


class AppMenu:
    """应用菜单（File/Edit/View/Help）。"""

    def __init__(self):
        self._menus: dict[str, list[dict[str, str]]] = {}

    def add_menu(self, name: str, items: list[dict[str, str]]) -> None:
        self._menus[name] = items

    def get_menu(self, name: str) -> list[dict[str, str]]:
        return list(self._menus.get(name, []))

    def find_item(self, menu: str, action: str) -> dict[str, str] | None:
        for item in self._menus.get(menu, []):
            if item.get("action") == action:
                return item
        return None


# ---------------------------------------------------------------------------
# A9 Accessibility
# ---------------------------------------------------------------------------


@dataclass
class AccessibilitySettings:
    high_contrast: bool = False
    font_scale: float = 1.0  # 1.0 - 2.0
    reduce_motion: bool = False
    screen_reader_hints: bool = True
    keyboard_only: bool = False

    def to_css_classes(self) -> list[str]:
        classes = []
        if self.high_contrast:
            classes.append("a11y-high-contrast")
        if self.reduce_motion:
            classes.append("a11y-reduce-motion")
        if self.font_scale != 1.0:
            classes.append(f"a11y-font-{int(self.font_scale * 100)}")
        if self.keyboard_only:
            classes.append("a11y-keyboard-only")
        return classes


class ScreenReaderHints:
    """为元素生成 ARIA 标签 + 语义结构提示。"""

    @staticmethod
    def chat_message_aria(role: str, index: int) -> dict[str, str]:
        return {
            "role": "article",
            "aria-label": f"Message {index} from {role}",
            "aria-posinset": str(index),
        }

    @staticmethod
    def button_aria(label: str, pressed: bool = False) -> dict[str, str]:
        attrs = {"aria-label": label, "role": "button"}
        if pressed:
            attrs["aria-pressed"] = "true"
        return attrs

    @staticmethod
    def nav_aria(label: str) -> dict[str, str]:
        return {"role": "navigation", "aria-label": label}

    @staticmethod
    def live_region(politeness: Literal["polite", "assertive"] = "polite") -> dict[str, str]:
        return {"aria-live": politeness, "aria-atomic": "true"}


class KeyboardNavigator:
    """键盘焦点导航：Tab 顺序 + 跳读标记。"""

    def __init__(self):
        self._focus_order: list[str] = []
        self._skip_links: list[dict[str, str]] = []

    def add_focusable(self, element_id: str) -> None:
        if element_id not in self._focus_order:
            self._focus_order.append(element_id)

    def remove_focusable(self, element_id: str) -> None:
        if element_id in self._focus_order:
            self._focus_order.remove(element_id)

    def next_focus(self, current: str) -> str | None:
        try:
            idx = self._focus_order.index(current)
            return self._focus_order[(idx + 1) % len(self._focus_order)]
        except ValueError:
            return None

    def prev_focus(self, current: str) -> str | None:
        try:
            idx = self._focus_order.index(current)
            return self._focus_order[(idx - 1) % len(self._focus_order)]
        except ValueError:
            return None

    def add_skip_link(self, target: str, label: str) -> None:
        self._skip_links.append({"target": target, "label": label})

    def skip_links(self) -> list[dict[str, str]]:
        return list(self._skip_links)


# ---------------------------------------------------------------------------
# A10 i18n
# ---------------------------------------------------------------------------


class Locale:
    """轻量 i18n 框架（不依赖第三方库）。

    使用方法：
    - load(locale, messages)
    - t(key, vars) → string
    - apply_to(root) → 扫描 data-i18n* 属性
    - format_date(ts) / format_number(n)
    - set_locale(locale) → 切换语言
    """

    MISSING_KEY_PREFIX = "[i18n]"

    def __init__(self, default_locale: str = "zh-CN", fallback_locale: str = "en-US"):
        self.default_locale = default_locale
        self.fallback_locale = fallback_locale
        self.locale = default_locale
        self.messages: dict[str, Any] = {}
        self.fallback_messages: dict[str, Any] = {}
        self.supported: list[str] = []
        self._messages_by_locale: dict[str, dict[str, Any]] = {}

    def register(self, locale: str, messages: dict[str, Any]) -> None:
        if locale not in self.supported:
            self.supported.append(locale)
        self._messages_by_locale[locale] = messages
        if locale == self.fallback_locale:
            self.fallback_messages = messages
        if locale == self.locale:
            self.messages = messages

    def load(self, locale: str, messages: dict[str, Any]) -> None:
        """直接加载 locale（同时更新 supported）。"""
        self.register(locale, messages)

    def set_locale(self, locale: str) -> bool:
        if locale not in self.supported:
            return False
        self.locale = locale
        # 切到新 locale 时同步 messages 缓存
        if locale in self._messages_by_locale:
            self.messages = self._messages_by_locale[locale]
        return True

    def t(self, key: str, vars: dict[str, Any] | None = None) -> str:
        raw = self._lookup(key, self.messages)
        if raw is None:
            raw = self._lookup(key, self.fallback_messages)
        if raw is None:
            return key
        return self._interpolate(str(raw), vars or {})

    def _lookup(self, key: str, messages: dict[str, Any]) -> Any | None:
        cur: Any = messages
        for part in key.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur

    def _interpolate(self, template: str, vars: dict[str, Any]) -> str:
        return re.sub(r"\{(\w+)\}", lambda m: str(vars.get(m.group(1), "{" + m.group(1) + "}")), template)

    def apply_to(self, elements: list[Any]) -> int:
        """对一组 DOM 节点应用 data-i18n* 属性。"""
        count = 0
        for el in elements:
            attrs = getattr(el, "attrs", {}) or {}
            if "data-i18n" in attrs:
                el.text = self.t(attrs["data-i18n"])
                count += 1
            if "data-i18n-placeholder" in attrs:
                el.placeholder = self.t(attrs["data-i18n-placeholder"])
                count += 1
            if "data-i18n-title" in attrs:
                el.title = self.t(attrs["data-i18n-title"])
                count += 1
            if "data-i18n-aria-label" in attrs:
                el.set_attribute("aria-label", self.t(attrs["data-i18n-aria-label"]))
                count += 1
        return count

    def format_date(self, ts: float, date_style: str = "medium", time_style: str = "short") -> str:
        try:
            from babel.dates import format_datetime

            return format_datetime(datetime.fromtimestamp(ts), locale=self.locale)
        except ImportError:
            # 回退：使用 strftime 按 locale 约定
            dt = datetime.fromtimestamp(ts)
            if self.locale.startswith("zh"):
                return f"{dt.year}年{dt.month}月{dt.day}日 {dt.hour:02d}:{dt.minute:02d}"
            return dt.strftime("%b %d, %Y %H:%M")

    def format_number(self, n: float) -> str:
        try:
            from babel.numbers import format_number

            return format_number(n, locale=self.locale)
        except ImportError:
            # 回退：locale 简单差异
            if self.locale.startswith("zh"):
                return f"{n:,}"
            return f"{n:,}"

    def missing_keys(self, expected_keys: list[str]) -> list[str]:
        """返回缺失的 key 列表。"""
        all_keys: list[str] = []

        def walk(prefix: str, node: Any) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    new_prefix = f"{prefix}.{k}" if prefix else k
                    if isinstance(v, dict):
                        walk(new_prefix, v)
                    else:
                        all_keys.append(new_prefix)

        walk("", self.messages)
        return [k for k in expected_keys if k not in all_keys]


def load_locales_from_files(zh_path: Path, en_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """从 JSON 文件加载 zh-CN 和 en-US。"""
    zh = json.loads(zh_path.read_text(encoding="utf-8"))
    en = json.loads(en_path.read_text(encoding="utf-8"))
    return zh, en


def keys_match(zh: dict[str, Any], en: dict[str, Any]) -> bool:
    """两个 locale 字典的键集合必须完全一致。"""

    def flat_keys(d: dict[str, Any]) -> set[str]:
        keys: set[str] = set()

        def walk(prefix: str, node: Any) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    new_prefix = f"{prefix}.{k}" if prefix else k
                    if isinstance(v, dict):
                        walk(new_prefix, v)
                    else:
                        keys.add(new_prefix)

        walk("", d)
        return keys

    return flat_keys(zh) == flat_keys(en)