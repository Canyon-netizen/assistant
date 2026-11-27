"""工作流执行引擎。

负责工作流的实际执行，支持状态管理、错误处理等。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from workflow_editor.definition import Workflow, Node
from workflow_editor.scheduler import ParallelScheduler
import logging
logger = logging.getLogger(__name__)


class ExecutionStatus(str, Enum):
    """执行状态枚举。"""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PAUSED = "paused"


@dataclass
class ExecutionContext:
    """执行上下文。"""
    execution_id: str
    workflow_id: str
    workflow: Workflow
    status: ExecutionStatus = ExecutionStatus.PENDING
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    current_node: Optional[str] = None
    node_results: Dict[str, Any] = field(default_factory=dict)
    node_errors: Dict[str, str] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)


class WorkflowExecutor:
    """工作流执行引擎。"""

    def __init__(self, workflow: Workflow,
                 node_handlers: Optional[Dict[str, Callable]] = None,
                 on_node_start: Optional[Callable] = None,
                 on_node_complete: Optional[Callable] = None,
                 on_error: Optional[Callable] = None):
        self.workflow = workflow
        self.node_handlers = node_handlers or {}
        self.on_node_start = on_node_start
        self.on_node_complete = on_node_complete
        self.on_error = on_error
        self.scheduler = ParallelScheduler(workflow)

    async def execute(self, context: Optional[Dict[str, Any]] = None,
                      execution_id: Optional[str] = None) -> ExecutionContext:
        """执行工作流。"""
        exec_ctx = ExecutionContext(
            execution_id=execution_id or f"exec_{uuid.uuid4().hex[:10]}",
            workflow_id=self.workflow.id,
            workflow=self.workflow,
            status=ExecutionStatus.RUNNING,
            start_time=time.time(),
        )

        try:
            results = await self.scheduler.run(context or {})

            for node_id, result in results.items():
                if isinstance(result, dict) and "error" in result:
                    exec_ctx.node_errors[node_id] = result.get("error", "Unknown error")
                else:
                    exec_ctx.node_results[node_id] = result

            # 检查是否有错误
            if exec_ctx.node_errors:
                exec_ctx.status = ExecutionStatus.FAILED
            else:
                exec_ctx.status = ExecutionStatus.COMPLETED

        except Exception as e:
            exec_ctx.status = ExecutionStatus.FAILED
            exec_ctx.node_errors["_root"] = str(e)
            if self.on_error:
                await self._safe_call(self.on_error, exec_ctx, e)
            raise

        finally:
            exec_ctx.end_time = time.time()

        return exec_ctx

    async def execute_node(self, node: Node, inputs: Dict[str, Any]) -> Any:
        """执行单个节点。"""
        handler = self.node_handlers.get(node.type)
        if handler:
            return await handler(node, inputs)
        # 默认处理
        await asyncio.sleep(0.01)
        return {"node_id": node.id, "type": node.type, "processed": True}

    async def _safe_call(self, func: Callable, *args, **kwargs) -> None:
        """安全调用回调函数。"""
        try:
            if asyncio.iscoroutinefunction(func):
                await func(*args, **kwargs)
            else:
                func(*args, **kwargs)
        except Exception as _exc:
            logger.debug("Ignored error in workflow_editor/executor.py:112: %s", _exc)

    def get_status(self) -> Dict[str, Any]:
        """获取执行状态。"""
        return {
            "workflow_id": self.workflow.id,
            "workflow_name": self.workflow.name,
            "node_count": len(self.workflow.nodes),
            "edge_count": len(self.workflow.edges),
            "scheduler_status": self.scheduler.get_status(),
        }
