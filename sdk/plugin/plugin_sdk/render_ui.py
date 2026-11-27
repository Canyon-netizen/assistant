"""插件 UI 渲染接口。

提供 UI 渲染功能。
"""
from __future__ import annotations

from typing import Any, Dict, Optional


class UIRenderer:
    """UI 渲染器。"""

    def __init__(self):
        self._renderers: Dict[str, callable] = {}

    def register_renderer(self, extension_point: str,
                         renderer: callable) -> None:
        """注册渲染器。"""
        self._renderers[extension_point] = renderer

    def render(self, extension_point: str, context: Dict[str, Any]) -> Optional[str]:
        """渲染 UI。"""
        renderer = self._renderers.get(extension_point)
        if renderer:
            return renderer(context)
        return None

    def render_menu(self, items: list) -> str:
        """渲染菜单。"""
        html = '<ul class="plugin-menu">'
        for item in items:
            html += f'<li><a href="{item.get("href", "#")}">{item.get("label", "")}</a></li>'
        html += '</ul>'
        return html

    def render_panel(self, title: str, content: str) -> str:
        """渲染面板。"""
        return f'''
<div class="plugin-panel">
  <div class="panel-header">{title}</div>
  <div class="panel-content">{content}</div>
</div>
'''

    def render_dialog(self, title: str, content: str,
                    buttons: list = None) -> str:
        """渲染对话框。"""
        buttons_html = ""
        if buttons:
            for btn in buttons:
                buttons_html += f'<button class="{btn.get("class", "")}">{btn.get("label", "")}</button>'

        return f'''
<div class="plugin-dialog">
  <div class="dialog-header">{title}</div>
  <div class="dialog-content">{content}</div>
  <div class="dialog-footer">{buttons_html}</div>
</div>
'''


# 全局实例
ui_renderer = UIRenderer()
