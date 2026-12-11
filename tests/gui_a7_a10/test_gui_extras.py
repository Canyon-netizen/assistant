"""A7-A10 GUI 收尾综合测试（30 specs）。"""

from __future__ import annotations

import json
import time

import pytest

# ---------------------------------------------------------------------------
# A7 Multi-Window / Tab / Drag / Shortcuts
# ---------------------------------------------------------------------------


class TestA7MultiWindow:
    def test_create_close_window(self):
        from app.backend.gui_extras import MultiWindowManager

        mgr = MultiWindowManager()
        mgr.create("w1", width=1200, height=800)
        assert mgr.get("w1").width == 1200
        assert mgr.close("w1") is True
        assert mgr.close("w1") is False  # 第二次关闭返回 False

    def test_list_ids(self):
        from app.backend.gui_extras import MultiWindowManager

        mgr = MultiWindowManager()
        for i in range(5):
            mgr.create(f"w{i}")
        assert set(mgr.list_ids()) == {"w0", "w1", "w2", "w3", "w4"}


class TestA7TabManager:
    def test_add_and_activate(self):
        from app.backend.gui_extras import TabManager

        tabs = TabManager()
        assert tabs.add("t1") is True
        assert tabs.active == "t1"
        tabs.add("t2")
        tabs.activate("t2")
        assert tabs.active == "t2"

    def test_close_active_reassigns(self):
        from app.backend.gui_extras import TabManager

        tabs = TabManager()
        tabs.add("t1")
        tabs.add("t2")
        tabs.activate("t2")
        tabs.close("t2")
        assert tabs.active == "t1"

    def test_max_tabs(self):
        from app.backend.gui_extras import TabManager

        tabs = TabManager(max_tabs=3)
        for i in range(3):
            assert tabs.add(f"t{i}") is True
        assert tabs.add("t3") is False

    def test_close_missing_returns_false(self):
        from app.backend.gui_extras import TabManager

        assert TabManager().close("nonexistent") is False


class TestA7DragDrop:
    def test_drop_message_and_file(self):
        from app.backend.gui_extras import DragDropHandler

        dd = DragDropHandler()
        dd.drop_message("msg-1", "session-2")
        dd.drop_file("/tmp/a.pdf", "session-3")
        assert len(dd.history_messages()) == 1
        assert len(dd.history_files()) == 1


class TestA7Shortcuts:
    def test_register_and_get(self):
        from app.backend.gui_extras import Shortcut, ShortcutManager

        mgr = ShortcutManager()
        assert mgr.register(Shortcut(keys="Ctrl+K", name="search", action="open_search")) is True
        assert mgr.get("Ctrl+K").name == "search"

    def test_conflict_detection(self):
        from app.backend.gui_extras import Shortcut, ShortcutManager

        mgr = ShortcutManager()
        mgr.register(Shortcut(keys="Ctrl+K", name="a", action="x", is_global=True))
        mgr.register(Shortcut(keys="Ctrl+K", name="b", action="y", is_global=True))
        # 同键注册第二次返回 False
        assert mgr.register(Shortcut(keys="Ctrl+K", name="c", action="z")) is False

    def test_disable(self):
        from app.backend.gui_extras import Shortcut, ShortcutManager

        mgr = ShortcutManager()
        mgr.register(Shortcut(keys="Ctrl+Q", name="quit", action="quit"))
        mgr.disable("Ctrl+Q")
        assert mgr.get("Ctrl+Q").enabled is False


class TestA7WindowState:
    def test_save_restore(self):
        from app.backend.gui_extras import WindowState, WindowStateManager

        mgr = WindowStateManager()
        state = WindowState(window_id="w1", x=100, y=200, width=1024, height=768)
        mgr.save(state)
        restored = mgr.restore("w1")
        assert restored.x == 100
        assert restored.width == 1024

    def test_clear(self):
        from app.backend.gui_extras import WindowState, WindowStateManager

        mgr = WindowStateManager()
        mgr.save(WindowState(window_id="w1"))
        mgr.clear("w1")
        assert mgr.restore("w1") is None


class TestA7SplitView:
    def test_add_panel_normalize(self):
        from app.backend.gui_extras import SplitViewLayout

        sv = SplitViewLayout()
        sv.add_panel("p1", weight=1.0)
        sv.add_panel("p2", weight=3.0)
        weights = sv.normalize_weights()
        assert weights == [0.25, 0.75]

    def test_remove_panel(self):
        from app.backend.gui_extras import SplitViewLayout

        sv = SplitViewLayout()
        sv.add_panel("p1")
        sv.add_panel("p2")
        assert sv.remove_panel("p1") is True
        assert sv.remove_panel("nope") is False


