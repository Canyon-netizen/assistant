"""可见焦点指示器模块。

A9 无障碍规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class FocusVisibleConfig:
    """可见焦点配置。"""
    outline_color: str = "var(--accent, #4a9eff)"
    outline_width: str = "2px"
    outline_offset: str = "2px"
    border_radius: str = "4px"


class FocusVisible:
    """可见焦点指示器管理器。

    提供：
    - :focus-visible 样式
    - 高对比度下的焦点加强
    """

    def __init__(self, config: Optional[FocusVisibleConfig] = None):
        self._config = config or FocusVisibleConfig()

    def get_config(self) -> FocusVisibleConfig:
        """获取配置。"""
        return self._config

    def generate_css(self) -> str:
        """生成焦点可见 CSS。"""
        cfg = self._config
        return f"""
/* 可见焦点指示器 (A-081-1) */
:focus {{
  outline: none;
}}
:focus-visible {{
  outline: {cfg.outline_width} solid {cfg.outline_color};
  outline-offset: {cfg.outline_offset};
  border-radius: {cfg.border_radius};
}}
/* 列表项选中状态 */
.session-item[aria-selected="true"] {{
  border-left: 3px solid var(--accent, #4a9eff);
}}
/* 高对比度下加强焦点 */
[data-contrast="high"] :focus-visible {{
  outline: 3px solid var(--accent, #7cb8ff);
  outline-offset: 2px;
}}
/* 减少动画时不显示焦点动画 */
[data-motion-reduce="true"] :focus-visible {{
  transition: none;
}}
"""
