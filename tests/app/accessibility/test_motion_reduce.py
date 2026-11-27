"""减少动画模式测试。

遵循"防御性输入 + 优雅降级"模板。
"""

import pytest
from app.accessibility.motion_reduce import MotionReduce, MotionReduceConfig


class TestMotionReduceConfig:
    """减少动画配置测试。"""

    def test_default_config(self):
        """测试默认配置。"""
        config = MotionReduceConfig()
        assert config.enabled is False
        assert config.follow_system is True

    def test_custom_config(self):
        """测试自定义配置。"""
        config = MotionReduceConfig(enabled=True, follow_system=False)
        assert config.enabled is True
        assert config.follow_system is False


class TestMotionReduce:
    """减少动画模式管理器测试。"""

    def test_init_default(self):
        """测试默认初始化。"""
        mr = MotionReduce()
        assert mr.get_config() is not None
        assert mr.is_enabled() is False

    def test_init_with_config(self):
        """测试带配置初始化。"""
        config = MotionReduceConfig(enabled=True)
        mr = MotionReduce(config)
        assert mr.is_enabled() is True

    def test_set_enabled(self):
        """测试设置减少动画模式。"""
        mr = MotionReduce()
        mr.set_enabled(True)
        assert mr.is_enabled() is True
        mr.set_enabled(False)
        assert mr.is_enabled() is False

    def test_generate_css(self):
        """测试减少动画 CSS 生成。"""
        mr = MotionReduce()
        css = mr.generate_css()
        assert "prefers-reduced-motion" in css
        assert "[data-motion-reduce=\"true\"]" in css
        assert "animation-duration" in css
        assert "transition-duration" in css

    def test_generate_js(self):
        """测试减少动画 JS 生成。"""
        mr = MotionReduce()
        js = mr.generate_js()
        assert "window.MotionReduce" in js
        assert "set" in js
        assert "get" in js
        assert "prefers-reduced-motion" in js
