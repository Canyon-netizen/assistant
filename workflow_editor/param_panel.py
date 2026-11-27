"""工作流参数面板 UI。

参数编辑面板组件。
"""
from __future__ import annotations

from typing import Any, Dict, List

from workflow_editor.param_schema import ParamSchema, get_default_schema_for_type


class ParamPanelUI:
    """参数面板 UI。"""

    def __init__(self):
        self._current_node: str = ""
        self._schemas: Dict[str, Dict[str, ParamSchema]] = {}

    def set_node(self, node_id: str, node_type: str) -> None:
        """设置当前节点。"""
        self._current_node = node_id
        self._schemas[node_id] = get_default_schema_for_type(node_type)

    def get_schema(self, node_id: str) -> Dict[str, ParamSchema]:
        """获取节点参数 Schema。"""
        return self._schemas.get(node_id, {})

    def render_panel(self, node_id: str, node_type: str, params: Dict[str, Any]) -> str:
        """渲染参数面板。"""
        self.set_node(node_id, node_type)
        schema = self.get_schema(node_id)

        html = f'''
<div class="param-panel" data-node-id="{node_id}">
  <h3>节点参数</h3>
  <form class="param-form">
'''
        for name, spec in schema.items():
            value = params.get(name, spec.default)
            html += self._render_param_field(name, spec, value)

        html += '''
    <div class="form-actions">
      <button type="submit" class="save-params">保存</button>
      <button type="button" class="cancel">取消</button>
    </div>
  </form>
</div>
'''
        return html

    def _render_param_field(self, name: str, spec: ParamSchema, value: Any) -> str:
        """渲染单个参数字段。"""
        field_id = f"param-{name}"

        html = f'''
    <div class="param-field">
      <label for="{field_id}">{spec.title or name}</label>
'''
        if spec.description:
            html += f'      <small>{spec.description}</small>\n'

        if spec.options:
            # 下拉选择
            options = "".join(
                f'<option value="{opt}" {"selected" if opt == value else ""}>{opt}</option>'
                for opt in spec.options
            )
            html += f'      <select id="{field_id}" name="{name}">\n{options}\n      </select>\n'
        elif spec.type == "boolean":
            checked = "checked" if value else ""
            html += f'      <input type="checkbox" id="{field_id}" name="{name}" {checked}>\n'
        elif spec.type == "number":
            min_attr = f'min="{spec.min_value}"' if spec.min_value is not None else ""
            max_attr = f'max="{spec.max_value}"' if spec.max_value is not None else ""
            html += f'      <input type="number" id="{field_id}" name="{name}" value="{value}" {min_attr} {max_attr}>\n'
        elif spec.type == "object":
            import json
            html += f'      <textarea id="{field_id}" name="{name}" rows="4">{json.dumps(value, ensure_ascii=False) if value else "{}"}</textarea>\n'
        else:
            html += f'      <input type="text" id="{field_id}" name="{name}" value="{value or ""}">\n'

        if spec.required:
            html += '      <span class="required">*</span>\n'

        html += '    </div>\n'
        return html

    def validate_params(self, params: Dict[str, Any], node_id: str) -> List[str]:
        """验证参数。"""
        from workflow_editor.param_schema import validate_params as validate
        schema = self.get_schema(node_id)
        return validate(params, schema)


# 全局实例
param_panel = ParamPanelUI()