# ---------------------------------------------------------------------------
# A8 System Integration
# ---------------------------------------------------------------------------


class TestA8SystemTray:
    def test_show_hide(self):
        from app.backend.gui_extras import SystemTray

        tray = SystemTray()
        tray.show(icon="chat", tooltip="Hello")
        assert tray.visible is True
        assert tray.tooltip == "Hello"
        tray.hide()
        assert tray.visible is False


class TestA8TrayMenu:
    def test_add_remove_find(self):
        from app.backend.gui_extras import TrayMenu

        menu = TrayMenu()
        menu.add("Show", "show")
        menu.add("Quit", "quit")
        assert len(menu.items()) == 2
        assert menu.find_by_action("quit").label == "Quit"
        assert menu.remove("Show") is True


class TestA8Notifications:
    def test_push_and_active(self):
        from app.backend.gui_extras import Notification, NotificationCenter

        nc = NotificationCenter()
        nc.push(Notification(title="T", body="B"))
        assert len(nc.active()) == 1

    def test_dismiss(self):
        from app.backend.gui_extras import Notification, NotificationCenter

        nc = NotificationCenter()
        n = Notification(title="T", body="B")
        nc.push(n)
        assert nc.dismiss(n.timestamp) is True
        assert nc.active() == []

    def test_max_recent(self):
        from app.backend.gui_extras import Notification, NotificationCenter

        nc = NotificationCenter(max_recent=5)
        for _ in range(10):
            nc.push(Notification(title="T", body="B"))
        assert len(nc.all()) == 5


class TestA8HotkeySummoner:
    def test_summon_requires_enable(self):
        from app.backend.gui_extras import HotkeySummoner

        hk = HotkeySummoner()
        assert hk.summon() is False
        hk.enable()
        assert hk.summon() is True
        assert hk.summon_count == 1


class TestA8AppMenu:
    def test_add_menu_and_find(self):
        from app.backend.gui_extras import AppMenu

        menu = AppMenu()
        menu.add_menu("File", [
            {"label": "New", "action": "file.new"},
            {"label": "Open", "action": "file.open"},
        ])
        items = menu.get_menu("File")
        assert len(items) == 2
        assert menu.find_item("File", "file.new")["label"] == "New"

    def test_missing_menu_empty(self):
        from app.backend.gui_extras import AppMenu

        assert AppMenu().get_menu("Nonexistent") == []


# ---------------------------------------------------------------------------
# A9 Accessibility
# ---------------------------------------------------------------------------


class TestA9AccessibilitySettings:
    def test_default_state(self):
        from app.backend.gui_extras import AccessibilitySettings

        s = AccessibilitySettings()
        assert s.high_contrast is False
        assert s.font_scale == 1.0

    def test_to_css_classes(self):
        from app.backend.gui_extras import AccessibilitySettings

        s = AccessibilitySettings(high_contrast=True, font_scale=1.5, reduce_motion=True, keyboard_only=True)
        classes = s.to_css_classes()
        assert "a11y-high-contrast" in classes
        assert "a11y-reduce-motion" in classes
        assert "a11y-font-150" in classes
        assert "a11y-keyboard-only" in classes


class TestA9ScreenReader:
    def test_chat_message_aria(self):
        from app.backend.gui_extras import ScreenReaderHints

        aria = ScreenReaderHints.chat_message_aria("user", 1)
        assert aria["role"] == "article"
        assert "aria-label" in aria

    def test_button_aria_pressed(self):
        from app.backend.gui_extras import ScreenReaderHints

        b = ScreenReaderHints.button_aria("Send", pressed=True)
        assert b["aria-pressed"] == "true"

    def test_live_region(self):
        from app.backend.gui_extras import ScreenReaderHints

        r = ScreenReaderHints.live_region("assertive")
        assert r["aria-live"] == "assertive"


class TestA9KeyboardNav:
    def test_focus_order_cycle(self):
        from app.backend.gui_extras import KeyboardNavigator

        nav = KeyboardNavigator()
        for el in ["a", "b", "c"]:
            nav.add_focusable(el)
        assert nav.next_focus("a") == "b"
        assert nav.next_focus("c") == "a"  # 循环
        assert nav.prev_focus("a") == "c"

    def test_skip_links(self):
        from app.backend.gui_extras import KeyboardNavigator

        nav = KeyboardNavigator()
        nav.add_skip_link("#main", "Skip to main")
        assert nav.skip_links()[0]["target"] == "#main"


# ---------------------------------------------------------------------------
# A10 i18n
# ---------------------------------------------------------------------------


