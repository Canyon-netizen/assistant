"""agents.interrupt — 用户中断机制。

按 C-018-1 规格实现。提供：

- InterruptType enum: USER_CANCEL / USER_PAUSE / PRIORITY_PREEMPT / RESOURCE_LIMIT
- InterruptState enum: IDLE / INTERRUPT_REQUESTED / INTERRUPTING / INTERRUPTED / RESUMING
- InterruptRequest dataclass: 单个中断请求
- InterruptibleTask: 单个可中断任务(协程包装 + 中断检查)
- InterruptManager: 多任务管理(注册/中断/取消/查询)

设计要点：
- 双层中断：协作式(check_interrupt() 主动检查) + 强制式(asyncio.Task.cancel())
- 任务状态可查(运行中/已中断)
- 支持单任务中断和批量中断
- 中断处理回调可选
- 用 threading.Event 替代 asyncio.Event(避免 Python 3.9 中构造时绑 loop 的问题)
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Union


logger = logging.getLogger(__name__)


# ────────────────────────── 类型 ──────────────────────────


class InterruptType(str, Enum):
    """中断类型。"""
    USER_CANCEL = "user_cancel"
    USER_PAUSE = "user_pause"
    PRIORITY_PREEMPT = "priority_preempt"
    RESOURCE_LIMIT = "resource_limit"


class InterruptState(str, Enum):
    """中断处理状态机。"""
    IDLE = "idle"
    INTERRUPT_REQUESTED = "interrupt_requested"
    INTERRUPTING = "interrupting"
    INTERRUPTED = "interrupted"
    RESUMING = "resuming"


@dataclass
class InterruptRequest:
    """单个中断请求。"""
    request_id: str
    interrupt_type: InterruptType
    reason: str
    requested_at: float = field(default_factory=time.time)
    requested_by: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "interrupt_type": self.interrupt_type.value,
            "reason": self.reason,
            "requested_at": self.requested_at,
            "requested_by": self.requested_by,
        }


class InterruptedError(Exception):
    """任务被中断时抛出的异常(避免与 builtin InterruptedError 冲突,继承 Exception)。"""
    def __init__(self, task_id: str = "", request: Optional[InterruptRequest] = None) -> None:
        self.task_id = task_id
        self.request = request
        msg = f"Task {task_id} was interrupted"
        if request:
            msg += f" ({request.interrupt_type.value}: {request.reason})"
        super().__init__(msg)


# ────────────────────────── InterruptibleTask ──────────────────────────


class InterruptibleTask:
    """单个可中断任务(协程 + 中断信号)。

    用 threading.Event 作为跨 loop 安全的信号:
    - 任何线程/上下文调用 request_interrupt() 都会立即生效
    - check_interrupt() 在事件循环里检查,不需要绑 loop
    """

    def __init__(
        self,
        task_id: str,
        coro: Callable[[], Union[Any, Awaitable[Any]]],
        interrupt_handler: Optional[Callable[[InterruptRequest], Union[Any, Awaitable[Any]]]] = None,
    ) -> None:
        self.task_id = task_id
        self.coro = coro
        self.interrupt_handler = interrupt_handler
        self._task: Optional[asyncio.Task] = None
        self._interrupt_request: Optional[InterruptRequest] = None
        self._interrupted = threading.Event()  # 跨 loop 安全
        self._state: InterruptState = InterruptState.IDLE
        self._started_at: Optional[float] = None
        self._finished_at: Optional[float] = None
        self._result: Any = None

    # ── 控制 ──

    def request_interrupt(self, request: InterruptRequest) -> None:
        """请求中断(协作式)。可在任何线程/上下文调用。"""
        self._interrupt_request = request
        self._interrupted.set()
        self._state = InterruptState.INTERRUPT_REQUESTED
        logger.info("Interrupt requested for task %s: %s", self.task_id, request.reason)

    async def check_interrupt(self) -> None:
        """协作式中断检查 - 在任务循环里周期性调用。

        中断被请求时：
        - 调用 interrupt_handler(若有)
        - 抛出 InterruptedError
        """
        if not self._interrupted.is_set():
            return
        if self.interrupt_handler and self._interrupt_request:
            try:
                result = self.interrupt_handler(self._interrupt_request)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.warning("interrupt_handler raised: %s", e)
        self._state = InterruptState.INTERRUPTING
        raise InterruptedError(self.task_id, self._interrupt_request)

    async def run(self) -> Any:
        """运行任务,被中断时抛 InterruptedError。"""
        self._state = InterruptState.IDLE
        self._interrupted.clear()
        self._started_at = time.time()
        self._task = asyncio.create_task(self._run_inner())

        try:
            result = await self._task
            self._result = result
            self._state = InterruptState.IDLE
            return result
        except InterruptedError:
            self._state = InterruptState.INTERRUPTED
            logger.info("Task %s interrupted successfully", self.task_id)
            raise
        except asyncio.CancelledError:
            self._state = InterruptState.INTERRUPTED
            raise
        finally:
            self._finished_at = time.time()
            self._interrupted.clear()
            self._task = None

    async def _run_inner(self) -> Any:
        """实际运行协程(支持 sync/async)。"""
        result = self.coro()
        if asyncio.iscoroutine(result):
            result = await result
        return result

    # ── 状态 ──

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def is_interrupted(self) -> bool:
        return self._interrupted.is_set()

    @property
    def state(self) -> InterruptState:
        return self._state

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "state": self._state.value,
            "is_running": self.is_running,
            "is_interrupted": self.is_interrupted,
            "started_at": self._started_at,
            "finished_at": self._finished_at,
            "interrupt_request": self._interrupt_request.to_dict() if self._interrupt_request else None,
        }


# ────────────────────────── InterruptManager ──────────────────────────


class InterruptManager:
    """用户打断管理器(管理多个 InterruptibleTask)。"""

    def __init__(self) -> None:
        self._tasks: Dict[str, InterruptibleTask] = {}
        self._active_interrupts: Set[str] = set()
        self._state: InterruptState = InterruptState.IDLE

    # ── 任务注册 ──

    def register_task(
        self,
        task_id: str,
        coro: Callable[[], Union[Any, Awaitable[Any]]],
        interrupt_handler: Optional[Callable[[InterruptRequest], Union[Any, Awaitable[Any]]]] = None,
    ) -> InterruptibleTask:
        """注册可中断任务(支持链式)。"""
        if not task_id:
            raise ValueError("task_id must be non-empty")
        task = InterruptibleTask(task_id, coro, interrupt_handler)
        self._tasks[task_id] = task
        return task

    def remove_task(self, task_id: str) -> bool:
        return self._tasks.pop(task_id, None) is not None

    # ── 中断控制 ──

    def request_interrupt(
        self,
        task_id: str,
        interrupt_type: InterruptType,
        reason: str,
        requested_by: Optional[str] = None,
    ) -> Optional[InterruptRequest]:
        """请求中断指定任务(协作式)。"""
        task = self._tasks.get(task_id)
        if task is None:
            logger.warning("Task %s not found", task_id)
            return None

        request = InterruptRequest(
            request_id=uuid.uuid4().hex[:8],
            interrupt_type=interrupt_type,
            reason=reason,
            requested_by=requested_by,
        )
        task.request_interrupt(request)
        self._active_interrupts.add(request.request_id)
        self._state = InterruptState.INTERRUPT_REQUESTED
        return request

    def request_interrupt_all(
        self,
        interrupt_type: InterruptType,
        reason: str,
        requested_by: Optional[str] = None,
    ) -> List[InterruptRequest]:
        """批量中断所有任务。"""
        requests: List[InterruptRequest] = []
        for task_id in list(self._tasks.keys()):
            req = self.request_interrupt(task_id, interrupt_type, reason, requested_by)
            if req is not None:
                requests.append(req)
        return requests

    def cancel_task(self, task_id: str) -> bool:
        """强制取消(asyncio.Task.cancel())。"""
        task = self._tasks.get(task_id)
        if task is None or task._task is None:
            return False
        task._task.cancel()
        logger.info("Task %s cancelled", task_id)
        return True

    # ── 状态查询 ──

    def get_active_tasks(self) -> List[Dict[str, Any]]:
        return [
            {"task_id": tid, **task.to_dict()}
            for tid, task in self._tasks.items()
        ]

    def get_interrupts(self) -> List[str]:
        return list(self._active_interrupts)

    def get_task(self, task_id: str) -> Optional[InterruptibleTask]:
        return self._tasks.get(task_id)

    def get_state(self) -> InterruptState:
        return self._state

    # ── 清理 ──

    def clear_interrupts(self) -> None:
        """清除所有中断状态。"""
        self._active_interrupts.clear()
        for task in self._tasks.values():
            task._interrupted.clear()
            task._interrupt_request = None
            if task._state in (InterruptState.INTERRUPT_REQUESTED, InterruptState.INTERRUPTING, InterruptState.INTERRUPTED):
                task._state = InterruptState.IDLE
        self._state = InterruptState.IDLE