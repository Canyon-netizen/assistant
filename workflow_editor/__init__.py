"""工作流编辑器核心模块。

提供工作流定义、模板、调度、执行等功能。
"""
from __future__ import annotations

from workflow_editor.definition import Workflow, Node, Edge, Port, validate_workflow
from workflow_editor.templates import TEMPLATES, get_template
from workflow_editor.executor import WorkflowExecutor, ExecutionStatus
from workflow_editor.scheduler import ParallelScheduler
from workflow_editor.history import ExecutionHistory

__version__ = "0.1.0"
__all__ = [
    "Workflow", "Node", "Edge", "Port", "validate_workflow",
    "TEMPLATES", "get_template",
    "WorkflowExecutor", "ExecutionStatus",
    "ParallelScheduler",
    "ExecutionHistory",
]
