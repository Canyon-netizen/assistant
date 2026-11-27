"""跳过导航链接模块。

A9 无障碍规格实现。
遵循"防御性输入 + 优雅降级"模板。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class SkipLinkConfig:
    """跳过导航配置。"""
    enabled: bool = True
    target_id: str = "input"  # 默认跳到输入框


class SkipLink:
    """跳过导航链接管理器。

    提供：
    - 跳过导航链接 HTML 生成
    - 首次聚焦时显示链接
    """

    def __init__(self, config: Optional[SkipLinkConfig] = None):
        self._config = config or SkipLinkConfig()

    def get_config(self) -> SkipLinkConfig:
        """获取配置。"""
        return self._config

    def set_target(self, target_id: str) -> None:
        """设置跳转目标。"""
        if target_id:
            self._config.target_id = target_id

    def get_target(self) -> str:
        """获取跳转目标。"""
        return self._config.target_id

    def generate_html(self) -> str:
        """生成跳过导航链接 HTML。"""
        target = self._config.target_id
        return f'''
<a href="#{target}" class="skip-link sr-only">跳到输入框</a>
'''

    def generate_css(self) -> str:
        """生成跳过导航 CSS。"""
        return """
/* 跳过导航链接 (A-080-1) */
.skip-link {
  position: absolute;
  top: -40px;
  left: 0;
  background: var(--accent, #4a9eff);
  color: white;
  padding: 8px 16px;
  z-index: 10000;
  text-decoration: none;
  font-weight: 600;
  transition: top 0.2s;
}
.skip-link:focus {
  top: 0;
  outline: 2px solid var(--fg, #e8eaed);
  outline-offset: 2px;
}
"""

    def generate_js(self) -> str:
        """生成跳过导航 JavaScript。"""
        target = self._config.target_id
        return f"""
(function() {{
  // 动态注入跳过链接
  if (!document.querySelector('.skip-link')) {{
    const link = document.createElement('a');
    link.href = '#{target}';
    link.className = 'skip-link sr-only';
    link.textContent = '跳到输入框';
    document.body.insertBefore(link, document.body.firstChild);
  }}
}})();
"""
