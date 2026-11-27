"""tests/a9/test_accessibility.py - A9 无障碍功能测试。

包含 12 个测试用例，覆盖：
- 键盘导航
- 屏幕阅读器支持
- 高对比度模式
- 字号缩放
- 色盲模式
- 减少动画
- 跳过导航
- 焦点可见
- Live Region
"""

import pytest
import sys
from pathlib import Path

# 添加项目根到 path
APP_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APP_ROOT))


class TestKeyboardNav:
    """键盘导航测试。"""

    def test_keyboard_nav_config(self):
        """测试键盘导航配置。"""
        from app.accessibility.keyboard_nav import KeyboardNav, KeyboardNavConfig

        config = KeyboardNavConfig()
        assert config.enable_focus_trap is True
        assert config.enable_roving_list is True

    def test_keyboard_nav_init(self):
        """测试键盘导航初始化。"""
        from app.accessibility.keyboard_nav import KeyboardNav, KeyboardNavConfig

        kn = KeyboardNav()
        assert kn.get_config() is not None
        assert isinstance(kn.get_config(), KeyboardNavConfig)

    def test_focus_trap_js_generation(self):
        """测试焦点陷阱 JS 生成。"""
        from app.accessibility.keyboard_nav import KeyboardNav

        kn = KeyboardNav()
        js = kn.generate_focus_trap_js()
        assert "FOCUSABLE" in js
        assert "focus" in js.lower()

    def test_roving_list_js_generation(self):
        """测试列表方向键导航 JS 生成。"""
        from app.accessibility.keyboard_nav import KeyboardNav

        kn = KeyboardNav()
        js = kn.generate_roving_list_js("session-list", ".session-item")
        assert "session-list" in js
        assert "ArrowDown" in js

    def test_global_keys_js_generation(self):
        """测试全局快捷键 JS 生成。"""
        from app.accessibility.keyboard_nav import KeyboardNav

        kn = KeyboardNav()
        js = kn.generate_global_keys_js()
        assert "/" in js
        assert "F6" in js


class TestScreenReader:
    """屏幕阅读器支持测试。"""

    def test_screen_reader_config(self):
        """测试屏幕阅读器配置。"""
        from app.accessibility.screen_reader import ScreenReaderSupport, ScreenReaderConfig

        config = ScreenReaderConfig()
        assert config.enable_live_region is True
        assert config.live_region_priority == "polite"

    def test_sr_announcer_js(self):
        """测试屏幕阅读器公告器 JS。"""
        from app.accessibility.screen_reader import ScreenReaderSupport

        sr = ScreenReaderSupport()
        js = sr.generate_sr_announcer_js()
        assert "aria-live" in js
        assert "announce" in js

    def test_sr_only_css(self):
        """测试 .sr-only CSS。"""
        from app.accessibility.screen_reader import ScreenReaderSupport

        sr = ScreenReaderSupport()
        css = sr.generate_sr_only_css()
        assert "sr-only" in css
        assert "clip" in css

    def test_role_map(self):
        """测试 ARIA 角色映射。"""
        from app.accessibility.screen_reader import ScreenReaderSupport

        assert ScreenReaderSupport.get_role("banner") == "banner"
        assert ScreenReaderSupport.get_role("dialog") == "dialog"
        assert ScreenReaderSupport.get_role("unknown") is None


class TestHighContrast:
    """高对比度模式测试。"""

    def test_high_contrast_config(self):
        """测试高对比度配置。"""
        from app.accessibility.high_contrast import HighContrastMode, HighContrastConfig

        config = HighContrastConfig()
        assert config.enabled is False
        assert config.follow_system is True

    def test_high_contrast_css(self):
        """测试高对比度 CSS 生成。"""
        from app.accessibility.high_contrast import HighContrastMode

        hc = HighContrastMode()
        css = hc.generate_css()
        assert 'data-contrast="high"' in css
        assert "#000000" in css  # 深色背景

    def test_high_contrast_js(self):
        """测试高对比度 JS 生成。"""
        from app.accessibility.high_contrast import HighContrastMode

        hc = HighContrastMode()
        js = hc.generate_js()
        assert "HighContrast" in js
        assert "prefers-contrast" in js


class TestFontScaling:
    """字号缩放测试。"""

    def test_presets(self):
        """测试字号预设。"""
        from app.accessibility.font_scaling import FontScaling

        assert FontScaling.PRESETS["small"] == 0.85
        assert FontScaling.PRESETS["medium"] == 1.0
        assert FontScaling.PRESETS["large"] == 1.15
        assert FontScaling.PRESETS["xlarge"] == 1.3

    def test_clamp_scale(self):
        """测试字号限制。"""
        from app.accessibility.font_scaling import FontScaling

        fs = FontScaling()
        assert fs.clamp_scale(0.5) == 0.7
        assert fs.clamp_scale(2.0) == 1.5
        assert fs.clamp_scale(1.0) == 1.0


class TestColorBlind:
    """色盲模式测试。"""

    def test_color_blind_modes(self):
        """测试色盲模式。"""
        from app.accessibility.color_blind import ColorBlindMode

        assert "deuteranopia" in ColorBlindMode.MODES
        assert "tritanopia" in ColorBlindMode.MODES
        assert "protanopia" in ColorBlindMode.MODES

    def test_color_blind_css(self):
        """测试色盲模式 CSS。"""
        from app.accessibility.color_blind import ColorBlindMode

        cb = ColorBlindMode()
        css = cb.generate_css()
        assert 'data-color-blind="deuteranopia"' in css
        assert 'data-color-blind="tritanopia"' in css


class TestMotionReduce:
    """减少动画测试。"""

    def test_motion_reduce_css(self):
        """测试减少动画 CSS。"""
        from app.accessibility.motion_reduce import MotionReduce

        mr = MotionReduce()
        css = mr.generate_css()
        assert "prefers-reduced-motion" in css
        assert "animation-duration" in css


class TestSkipLink:
    """跳过导航测试。"""

    def test_skip_link_html(self):
        """测试跳过导航 HTML。"""
        from app.accessibility.skip_link import SkipLink

        sl = SkipLink()
        html = sl.generate_html()
        assert "skip-link" in html
        assert "跳到输入框" in html


class TestFocusVisible:
    """焦点可见测试。"""

    def test_focus_visible_css(self):
        """测试焦点可见 CSS。"""
        from app.accessibility.focus_visible import FocusVisible

        fv = FocusVisible()
        css = fv.generate_css()
        assert ":focus-visible" in css
        assert "outline" in css


class TestLiveRegion:
    """Live Region 测试。"""

    def test_live_region_js(self):
        """测试 Live Region JS。"""
        from app.accessibility.live_region import LiveRegion

        lr = LiveRegion()
        js = lr.generate_js()
        assert "aria-live" in js
        assert "announce" in js
