"""高对比度模式模块。

A9 无障碍规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class HighContrastColors:
    """高对比度颜色配置。"""
    bg: str = "#000000"
    bg_elevated: str = "#0a0a0a"
    bg_input: str = "#111111"
    fg: str = "#ffffff"
    fg_dim: str = "#d0d0d0"
    accent: str = "#7cb8ff"
    accent_dim: str = "#4a9eff"
    success: str = "#6ee87a"
    warning: str = "#ffb340"
    error: str = "#ff7b6b"
    border: str = "#767676"


@dataclass
class HighContrastConfig:
    """高对比度配置。"""
    enabled: bool = False
    follow_system: bool = True
    colors: HighContrastColors = None

    def __post_init__(self):
        if self.colors is None:
            self.colors = HighContrastColors()


class HighContrastMode:
    """高对比度模式管理器。

    提供：
    - 高对比度 CSS 变量覆盖
    - 系统偏好监听（prefers-contrast）
    - 非颜色状态提示
    """

    def __init__(self, config: Optional[HighContrastConfig] = None):
        self._config = config or HighContrastConfig()

    def get_config(self) -> HighContrastConfig:
        """获取配置。"""
        return self._config

    def set_enabled(self, enabled: bool) -> None:
        """设置高对比度模式。"""
        self._config.enabled = enabled

    def is_enabled(self) -> bool:
        """检查是否启用。"""
        return self._config.enabled

    def set_follow_system(self, follow: bool) -> None:
        """设置是否跟随系统。"""
        self._config.follow_system = follow

    def generate_css(self) -> str:
        """生成高对比度 CSS。"""
        c = self._config.colors
        return f"""
/* 高对比度模式 (A-076-1) */
[data-contrast="high"] {{
  --bg: {c.bg};
  --bg-elevated: {c.bg_elevated};
  --bg-input: {c.bg_input};
  --fg: {c.fg};
  --fg-dim: {c.fg_dim};
  --accent: {c.accent};
  --accent-dim: {c.accent_dim};
  --success: {c.success};
  --warning: {c.warning};
  --error: {c.error};
  --border: {c.border};
}}
[data-contrast="high"] .message {{
  border-width: 2px;
}}
[data-contrast="high"] .message * {{
  text-shadow: none !important;
}}
[data-contrast="high"] button:focus-visible,
[data-contrast="high"] input:focus-visible {{
  outline: 3px solid var(--accent);
  outline-offset: 2px;
}}
[data-contrast="high"] .conn-status {{
  text-decoration: underline;
}}
[data-contrast="high"] .status-dot::after {{
  content: " (status)";
  font-size: 0;
}}
"""

    def generate_js(self) -> str:
        """生成高对比度 JavaScript 代码。"""
        return """
(function() {
  const STORAGE_KEY = 'high_contrast';
  const SYSTEM_KEY = 'contrast_follow_system';

  window.HighContrast = {
    set: function(enabled) {
      document.documentElement.setAttribute('data-contrast', enabled ? 'high' : '');
      try { localStorage.setItem(STORAGE_KEY, enabled ? '1' : '0'); } catch {}
    },
    get: function() {
      try { return localStorage.getItem(STORAGE_KEY) === '1'; } catch { return false; }
    },
    setFollowSystem: function(enabled) {
      try { localStorage.setItem(SYSTEM_KEY, enabled ? '1' : '0'); } catch {}
      if (enabled) this._syncFromSystem();
    },
    _syncFromSystem: function() {
      try {
        if (localStorage.getItem(SYSTEM_KEY) !== '1') return;
        const mq = window.matchMedia('(prefers-contrast: more)');
        const apply = function() {
          document.documentElement.setAttribute('data-contrast', mq.matches ? 'high' : '');
        };
        apply();
        mq.addEventListener('change', apply);
      } catch {}
    },
    init: function() {
      this._syncFromSystem();
      const saved = this.get();
      if (saved !== undefined) this.set(saved);
    }
  };
  window.HighContrast.init();
})();
"""

    @staticmethod
    def check_contrast_ratio(color1: str, color2: str) -> float:
        """计算对比度（简化版，实际需考虑相对亮度）。"""
        # 这是一个占位实现，实际应该计算相对亮度
        # WCAG AA 要求 4.5:1，AAA 要求 7:1
        return 0.0  # 占位
