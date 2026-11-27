"""工作流执行重放引擎。

支持从历史记录重放工作流执行。
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from workflow_editor.definition import Workflow
from workflow_editor.executor import ExecutionContext, ExecutionStatus, WorkflowExecutor
from workflow_editor.history import ExecutionHistory, HistoryEntry


class ReplayEngine:
    """工作流重放引擎。"""

    def __init__(self, history: Optional[ExecutionHistory] = None):
        self.history = history or ExecutionHistory()

    async def replay(self, execution_id: str, workflow: Workflow,
                    speed: float = 1.0, breakpoints: Optional[List[str]] = None) -> ExecutionContext:
        """重放历史执行。"""
        entry = self.history.load(execution_id)
        if not entry:
            raise ValueError(f"找不到执行记录: {execution_id}")

        # 重建执行上下文
        executor = WorkflowExecutor(workflow)

        # 设置断点
        breakpoints = breakpoints or []

        # 使用历史输入进行重放
        context = entry.context.copy()
        context["_replay"] = True
        context["_original_results"] = entry.node_results

        # 如果有速度控制
        if speed != 1.0:
            # ⚠⚠ 这两行曾经**名字对不上**：上面存的是 `original_execute`，
            # 下面用的是 `original_executor` ⇒ ⇒ `speed != 1.0` 时
            # 闭包里那个名字**根本没绑定** ⇒ ⇒ 一调到「非 1 倍速重放」
            # 就 NameError ⇒ ⇒ **整条慢速重放路径从未跑通过**。
            # 速度控制是这层的**主功能之一**（界面上的 0.5x/2x），
            # 而它一直是坏的 —— 只是没人跑过它。
            original_execute = executor.scheduler.executor

            async def slow_executor(node, inputs, ctx):
                await asyncio.sleep(0.01 / speed)
                # 如果有原始结果，返回原始结果
                if node.id in entry.node_results and "_replay" in ctx:
                    return entry.node_results[node.id]
                return await original_execute(node, inputs, ctx)

            executor.scheduler.executor = slow_executor

        return await executor.execute(context, execution_id=execution_id)

    def get_replayable_executions(self, workflow_id: str) -> List[HistoryEntry]:
        """获取可重放的历史执行记录。"""
        entries = self.history.list(workflow_id=workflow_id, limit=50)
        return [e for e in entries if e.status in ("completed", "failed")]

    def compare_results(self, execution_id: str, new_results: Dict[str, Any]) -> Dict[str, Any]:
        """比较原始结果与新结果。"""
        entry = self.history.load(execution_id)
        if not entry:
            return {"error": "找不到原始执行记录"}

        original = entry.node_results
        differences = {}

        for node_id in set(original.keys()) | set(new_results.keys()):
            orig = original.get(node_id)
            new = new_results.get(node_id)
            if orig != new:
                differences[node_id] = {"original": orig, "new": new}

        return {
            "identical": len(differences) == 0,
            "differences": differences,
            "total_nodes_compared": len(set(original.keys()) | set(new_results.keys())),
        }
