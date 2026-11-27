"""动态内容 ARIA live region 模块。

A9 无障碍规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class LiveRegionConfig:
    """Live Region 配置。"""
    polite_timeout: int = 5000  # ms
    assertive_timeout: int = 3000  # ms


class LiveRegion:
    """动态内容 ARIA live region 管理器。

    提供：
    - polite 播报（不打断用户）
    - assertive 播报（紧急重要）
    - 消息区 live region
    """

    def __init__(self, config: Optional[LiveRegionConfig] = None):
        self._config = config or LiveRegionConfig()

    def get_config(self) -> LiveRegionConfig:
        """获取配置。"""
        return self._config

    def generate_html(self) -> str:
        """生成 Live Region HTML。"""
        return '''
<!-- 屏幕阅读器公告器 -->
<div id="sr-announcer" class="sr-only" aria-live="polite" aria-atomic="true"></div>
'''

    def generate_js(self) -> str:
        """生成 Live Region JavaScript。"""
        polite = self._config.polite_timeout
        assertive = self._config.assertive_timeout
        return f"""
(function() {{
  let politeRegion = null;
  let assertiveRegion = null;

  function getPolite() {{
    if (!politeRegion) {{
      politeRegion = document.getElementById('sr-announcer') || document.createElement('div');
      politeRegion.id = 'sr-announcer';
      politeRegion.className = 'sr-only';
      politeRegion.setAttribute('aria-live', 'polite');
      politeRegion.setAttribute('aria-atomic', 'true');
      if (!document.getElementById('sr-announcer')) {{
        document.body.appendChild(politeRegion);
      }}
    }}
    return politeRegion;
  }}

  function getAssertive() {{
    if (!assertiveRegion) {{
      assertiveRegion = document.createElement('div');
      assertiveRegion.id = 'sr-announcer-assertive';
      assertiveRegion.className = 'sr-only';
      assertiveRegion.setAttribute('aria-live', 'assertive');
      assertiveRegion.setAttribute('aria-atomic', 'true');
      document.body.appendChild(assertiveRegion);
    }}
    return assertiveRegion;
  }}

  window.LiveRegion = {{
    announce: function(text, priority) {{
      priority = priority || 'polite';
      const region = priority === 'assertive' ? getAssertive() : getPolite();
      const timeout = priority === 'assertive' ? {assertive} : {polite};

      region.textContent = '';
      setTimeout(function() {{ region.textContent = text; }}, 50);
      setTimeout(function() {{ region.textContent = ''; }}, timeout);
    }},

    polite: function(text) {{
      this.announce(text, 'polite');
    }},

    assertive: function(text) {{
      this.announce(text, 'assertive');
    }},

    // 消息区专用
    setMessagesBusy: function(busy) {{
      const msgs = document.getElementById('messages');
      if (msgs) {{
        msgs.setAttribute('aria-busy', busy ? 'true' : 'false');
      }}
    }}
  }};
}})();
"""

    @staticmethod
    def add_to_messages(element: str = "messages") -> str:
        """为消息区添加 ARIA 属性。"""
        return f'''
<div id="{element}" class="messages" role="log" aria-live="polite" aria-relevant="additions text" aria-label="对话消息"></div>
'''
