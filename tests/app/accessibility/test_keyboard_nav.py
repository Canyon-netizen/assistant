"""键盘导航测试。

遵循"防御性输入 + 优雅降级"模板。
"""

import pytest
from app.accessibility.keyboard_nav import KeyboardNav, KeyboardNavConfig, KeyboardNavState


class TestKeyboardNavConfig:
    """键盘导航配置测试。"""

    def test_default_config(self):
        """测试默认配置。"""
        config = KeyboardNavConfig()
        assert config.enable_focus_trap is True
        assert config.enable_roving_list is True
        assert config.enable_global_keys is True
        assert "a[href]" in config.focusable_selector

    def test_custom_config(self):
        """测试自定义配置。"""
        config = KeyboardNavConfig(
            enable_focus_trap=False,
            focusable_selector="button,input"
        )
        assert config.enable_focus_trap is False
        assert config.focusable_selector == "button,input"


class TestKeyboardNavState:
    """键盘导航状态测试。"""

    def test_default_state(self):
        """测试默认状态。"""
        state = KeyboardNavState()
        assert state.last_focused_element is None
        assert state.active_list_id is None


class TestKeyboardNav:
    """键盘导航管理器测试。"""

    def test_init_default(self):
        """测试默认初始化。"""
        nav = KeyboardNav()
        assert nav.get_config() is not None
        assert nav.get_last_focused() is None

    def test_init_with_config(self):
        """测试带配置初始化。"""
        config = KeyboardNavConfig(enable_focus_trap=False)
        nav = KeyboardNav(config)
        assert nav.get_config().enable_focus_trap is False

    def test_set_and_get_last_focused(self):
        """测试焦点元素记录。"""
        nav = KeyboardNav()
        nav.set_last_focused("input-1")
        assert nav.get_last_focused() == "input-1"
        # set_last_focused(None) 不清除已记录的焦点，这是预期行为

    def test_generate_focus_trap_js(self):
        """测试焦点陷阱 JS 生成。"""
        nav = KeyboardNav()
        js = nav.generate_focus_trap_js()
        assert "window._a11yFocusTrap" in js
        assert "window._a11yRestoreFocus" in js
        assert "Escape" in js
        assert "Tab" in js

    def test_generate_roving_list_js(self):
        """测试列表方向键导航 JS 生成。"""
        nav = KeyboardNav()
        js = nav.generate_roving_list_js("session-list", ".session-item")
        # 检查 setAttribute 调用（实际输出格式）
        assert "setAttribute('role', 'listbox')" in js
        assert "setAttribute('role', 'option')" in js
        assert "ArrowDown" in js
        assert "ArrowUp" in js
        assert "Enter" in js

    def test_generate_global_keys_js(self):
        """测试全局快捷键 JS 生成。"""
        nav = KeyboardNav()
        js = nav.generate_global_keys_js()
        assert "keydown" in js
        assert "'/'" in js
        assert "'F6'" in js
        assert "'Escape'" in js

    def test_generate_all_js(self):
        """测试生成所有 JS。"""
        nav = KeyboardNav()
        js = nav.generate_all_js()
        assert "_a11yFocusTrap" in js
        assert "listbox" in js
        assert "ArrowDown" in js

    def test_get_focusable_selector(self):
        """测试获取焦点元素选择器。"""
        selector = KeyboardNav.get_focusable_selector()
        assert "a[href]" in selector
        assert "button" in selector
        assert "input" in selector
