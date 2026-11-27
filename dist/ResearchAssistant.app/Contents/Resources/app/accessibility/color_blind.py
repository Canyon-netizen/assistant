"""色盲模式模块。

A9 无障碍规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Dict


@dataclass
class ColorBlindColors:
    """色盲模式颜色配置。"""
    # 红绿色盲（Deuteranopia）
    deuteranopia_success: str = "#00cc99"
    deuteranopia_error: str = "#ff99cc"
    deuteranopia_warning: str = "#ffcc00"
    # 蓝黄色盲（Tritanopia）
    tritanopia_success: str = "#00cc66"
    tritanopia_error: str = "#ff6666"
    tritanopia_warning: str = "#3399ff"


@dataclass
class ColorBlindConfig:
    """色盲模式配置。"""
    mode: Optional[str] = None  # "deuteranopia" / "tritanopia" / "protanopia"
    follow_system: bool = False
    colors: ColorBlindColors = None

    def __post_init__(self):
        if self.colors is None:
            self.colors = ColorBlindColors()


class ColorBlindMode:
    """色盲模式管理器。

    提供：
    - 红绿色盲（Deuteranopia）
    - 蓝黄色盲（Tritanopia）
    - 图案/纹理辅助（不依赖颜色传达信息）
    """

    MODES = ["deuteranopia", "protanopia", "tritanopia"]

    def __init__(self, config: Optional[ColorBlindConfig] = None):
        self._config = config or ColorBlindConfig()

    def get_config(self) -> ColorBlindConfig:
        """获取配置。"""
        return self._config

    def set_mode(self, mode: Optional[str]) -> None:
        """设置色盲模式。"""
        if mode is None or mode in self.MODES:
            self._config.mode = mode

    def get_mode(self) -> Optional[str]:
        """获取当前模式。"""
        return self._config.mode

    def generate_css(self) -> str:
        """生成色盲模式 CSS。"""
        c = self._config.colors
        return f"""
/* 色盲模式 (A-078-2) */
/* 红绿色盲 (Deuteranopia) */
[data-color-blind="deuteranopia"] {{
  --success: {c.deuteranopia_success};
  --error: {c.deuteranopia_error};
  --warning: {c.deuteranopia_warning};
}}
[data-color-blind="deuteranopia"] .status-dot {{
  background-image: linear-gradient(45deg, var(--success) 25%, transparent 25%);
  background-size: 8px 8px;
}}
/* 蓝黄色盲 (Tritanopia) */
[data-color-blind="tritanopia"] {{
  --success: {c.tritanopia_success};
  --error: {c.tritanopia_error};
  --warning: {c.tritanopia_warning};
}}
[data-color-blind="tritanopia"] .status-dot {{
  background-image: linear-gradient(-45deg, var(--success) 25%, transparent 25%);
  background-size: 8px 8px;
}}
/* 红色盲 (Protanopia) */
[data-color-blind="protanopia"] {{
  --success: #33cc33;
  --error: #ff6666;
  --warning: #ffcc00;
}}
[data-color-blind="protanopia"] .status-dot {{
  background-image: repeating-linear-gradient(0deg, var(--success) 0px, var(--success) 2px, transparent 2px, transparent 4px);
  background-size: 4px 8px;
}}
"""

    def generate_js(self) -> str:
        """生成色盲模式 JavaScript。"""
        modes = self.MODES
        return f"""
(function() {{
  const MODES = {modes};
  const STORAGE_KEY = 'color_blind_mode';

  window.ColorBlind = {{
    set: function(mode) {{
      if (mode && !MODES.includes(mode)) return;
      document.documentElement.setAttribute('data-color-blind', mode || '');
      try {{ localStorage.setItem(STORAGE_KEY, mode || ''); }} catch {{}}
    }},
    get: function() {{
      try {{ return localStorage.getItem(STORAGE_KEY) || ''; }} catch {{ return ''; }}
    }},
    init: function() {{
      const saved = this.get();
      if (saved && MODES.includes(saved)) this.set(saved);
    }}
  }};
  window.ColorBlind.init();
}})();
"""
