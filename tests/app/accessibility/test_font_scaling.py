"""动态字号缩放测试。

遵循"防御性输入 + 优雅降级"模板。
"""

import pytest
from app.accessibility.font_scaling import FontScaling, FontScalingConfig


class TestFontScalingConfig:
    """字号缩放配置测试。"""

    def test_default_config(self):
        """测试默认配置。"""
        config = FontScalingConfig()
        assert config.min_scale == 0.7
        assert config.max_scale == 1.5
        assert config.default_scale == 1.0
        assert config.step == 0.1

    def test_custom_config(self):
        """测试自定义配置。"""
        config = FontScalingConfig(min_scale=0.5, max_scale=2.0)
        assert config.min_scale == 0.5
        assert config.max_scale == 2.0


class TestFontScaling:
    """字号缩放管理器测试。"""

    def test_init_default(self):
        """测试默认初始化。"""
        fs = FontScaling()
        assert fs.get_config() is not None

    def test_init_with_config(self):
        """测试带配置初始化。"""
        config = FontScalingConfig(default_scale=1.2)
        fs = FontScaling(config)
        assert fs.get_config().default_scale == 1.2

    def test_presets(self):
        """测试预设字号。"""
        assert FontScaling.PRESETS["small"] == 0.85
        assert FontScaling.PRESETS["medium"] == 1.0
        assert FontScaling.PRESETS["large"] == 1.15
        assert FontScaling.PRESETS["xlarge"] == 1.3

    def test_get_scale(self):
        """测试获取预设字号。"""
        fs = FontScaling()
        assert fs.get_scale("small") == 0.85
        assert fs.get_scale("medium") == 1.0
        assert fs.get_scale("large") == 1.15
        assert fs.get_scale("unknown") == 1.0  # 默认值

    def test_clamp_scale(self):
        """测试字号范围限制。"""
        fs = FontScaling()
        assert fs.clamp_scale(0.5) == 0.7   # 小于最小值
        assert fs.clamp_scale(1.0) == 1.0   # 正常值
        assert fs.clamp_scale(2.0) == 1.5   # 大于最大值

    def test_generate_css(self):
        """测试字号缩放 CSS 生成。"""
        fs = FontScaling()
        css = fs.generate_css()
        assert "[data-font-size=\"small\"]" in css
        assert "[data-font-size=\"medium\"]" in css
        assert "[data-font-size=\"large\"]" in css
        assert "[data-font-size=\"xlarge\"]" in css
        assert "--font-scale:" in css

    def test_generate_js(self):
        """测试字号缩放 JS 生成。"""
        fs = FontScaling()
        js = fs.generate_js()
        assert "window.FontScaling" in js
        assert "set" in js
        assert "get" in js
        assert "font_size" in js
