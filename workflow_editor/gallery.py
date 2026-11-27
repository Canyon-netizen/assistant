"""工作流模板画廊 UI。

提供模板选择和预览的 UI 组件。
"""
from __future__ import annotations

from typing import Any, Dict, List

from workflow_editor.templates import TEMPLATES, list_templates, get_template


class GalleryUI:
    """模板画廊 UI。"""

    def __init__(self):
        self._templates = list_templates()

    def get_templates(self) -> List[Dict[str, Any]]:
        """获取所有模板列表。"""
        return [
            {
                "id": name,
                "name": self._get_display_name(name),
                "description": desc,
                "category": self._get_category(name),
            }
            for name, desc in self._templates.items()
        ]

    def _get_display_name(self, template_id: str) -> str:
        """获取模板的显示名称。"""
        names = {
            "daily_paper": "每日论文推送",
            "literature_review": "文献综述生成",
            "code_reproduce": "代码复现",
            "citation_check": "批量引用检查",
            "benchmark": "实验基准测试",
        }
        return names.get(template_id, template_id)

    def _get_category(self, template_id: str) -> str:
        """获取模板分类。"""
        categories = {
            "daily_paper": "arXiv",
            "literature_review": "文献",
            "code_reproduce": "代码",
            "citation_check": "引用",
            "benchmark": "实验",
        }
        return categories.get(template_id, "其他")

    def get_template_preview(self, template_id: str) -> Dict[str, Any]:
        """获取模板预览信息。"""
        try:
            wf = get_template(template_id)
            return {
                "id": template_id,
                "name": self._get_display_name(template_id),
                "description": wf.description,
                "node_count": len(wf.nodes),
                "edge_count": len(wf.edges),
                "nodes": [
                    {
                        "id": n.id,
                        "type": n.type,
                        "title": n.title,
                        "x": n.x,
                        "y": n.y,
                    }
                    for n in wf.nodes
                ],
                "edges": [
                    {
                        "id": e.id,
                        "from": e.from_.node,
                        "to": e.to.node,
                    }
                    for e in wf.edges
                ],
            }
        except ValueError:
            return {"error": f"模板不存在: {template_id}"}

    def render_gallery_html(self) -> str:
        """渲染画廊 HTML。"""
        templates = self.get_templates()

        html = """
<div class="template-gallery">
  <h2>工作流模板</h2>
  <div class="gallery-grid">
"""
        for t in templates:
            html += f"""
    <div class="template-card" data-template-id="{t['id']}">
      <div class="card-header">
        <span class="category">{t['category']}</span>
      </div>
      <h3>{t['name']}</h3>
      <p>{t['description']}</p>
      <button class="use-template">使用模板</button>
    </div>
"""
        html += """
  </div>
</div>
"""
        return html

    def render_preview_modal(self, template_id: str) -> str:
        """渲染模板预览模态框。"""
        preview = self.get_template_preview(template_id)

        if "error" in preview:
            return f'<div class="error">{preview["error"]}</div>'

        html = f"""
<div class="preview-modal" data-template-id="{template_id}">
  <div class="modal-content">
    <h2>{preview['name']}</h2>
    <p>{preview['description']}</p>
    <div class="preview-stats">
      <span>节点: {preview['node_count']}</span>
      <span>连线: {preview['edge_count']}</span>
    </div>
    <div class="preview-actions">
      <button class="use-template">使用此模板</button>
      <button class="cancel">取消</button>
    </div>
  </div>
</div>
"""
        return html


# 全局实例
gallery_ui = GalleryUI()
