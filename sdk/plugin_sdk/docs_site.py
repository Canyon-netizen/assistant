"""插件文档站点。

生成插件文档站点。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List


class DocsSite:
    """插件文档站点生成器。"""

    def __init__(self, output_dir: Path):
        self.output_dir = output_dir

    def generate(self, plugins: List[Dict[str, Any]]) -> None:
        """生成文档站点。"""
        self.output_dir.mkdir(parents=True, exist_ok=True)

        # 生成 index.html
        index_html = self._generate_index(plugins)
        (self.output_dir / "index.html").write_text(index_html, encoding="utf-8")

    def _generate_index(self, plugins: List[Dict[str, Any]]) -> str:
        """生成首页。"""
        html = """<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <title>插件文档中心</title>
  <style>
    body { font-family: -apple-system, sans-serif; max-width: 800px; margin: 0 auto; padding: 20px; }
    .plugin-list { list-style: none; padding: 0; }
    .plugin-item { border: 1px solid #ddd; margin: 10px 0; padding: 15px; border-radius: 8px; }
    .plugin-name { font-size: 1.2em; font-weight: bold; }
    .plugin-desc { color: #666; }
  </style>
</head>
<body>
  <h1>插件文档中心</h1>
  <ul class="plugin-list">
"""
        for plugin in plugins:
            html += f"""
    <li class="plugin-item">
      <div class="plugin-name">{plugin.get('name', 'Unknown')}</div>
      <div class="plugin-desc">{plugin.get('description', '')}</div>
    </li>
"""
        html += """  </ul>
</body>
</html>"""
        return html


# 全局实例
docs_site = DocsSite(Path(__file__).resolve().parents[2] / "docs" / "plugins")
