"""工作流重放 UI。

重放控制 UI 组件。
"""
from __future__ import annotations

from typing import Any, Dict, List


class ReplayUI:
    """重放 UI。"""

    def __init__(self):
        self._history: List[Dict[str, Any]] = []

    def render_panel(self) -> str:
        """渲染重放面板。"""
        return """
<div class="replay-panel">
  <h3>执行重放</h3>
  <div class="history-list">
    <p class="empty">暂无执行历史</p>
  </div>
  <div class="replay-controls">
    <label>速度:
      <select class="replay-speed">
        <option value="0.5">0.5x</option>
        <option value="1" selected>1x</option>
        <option value="2">2x</option>
        <option value="4">4x</option>
      </select>
    </label>
    <button class="replay-start" disabled>开始重放</button>
  </div>
  <div class="replay-progress">
    <div class="progress-bar"></div>
    <span class="progress-text">0%</span>
  </div>
</div>
"""

    def render_history_item(self, item: Dict[str, Any]) -> str:
        """渲染历史记录项。"""
        execution_id = item.get("execution_id", "")
        workflow_name = item.get("workflow_name", "")
        status = item.get("status", "")
        start_time = item.get("start_time", "")
        node_count = item.get("node_count", 0)

        status_class = {
            "completed": "status-success",
            "failed": "status-error",
            "running": "status-running",
        }.get(status, "status-unknown")

        return f'''
<div class="history-item" data-execution-id="{execution_id}">
  <div class="item-header">
    <span class="workflow-name">{workflow_name}</span>
    <span class="status {status_class}">{status}</span>
  </div>
  <div class="item-details">
    <span>节点: {node_count}</span>
    <span>时间: {start_time}</span>
  </div>
  <div class="item-actions">
    <button class="replay-btn">重放</button>
    <button class="compare-btn">对比</button>
  </div>
</div>
'''

    def render_history_list(self, items: List[Dict[str, Any]]) -> str:
        """渲染历史记录列表。"""
        if not items:
            return '<p class="empty">暂无执行历史</p>'

        html = '<div class="history-items">'
        for item in items:
            html += self.render_history_item(item)
        html += '</div>'
        return html

    def render_comparison(self, original: Dict[str, Any],
                         new: Dict[str, Any]) -> str:
        """渲染对比结果。"""
        identical = original.get("identical", True)
        differences = original.get("differences", {})

        html = f'''
<div class="comparison-result">
  <h4>对比结果</h4>
  <div class="comparison-summary">
    <span class="result {'identical' if identical else 'different'}">
      {'完全一致' if identical else f'发现 {len(differences)} 处差异'}
    </span>
  </div>
'''

        if differences:
            html += '<div class="differences">'
            for node_id, diff in differences.items():
                orig = diff.get("original", {})
                new_val = diff.get("new", {})
                html += f'''
    <div class="diff-item">
      <h5>节点: {node_id}</h5>
      <div class="diff-values">
        <div class="original">
          <span class="label">原始:</span>
          <pre>{orig}</pre>
        </div>
        <div class="new">
          <span class="label">新:</span>
          <pre>{new_val}</pre>
        </div>
      </div>
    </div>
'''
            html += '</div>'

        html += '</div>'
        return html


# 全局实例
replay_ui = ReplayUI()
