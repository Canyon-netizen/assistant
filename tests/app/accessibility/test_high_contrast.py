"""高对比度模式测试。

遵循"防御性输入 + 优雅降级"模板。
"""

import pytest
from app.accessibility.high_contrast import HighContrastMode, HighContrastConfig, HighContrastColors


class TestHighContrastColors:
    """高对比度颜色配置测试。"""

    def test_default_colors(self):
        """测试默认颜色。"""
        colors = HighContrastColors()
        assert colors.bg == "#000000"
        assert colors.fg == "#ffffff"
        assert colors.accent == "#7cb8ff"

    def test_custom_colors(self):
        """测试自定义颜色。"""
        colors = HighContrastColors(bg="#111111", fg="#eeeeee")
        assert colors.bg == "#111111"
        assert colors.fg == "#eeeeee"


class TestHighContrastConfig:
    """高对比度配置测试。"""

    def test_default_config(self):
        """测试默认配置。"""
        config = HighContrastConfig()
        assert config.enabled is False
        assert config.follow_system is True
        assert config.colors is not None

    def test_custom_config(self):
        """测试自定义配置。"""
        colors = HighContrastColors(bg="#222222")
        config = HighContrastConfig(enabled=True, colors=colors)
        assert config.enabled is True
        assert config.colors.bg == "#222222"


class TestHighContrastMode:
    """高对比度模式管理器测试。"""

    def test_init_default(self):
        """测试默认初始化。"""
        mode = HighContrastMode()
        assert mode.get_config() is not None
        assert mode.is_enabled() is False

    def test_init_with_config(self):
        """测试带配置初始化。"""
        config = HighContrastConfig(enabled=True)
        mode = HighContrastMode(config)
        assert mode.is_enabled() is True

    def test_set_enabled(self):
        """测试设置高对比度模式。"""
        mode = HighContrastMode()
        mode.set_enabled(True)
        assert mode.is_enabled() is True
        mode.set_enabled(False)
        assert mode.is_enabled() is False

    def test_set_follow_system(self):
        """测试设置跟随系统。"""
        mode = HighContrastMode()
        mode.set_follow_system(False)
        assert mode.get_config().follow_system is False

    def test_generate_css(self):
        """测试高对比度 CSS 生成。"""
        mode = HighContrastMode()
        css = mode.generate_css()
        assert "[data-contrast=\"high\"]" in css
        assert "--bg:" in css
        assert "--fg:" in css
        assert "--accent:" in css

    def test_generate_js(self):
        """测试高对比度 JS 生成。"""
        mode = HighContrastMode()
        js = mode.generate_js()
        assert "window.HighContrast" in js
        assert "set" in js
        assert "get" in js
        assert "prefers-contrast" in js

    def test_check_contrast_ratio(self):
        """测试对比度计算。"""
        ratio = HighContrastMode.check_contrast_ratio("#000000", "#ffffff")
        assert isinstance(ratio, float)
