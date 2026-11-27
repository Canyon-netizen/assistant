"""插件商店 UI。

插件商店界面组件。
"""
from __future__ import annotations

from typing import Any, Dict, List


class PluginStoreUI:
    """插件商店 UI。"""

    def __init__(self):
        pass

    def render_store(self, plugins: List[Dict[str, Any]]) -> str:
        """渲染插件商店。"""
        html = """
<div class="plugin-store">
  <div class="store-header">
    <h2>插件商店</h2>
    <div class="search-box">
      <input type="text" placeholder="搜索插件..." class="plugin-search">
    </div>
  </div>
  <div class="plugin-grid">
"""
        for plugin in plugins:
            html += self.render_plugin_card(plugin)

        html += """
  </div>
</div>
"""
        return html

    def render_plugin_card(self, plugin: Dict[str, Any]) -> str:
        """渲染插件卡片。"""
        name = plugin.get("name", "未知插件")
        description = plugin.get("description", "")
        author = plugin.get("author", "未知作者")
        rating = plugin.get("rating", 0.0)
        downloads = plugin.get("downloads", 0)
        version = plugin.get("version", "0.1.0")

        return f"""
    <div class="plugin-card" data-plugin-id="{name}">
      <div class="card-header">
        <h3>{name}</h3>
        <span class="version">v{version}</span>
      </div>
      <p class="description">{description}</p>
      <div class="card-footer">
        <span class="author">by {author}</span>
        <span class="rating">★ {rating:.1f}</span>
        <span class="downloads">↓ {downloads}</span>
      </div>
      <button class="install-btn">安装</button>
    </div>
"""

    def render_installed_list(self, plugins: List[str]) -> str:
        """渲染已安装插件列表。"""
        if not plugins:
            return '<p class="empty">暂无已安装的插件</p>'

        html = '<ul class="installed-plugins">'
        for name in plugins:
            html += f'<li><span>{name}</span><button class="uninstall">卸载</button></li>'
        html += '</ul>'
        return html


# 全局实例
store_ui = PluginStoreUI()
