"""屏幕阅读器支持测试。

遵循"防御性输入 + 优雅降级"模板。
"""

import pytest
from app.accessibility.screen_reader import ScreenReaderSupport, ScreenReaderConfig


class TestScreenReaderConfig:
    """屏幕阅读器配置测试。"""

    def test_default_config(self):
        """测试默认配置。"""
        config = ScreenReaderConfig()
        assert config.enable_live_region is True
        assert config.live_region_priority == "polite"
        assert config.announce_duration == 3000

    def test_custom_config(self):
        """测试自定义配置。"""
        config = ScreenReaderConfig(
            live_region_priority="assertive",
            announce_duration=5000
        )
        assert config.live_region_priority == "assertive"
        assert config.announce_duration == 5000


class TestScreenReaderSupport:
    """屏幕阅读器支持管理器测试。"""

    def test_init_default(self):
        """测试默认初始化。"""
        sr = ScreenReaderSupport()
        assert sr.get_config() is not None

    def test_init_with_config(self):
        """测试带配置初始化。"""
        config = ScreenReaderConfig(enable_live_region=False)
        sr = ScreenReaderSupport(config)
        assert sr.get_config().enable_live_region is False

    def test_role_map(self):
        """测试 ARIA 角色映射。"""
        assert ScreenReaderSupport.get_role("banner") == "banner"
        assert ScreenReaderSupport.get_role("navigation") == "navigation"
        assert ScreenReaderSupport.get_role("main") == "main"
        assert ScreenReaderSupport.get_role("invalid") is None

    def test_generate_label_attrs(self):
        """测试 ARIA 标签属性生成。"""
        attrs = ScreenReaderSupport.generate_label_attrs({
            "aria-label": "搜索",
            "aria-describedby": "desc"
        })
        assert 'aria-label="搜索"' in attrs
        assert 'aria-describedby="desc"' in attrs

    def test_generate_label_attrs_empty(self):
        """测试空标签属性。"""
        assert ScreenReaderSupport.generate_label_attrs({}) == ""
        assert ScreenReaderSupport.generate_label_attrs(None) == ""

    def test_is_focusable(self):
        """测试元素是否默认可聚焦。"""
        assert ScreenReaderSupport.is_focusable("a") is True
        assert ScreenReaderSupport.is_focusable("button") is True
        assert ScreenReaderSupport.is_focusable("input") is True
        assert ScreenReaderSupport.is_focusable("div") is False
        assert ScreenReaderSupport.is_focusable("span") is False

    def test_generate_sr_announcer_js(self):
        """测试屏幕阅读器公告器 JS 生成。"""
        sr = ScreenReaderSupport()
        js = sr.generate_sr_announcer_js()
        assert "window.A11y" in js
        assert "announce" in js
        assert "streamStart" in js
        assert "streamEnd" in js
        assert "aria-live" in js

    def test_generate_sr_only_css(self):
        """测试 .sr-only CSS 生成。"""
        sr = ScreenReaderSupport()
        css = sr.generate_sr_only_css()
        assert ".sr-only" in css
        assert "position: absolute" in css
        assert "clip:" in css
