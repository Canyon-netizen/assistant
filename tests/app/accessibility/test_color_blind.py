"""色盲模式测试。

遵循"防御性输入 + 优雅降级"模板。
"""

import pytest
from app.accessibility.color_blind import ColorBlindMode, ColorBlindConfig, ColorBlindColors


class TestColorBlindColors:
    """色盲模式颜色配置测试。"""

    def test_default_colors(self):
        """测试默认颜色。"""
        colors = ColorBlindColors()
        assert colors.deuteranopia_success == "#00cc99"
        assert colors.deuteranopia_error == "#ff99cc"
        assert colors.tritanopia_success == "#00cc66"

    def test_custom_colors(self):
        """测试自定义颜色。"""
        colors = ColorBlindColors(deuteranopia_success="#00ff00")
        assert colors.deuteranopia_success == "#00ff00"


class TestColorBlindConfig:
    """色盲模式配置测试。"""

    def test_default_config(self):
        """测试默认配置。"""
        config = ColorBlindConfig()
        assert config.mode is None
        assert config.follow_system is False
        assert config.colors is not None

    def test_custom_config(self):
        """测试自定义配置。"""
        config = ColorBlindConfig(mode="deuteranopia", follow_system=True)
        assert config.mode == "deuteranopia"
        assert config.follow_system is True


class TestColorBlindMode:
    """色盲模式管理器测试。"""

    def test_init_default(self):
        """测试默认初始化。"""
        cb = ColorBlindMode()
        assert cb.get_config() is not None
        assert cb.get_mode() is None

    def test_init_with_config(self):
        """测试带配置初始化。"""
        config = ColorBlindConfig(mode="tritanopia")
        cb = ColorBlindMode(config)
        assert cb.get_mode() == "tritanopia"

    def test_modes(self):
        """测试支持的模式。"""
        assert "deuteranopia" in ColorBlindMode.MODES
        assert "protanopia" in ColorBlindMode.MODES
        assert "tritanopia" in ColorBlindMode.MODES

    def test_set_mode(self):
        """测试设置色盲模式。"""
        cb = ColorBlindMode()
        cb.set_mode("deuteranopia")
        assert cb.get_mode() == "deuteranopia"
        cb.set_mode("tritanopia")
        assert cb.get_mode() == "tritanopia"
        cb.set_mode(None)
        assert cb.get_mode() is None
        cb.set_mode("invalid")  # 无效模式应被忽略
        assert cb.get_mode() is None

    def test_generate_css(self):
        """测试色盲模式 CSS 生成。"""
        cb = ColorBlindMode()
        css = cb.generate_css()
        assert 'data-color-blind="deuteranopia"' in css
        assert 'data-color-blind="tritanopia"' in css
        assert 'data-color-blind="protanopia"' in css
        assert "--success:" in css
        assert "--error:" in css

    def test_generate_js(self):
        """测试色盲模式 JS 生成。"""
        cb = ColorBlindMode()
        js = cb.generate_js()
        assert "window.ColorBlind" in js
        assert "set" in js
        assert "get" in js
        assert "color_blind_mode" in js