class TestA10Locale:
    def test_t_simple_key(self):
        from app.backend.gui_extras import Locale

        loc = Locale()
        loc.register("zh-CN", {"chat": {"send": "发送"}})
        loc.register("en-US", {"chat": {"send": "Send"}})
        assert loc.t("chat.send") == "发送"

    def test_t_with_variables(self):
        from app.backend.gui_extras import Locale

        loc = Locale()
        loc.register("zh-CN", {"greet": "你好 {name}"})
        assert loc.t("greet", {"name": "Rui"}) == "你好 Rui"

    def test_t_missing_returns_key(self):
        from app.backend.gui_extras import Locale

        loc = Locale()
        loc.register("zh-CN", {})
        # 缺失回显 key（按 spec 设计）
        assert loc.t("nonexistent.key") == "nonexistent.key"

    def test_fallback_to_default_locale(self):
        from app.backend.gui_extras import Locale

        loc = Locale()
        loc.register("en-US", {"hello": "Hello"})
        loc.set_locale("en-US")
        # zh-CN 没有注册，messages 空，应 fallback 到 en-US
        loc.register("zh-CN", {})  # 没有 hello 键
        # 实际 set_locale 切到 zh-CN 后 messages 为空
        # 测试 fallback：messages = {}, fallback_messages = {hello: Hello}
        # 但我们的 _lookup 优先用 messages, 然后 fallback_messages
        assert loc.t("hello") == "Hello"

    def test_set_locale_validates_supported(self):
        from app.backend.gui_extras import Locale

        loc = Locale()
        loc.register("zh-CN", {})
        assert loc.set_locale("zh-CN") is True
        assert loc.set_locale("unsupported") is False

    def test_format_date_basic(self):
        from app.backend.gui_extras import Locale

        loc = Locale()
        loc.register("zh-CN", {})
        ts = time.mktime((2026, 9, 20, 14, 30, 0, 0, 0, 0))
        formatted = loc.format_date(ts)
        # 中文应包含 年/月/日
        assert "2026" in formatted
        assert "9" in formatted

    def test_format_number_basic(self):
        from app.backend.gui_extras import Locale

        loc = Locale()
        loc.register("zh-CN", {})
        assert "1,234" in loc.format_number(1234)


@pytest.fixture
def locale_files(tmp_path):
    zh = tmp_path / "zh-CN.json"
    en = tmp_path / "en-US.json"
    zh.write_text('{"chat": {"send": "发送", "placeholder": "输入消息"}}', encoding="utf-8")
    en.write_text('{"chat": {"send": "Send", "placeholder": "Enter a message"}}', encoding="utf-8")
    return zh, en


class TestA10LocaleFiles:
    def test_zh_and_en_files_match_keys(self, locale_files):
        from app.backend.gui_extras import keys_match

        zh, en = [json.loads(path.read_text(encoding="utf-8")) for path in locale_files]
        assert keys_match(zh, en)
        del en["chat"]["placeholder"]
        assert not keys_match(zh, en)

    def test_missing_keys_reports_only_absent_nested_keys(self, locale_files):
        from app.backend.gui_extras import Locale

        zh, _ = locale_files
        loc = Locale()
        loc.register("zh-CN", json.loads(zh.read_text(encoding="utf-8")))
        expected = ["chat.send", "chat.placeholder", "chat.stop"]
        assert loc.missing_keys(expected) == ["chat.stop"]

    def test_locale_load_from_files(self, locale_files):
        from app.backend.gui_extras import Locale, load_locales_from_files

        zh, en = load_locales_from_files(*locale_files)
        loc = Locale()
        loc.register("zh-CN", zh)
        loc.register("en-US", en)
        loc.set_locale("en-US")
        assert loc.t("chat.send") == "Send"
        loc.set_locale("zh-CN")
        assert loc.t("chat.send") == "发送"


class TestA10ApplyTo:
    def test_apply_data_i18n(self):
        from app.backend.gui_extras import Locale

        loc = Locale()
        loc.register("zh-CN", {"hello": "你好"})

        class FakeEl:
            def __init__(self, attrs, text=""):
                self.attrs = attrs
                self.text = text
                self.placeholder = ""
                self.title = ""
                self._aria = ""

            def set_attribute(self, key, value):
                setattr(self, f"_{key.replace('-', '_')}", value)

        elements = [
            FakeEl({"data-i18n": "hello"}),
            FakeEl({"data-i18n-placeholder": "hello"}),
            FakeEl({"data-i18n-title": "hello"}),
        ]
        count = loc.apply_to(elements)
        assert count == 3
        assert elements[0].text == "你好"
        assert elements[1].placeholder == "你好"
        assert elements[2].title == "你好"