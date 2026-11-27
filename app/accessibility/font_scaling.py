"""动态字号缩放模块。

A9 无障碍规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class FontScalingConfig:
    """字号缩放配置。"""
    min_scale: float = 0.7
    max_scale: float = 1.5
    default_scale: float = 1.0
    step: float = 0.1


class FontScaling:
    """动态字号缩放管理器。

    提供：
    - 字号缩放（不破坏布局）
    - 预设字号（小/中/大/特大）
    """

    PRESETS = {
        "small": 0.85,
        "medium": 1.0,
        "large": 1.15,
        "xlarge": 1.3,
    }

    def __init__(self, config: Optional[FontScalingConfig] = None):
        self._config = config or FontScalingConfig()

    def get_config(self) -> FontScalingConfig:
        """获取配置。"""
        return self._config

    def get_scale(self, preset: str) -> float:
        """获取预设字号。"""
        return self.PRESETS.get(preset, self._config.default_scale)

    def clamp_scale(self, scale: float) -> float:
        """限制字号范围。"""
        cfg = self._config
        return max(cfg.min_scale, min(cfg.max_scale, scale))

    def generate_css(self) -> str:
        """生成字号缩放 CSS。"""
        return """
/* 字号缩放 (A-077-2) */
:root {
  --font-scale: 1;
}
[data-font-size="small"] {
  --font-scale: 0.85;
}
[data-font-size="medium"] {
  --font-scale: 1;
}
[data-font-size="large"] {
  --font-scale: 1.15;
}
[data-font-size="xlarge"] {
  --font-scale: 1.3;
}
html {
  font-size: calc(16px * var(--font-scale, 1));
}
"""

    def generate_js(self) -> str:
        """生成字号缩放 JavaScript。"""
        presets = list(self.PRESETS.keys())
        return f"""
(function() {{
  const PRESETS = {self.PRESETS};
  const KEYS = {presets};

  window.FontScaling = {{
    set: function(preset) {{
      const scale = PRESETS[preset];
      if (scale === undefined) return;
      document.documentElement.setAttribute('data-font-size', preset);
      try {{ localStorage.setItem('font_size', preset); }} catch {{}}
    }},
    get: function() {{
      try {{ return localStorage.getItem('font_size') || 'medium'; }} catch {{ return 'medium'; }}
    }},
    init: function() {{
      const saved = this.get();
      if (KEYS.includes(saved)) this.set(saved);
    }}
  }};
  window.FontScaling.init();
}})();
"""
