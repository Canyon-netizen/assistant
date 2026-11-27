"""工作流调试面板 UI。

调试控制面板组件。
"""
from __future__ import annotations

from typing import Any, Dict, List


class DebugPanelUI:
    """调试面板 UI。"""

    def __init__(self):
        self._breakpoints: List[str] = []
        self._is_running: bool = False
        self._is_paused: bool = False

    def render_panel(self) -> str:
        """渲染调试面板。"""
        return """
<div class="debug-panel">
  <h3>调试控制</h3>
  <div class="debug-controls">
    <button class="debug-start">开始</button>
    <button class="debug-stop" disabled>停止</button>
    <button class="debug-pause" disabled>暂停</button>
  </div>
  <div class="debug-commands">
    <button class="debug-continue" disabled>继续</button>
    <button class="debug-step" disabled>步过</button>
  </div>
  <div class="breakpoints-section">
    <h4>断点</h4>
    <div class="breakpoints-list"></div>
  </div>
  <div class="execution-state">
    <h4>执行状态</h4>
    <div class="state-display">
      <span class="status">未启动</span>
    </div>
  </div>
  <div class="console">
    <h4>控制台</h4>
    <div class="console-output"></div>
  </div>
</div>
"""

    def render_breakpoints_list(self, breakpoints: List[Dict[str, Any]]) -> str:
        """渲染断点列表。"""
        if not breakpoints:
            return '<div class="no-breakpoints">暂无断点</div>'

        html = '<ul class="breakpoints">'
        for bp in breakpoints:
            html += f'''
    <li class="breakpoint" data-node-id="{bp.get('node_id', '')}">
      <span class="node-name">{bp.get('node_name', 'Unknown')}</span>
      <button class="remove-bp">移除</button>
    </li>
'''
        html += '</ul>'
        return html

    def render_execution_state(self, state: Dict[str, Any]) -> str:
        """渲染执行状态。"""
        status = state.get("status", "idle")
        current_node = state.get("current_node", "")

        status_class = {
            "idle": "status-idle",
            "running": "status-running",
            "paused": "status-paused",
            "completed": "status-completed",
            "error": "status-error",
        }.get(status, "status-idle")

        return f'''
<div class="execution-state-display">
  <span class="status {status_class}">{status}</span>
  {f'<span class="current-node">当前节点: {current_node}</span>' if current_node else ''}
</div>
'''

    def render_console(self, logs: List[Dict[str, Any]]) -> str:
        """渲染控制台输出。"""
        if not logs:
            return '<div class="console-empty">暂无输出</div>'

        html = '<div class="console-logs">'
        for log in logs:
            level = log.get("level", "info")
            message = log.get("message", "")
            timestamp = log.get("timestamp", "")
            html += f'''
    <div class="log-entry {level}">
      <span class="timestamp">{timestamp}</span>
      <span class="message">{message}</span>
    </div>
'''
        html += '</div>'
        return html

    def get_control_buttons_state(self) -> Dict[str, bool]:
        """获取控制按钮状态。"""
        return {
            "can_start": not self._is_running,
            "can_stop": self._is_running,
            "can_pause": self._is_running and not self._is_paused,
            "can_continue": self._is_paused,
            "can_step": self._is_paused,
        }

    def update_state(self, is_running: bool, is_paused: bool) -> None:
        """更新状态。"""
        self._is_running = is_running
        self._is_paused = is_paused


# 全局实例
debug_panel = DebugPanelUI()
