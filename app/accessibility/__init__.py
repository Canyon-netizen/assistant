"""app.accessibility - 无障碍功能模块。

提供：
- 键盘导航（keyboard_nav.py）
- 屏幕阅读器支持（screen_reader.py）
- 高对比度模式（high_contrast.py）
- 动态字号缩放（font_scaling.py）
- 色盲模式（color_blind.py）
- 减少动画模式（motion_reduce.py）
- 跳过导航链接（skip_link.py）
- 可见焦点指示器（focus_visible.py）
- 动态内容 ARIA live region（live_region.py）

所有模块遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from app.accessibility.keyboard_nav import KeyboardNav
from app.accessibility.screen_reader import ScreenReaderSupport
from app.accessibility.high_contrast import HighContrastMode
from app.accessibility.font_scaling import FontScaling
from app.accessibility.color_blind import ColorBlindMode
from app.accessibility.motion_reduce import MotionReduce
from app.accessibility.skip_link import SkipLink
from app.accessibility.focus_visible import FocusVisible
from app.accessibility.live_region import LiveRegion

__all__ = [
    "KeyboardNav",
    "ScreenReaderSupport",
    "HighContrastMode",
    "FontScaling",
    "ColorBlindMode",
    "MotionReduce",
    "SkipLink",
    "FocusVisible",
    "LiveRegion",
]
