"""工作流调试器核心。

支持断点、步进执行等调试功能。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from workflow_editor.definition import Node, Workflow
from workflow_editor.scheduler import ParallelScheduler
import logging
logger = logging.getLogger(__name__)


class DebugCommand(str, Enum):
    """调试命令。"""
    STEP_OVER = "step_over"  # 步过
    STEP_INTO = "step_into"  # 步入
    STEP_OUT = "step_out"  # 步出
    CONTINUE = "continue"  # 继续
    PAUSE = "pause"  # 暂停
    STOP = "stop"  # 停止


class DebugEvent(str, Enum):
    """调试事件。"""
    BREAKPOINT = "breakpoint"
    STEP = "step"
    PAUSE = "pause"
    RESUME = "resume"
    COMPLETE = "complete"
    ERROR = "error"


@dataclass
class DebugState:
    """调试状态。"""
    is_debugging: bool = False
    is_paused: bool = False
    current_node: Optional[str] = None
    breakpoints: List[str] = field(default_factory=list)
    step_mode: bool = False


@dataclass
class DebugFrame:
    """调试帧。"""
    node_id: str
    node: Node
    inputs: Dict[str, Any] = field(default_factory=dict)
    outputs: Optional[Any] = None
    line: int = 0


class WorkflowDebugger:
    """工作流调试器。"""

    def __init__(self, workflow: Workflow, executor: Optional[Callable] = None):
        self.workflow = workflow
        self.executor = executor
        self.state = DebugState()
        self._on_event: Optional[Callable] = None
        self._event_queue: asyncio.Queue = asyncio.Queue()
        self._tasks: Dict[str, asyncio.Task] = {}

    def set_breakpoint(self, node_id: str) -> None:
        """设置断点。"""
        if node_id not in self.state.breakpoints:
            self.state.breakpoints.append(node_id)

    def remove_breakpoint(self, node_id: str) -> bool:
        """移除断点。"""
        if node_id in self.state.breakpoints:
            self.state.breakpoints.remove(node_id)
            return True
        return False

    def clear_breakpoints(self) -> None:
        """清除所有断点。"""
        self.state.breakpoints.clear()

    def toggle_breakpoint(self, node_id: str) -> bool:
        """切换断点。"""
        if node_id in self.state.breakpoints:
            self.remove_breakpoint(node_id)
            return False
        else:
            self.set_breakpoint(node_id)
            return True

    def is_breakpoint(self, node_id: str) -> bool:
        """检查节点是否有断点。"""
        return node_id in self.state.breakpoints

    def set_event_handler(self, handler: Callable) -> None:
        """设置事件处理器。"""
        self._on_event = handler

    async def _emit_event(self, event: DebugEvent, data: Dict[str, Any]) -> None:
        """发送调试事件。"""
        event_data = {"type": event.value, **data}
        await self._event_queue.put(event_data)
        if self._on_event:
            try:
                if asyncio.iscoroutinefunction(self._on_event):
                    await self._on_event(event_data)
                else:
                    self._on_event(event_data)
            except Exception as _exc:
                logger.debug("Ignored error in workflow_editor/debugger.py:110: %s", _exc)

    async def debug_execute(self, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """调试模式执行。"""
        self.state.is_debugging = True
        self.state.is_paused = False

        await self._emit_event(DebugEvent.RESUME, {})

        scheduler = ParallelScheduler(self.workflow, self._create_debug_executor())

        try:
            results = await scheduler.run(context or {})
            await self._emit_event(DebugEvent.COMPLETE, {"results": results})
            return results
        except Exception as e:
            await self._emit_event(DebugEvent.ERROR, {"error": str(e)})
            raise
        finally:
            self.state.is_debugging = False

    def _create_debug_executor(self):
        """创建调试执行器。"""
        original_executor = self.executor

        async def debug_executor(node: Node, inputs: Dict[str, Any], ctx: Dict[str, Any]):
            self.state.current_node = node.id

            # 检查是否是断点
            if self.is_breakpoint(node.id):
                self.state.is_paused = True
                await self._emit_event(DebugEvent.BREAKPOINT, {
                    "node_id": node.id,
                    "node_type": node.type,
                    "inputs": inputs,
                })
                # 等待用户继续
                await self._wait_for_continue()

            # 发送步进事件
            if self.state.step_mode:
                await self._emit_event(DebugEvent.STEP, {
                    "node_id": node.id,
                    "node_type": node.type,
                })
                self.state.is_paused = True
                await self._wait_for_continue()

            # 执行节点
            if original_executor:
                return await original_executor(node, inputs, ctx)
            return {"node_id": node.id, "processed": True}

        return debug_executor

    async def _wait_for_continue(self) -> None:
        """等待用户继续执行。"""
        while self.state.is_paused:
            await asyncio.sleep(0.1)

    async def send_command(self, command: DebugCommand) -> None:
        """发送调试命令。"""
        if command == DebugCommand.CONTINUE:
            self.state.step_mode = False
            self.state.is_paused = False
        elif command == DebugCommand.STEP_OVER:
            self.state.step_mode = True
            self.state.is_paused = False
        elif command == DebugCommand.PAUSE:
            self.state.is_paused = True
            await self._emit_event(DebugEvent.PAUSE, {"node_id": self.state.current_node})
        elif command == DebugCommand.STOP:
            self.state.is_paused = False
            self.state.is_debugging = False
            for task in self._tasks.values():
                task.cancel()

    def get_breakpoints(self) -> List[str]:
        """获取所有断点。"""
        return list(self.state.breakpoints)

    def get_state(self) -> Dict[str, Any]:
        """获取调试状态。"""
        return {
            "is_debugging": self.state.is_debugging,
            "is_paused": self.state.is_paused,
            "current_node": self.state.current_node,
            "breakpoints": self.state.breakpoints,
        }
