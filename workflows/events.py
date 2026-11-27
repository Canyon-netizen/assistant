"""workflows.events — 工作流事件流 (C-064-1)。

支持事件订阅 + 推送(用于实时进度通知)。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


class EventType(str, Enum):
    STARTED = "workflow_started"
    STEP_STARTED = "step_started"
    STEP_COMPLETED = "step_completed"
    STEP_FAILED = "step_failed"
    STEP_SKIPPED = "step_skipped"
    PROGRESS = "progress"
    COMPLETED = "workflow_completed"
    FAILED = "workflow_failed"


@dataclass
class WorkflowEvent:
    type: EventType
    workflow_name: str = ""
    step_id: Optional[str] = None
    progress: float = 0.0         # 0-1
    data: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type.value,
            "workflow_name": self.workflow_name,
            "step_id": self.step_id,
            "progress": self.progress,
            "data": self.data,
            "timestamp": self.timestamp,
        }


EventHandler = Callable[[WorkflowEvent], None]


class EventBus:
    """工作流事件总线。

    用法:
        bus = EventBus()
        bus.subscribe(EventType.STEP_COMPLETED, my_handler)
        bus.emit(WorkflowEvent(type=EventType.STEP_COMPLETED, step_id="step1"))
    """

    def __init__(self) -> None:
        self._handlers: Dict[EventType, List[EventHandler]] = {}
        self._history: List[WorkflowEvent] = []

    def subscribe(self, event_type: EventType, handler: EventHandler) -> None:
        self._handlers.setdefault(event_type, []).append(handler)

    def unsubscribe(self, event_type: EventType, handler: EventHandler) -> bool:
        handlers = self._handlers.get(event_type, [])
        if handler in handlers:
            handlers.remove(handler)
            return True
        return False

    def emit(self, event: WorkflowEvent) -> None:
        self._history.append(event)
        # 调用订阅者(异常隔离)
        for handler in self._handlers.get(event.type, []):
            try:
                handler(event)
            except Exception as _exc:
                logger.debug("Ignored error in workflows/events.py:76: %s", _exc)

    def get_history(self, event_type: Optional[EventType] = None) -> List[WorkflowEvent]:
        if event_type is None:
            return list(self._history)
        return [e for e in self._history if e.type == event_type]

    def clear_history(self) -> None:
        self._history.clear()

    def get_progress(self, workflow_name: str) -> float:
        """根据历史算出当前进度(取最近一个 progress 事件或已完成步骤数)。"""
        for e in reversed(self._history):
            if e.workflow_name == workflow_name and e.type == EventType.PROGRESS:
                return e.progress
        return 0.0


class ProgressTracker:
    """工作流进度跟踪器(简化版)。"""

    def __init__(self, total_steps: int) -> None:
        self.total_steps = max(1, total_steps)
        self.completed_steps: List[str] = []
        self.failed_steps: List[str] = []
        self.started_at: Optional[float] = None

    def start(self) -> None:
        self.started_at = time.time()

    def mark_step_completed(self, step_id: str) -> float:
        if step_id not in self.completed_steps:
            self.completed_steps.append(step_id)
        return self.get_progress()

    def mark_step_failed(self, step_id: str) -> float:
        if step_id not in self.failed_steps:
            self.failed_steps.append(step_id)
        return self.get_progress()

    def get_progress(self) -> float:
        return len(self.completed_steps) / self.total_steps

    def is_complete(self) -> bool:
        return len(self.completed_steps) + len(self.failed_steps) >= self.total_steps