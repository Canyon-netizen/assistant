"""屏幕阅读器支持模块 - ARIA 属性生成。

A9 无障碍规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class ScreenReaderConfig:
    """屏幕阅读器配置。"""
    enable_live_region: bool = True
    live_region_priority: str = "polite"  # polite / assertive
    announce_duration: int = 3000  # ms


class ScreenReaderSupport:
    """屏幕阅读器支持管理器。

    提供：
    - ARIA 属性生成
    - Live Region 播报
    - 流式回复播报（aria-busy）
    """

    # 常用 ARIA 角色映射
    ROLE_MAP = {
        "banner": "banner",
        "navigation": "navigation",
        "main": "main",
        "complementary": "complementary",
        "contentinfo": "contentinfo",
        "search": "search",
        "form": "form",
        "dialog": "dialog",
        "log": "log",
        "status": "status",
        "alert": "alert",
        "tablist": "tablist",
        "tab": "tab",
        "tabpanel": "tabpanel",
        "listbox": "listbox",
        "option": "option",
    }

    def __init__(self, config: Optional[ScreenReaderConfig] = None):
        self._config = config or ScreenReaderConfig()

    def get_config(self) -> ScreenReaderConfig:
        """获取配置。"""
        return self._config

    def generate_sr_announcer_js(self) -> str:
        """生成屏幕阅读器公告器 JavaScript。"""
        duration = self._config.announce_duration
        return f"""
(function() {{
  let srAnnouncer = null;
  window.A11y = {{
    announce: function(text, priority) {{
      priority = priority || '{self._config.live_region_priority}';
      if (!srAnnouncer) {{
        srAnnouncer = document.createElement('div');
        srAnnouncer.id = 'sr-announcer';
        srAnnouncer.className = 'sr-only';
        srAnnouncer.setAttribute('aria-live', priority);
        srAnnouncer.setAttribute('aria-atomic', 'true');
        document.body.appendChild(srAnnouncer);
      }}
      srAnnouncer.setAttribute('aria-live', priority);
      srAnnouncer.textContent = '';
      setTimeout(function() {{ srAnnouncer.textContent = text; }}, 50);
      setTimeout(function() {{ srAnnouncer.textContent = ''; }}, {duration});
    }},
    streamStart: function() {{
      const msgs = document.getElementById('messages');
      if (msgs) msgs.setAttribute('aria-busy', 'true');
    }},
    streamEnd: function(fullText) {{
      const msgs = document.getElementById('messages');
      if (msgs) msgs.setAttribute('aria-busy', 'false');
      const summary = fullText ? fullText.slice(0, 300) : '';
      if (summary) this.announce('助手回复：' + summary);
    }}
  }};
}})();
"""

    def generate_sr_only_css(self) -> str:
        """生成 .sr-only CSS（视觉隐藏但读屏可读）。"""
        return """
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
"""

    @staticmethod
    def get_role(role: str) -> Optional[str]:
        """获取 ARIA 角色。"""
        return ScreenReaderSupport.ROLE_MAP.get(role)

    @staticmethod
    def generate_label_attrs(labels: dict) -> str:
        """生成 ARIA 标签属性字符串。

        Args:
            labels: 标签字典，如 {"aria-label": "搜索", "aria-describedby": "desc"}
        """
        if not labels:
            return ""
        return " ".join(f'{k}="{v}"' for k, v in labels.items())

    @staticmethod
    def is_focusable(element_type: str) -> bool:
        """判断元素是否默认可聚焦。"""
        return element_type.lower() in (
            "a", "button", "input", "select", "textarea"
        )
