"""workflows.events 模块测试 (C-064-1)。"""
import pytest
from workflows.events import (
    EventType,
    WorkflowEvent,
    EventBus,
    ProgressTracker,
)


class TestEventType:
    """事件类型枚举测试。"""

    def test_event_type_values(self):
        """验证事件类型值正确。"""
        assert EventType.STARTED.value == "workflow_started"
        assert EventType.STEP_STARTED.value == "step_started"
        assert EventType.STEP_COMPLETED.value == "step_completed"
        assert EventType.STEP_FAILED.value == "step_failed"
        assert EventType.PROGRESS.value == "progress"
        assert EventType.COMPLETED.value == "workflow_completed"
        assert EventType.FAILED.value == "workflow_failed"


class TestWorkflowEvent:
    """工作流事件测试。"""

    def test_create_event(self):
        """创建事件基本字段。"""
        event = WorkflowEvent(
            type=EventType.STEP_COMPLETED,
            workflow_name="test_wf",
            step_id="step1",
            progress=0.5,
        )
        assert event.type == EventType.STEP_COMPLETED
        assert event.workflow_name == "test_wf"
        assert event.step_id == "step1"
        assert event.progress == 0.5

    def test_to_dict(self):
        """事件转字典。"""
        event = WorkflowEvent(
            type=EventType.PROGRESS,
            workflow_name="wf",
            progress=0.75,
        )
        d = event.to_dict()
        assert d["type"] == "progress"
        assert d["workflow_name"] == "wf"
        assert d["progress"] == 0.75
        assert "timestamp" in d


class TestEventBus:
    """事件总线测试。"""

    def test_subscribe_emit(self):
        """订阅并触发事件。"""
        bus = EventBus()
        received = []

        def handler(e: WorkflowEvent):
            received.append(e)

        bus.subscribe(EventType.STEP_COMPLETED, handler)
        bus.emit(WorkflowEvent(type=EventType.STEP_COMPLETED, step_id="s1"))

        assert len(received) == 1
        assert received[0].step_id == "s1"

    def test_unsubscribe(self):
        """取消订阅。"""
        bus = EventBus()
        received = []

        def handler(e: WorkflowEvent):
            received.append(e)

        bus.subscribe(EventType.STEP_COMPLETED, handler)
        bus.unsubscribe(EventType.STEP_COMPLETED, handler)
        bus.emit(WorkflowEvent(type=EventType.STEP_COMPLETED))

        assert len(received) == 0

    def test_multiple_handlers(self):
        """多个处理器。"""
        bus = EventBus()
        count = [0, 0]

        def h1(e: WorkflowEvent):
            count[0] += 1

        def h2(e: WorkflowEvent):
            count[1] += 1

        bus.subscribe(EventType.COMPLETED, h1)
        bus.subscribe(EventType.COMPLETED, h2)
        bus.emit(WorkflowEvent(type=EventType.COMPLETED))

        assert count == [1, 1]

    def test_get_history(self):
        """获取事件历史。"""
        bus = EventBus()
        bus.emit(WorkflowEvent(type=EventType.STARTED, workflow_name="wf"))
        bus.emit(WorkflowEvent(type=EventType.PROGRESS, workflow_name="wf", progress=0.5))

        all_events = bus.get_history()
        assert len(all_events) == 2

        started_events = bus.get_history(EventType.STARTED)
        assert len(started_events) == 1

    def test_clear_history(self):
        """清空历史。"""
        bus = EventBus()
        bus.emit(WorkflowEvent(type=EventType.STARTED))
        bus.clear_history()
        assert len(bus.get_history()) == 0

    def test_handler_exception_isolation(self):
        """处理器异常隔离。"""
        bus = EventBus()

        def bad_handler(e: WorkflowEvent):
            raise RuntimeError("handler error")

        bus.subscribe(EventType.COMPLETED, bad_handler)
        bus.emit(WorkflowEvent(type=EventType.COMPLETED))  # 不应抛出

    def test_get_progress(self):
        """获取工作流进度。"""
        bus = EventBus()
        bus.emit(WorkflowEvent(type=EventType.PROGRESS, workflow_name="wf", progress=0.3))
        bus.emit(WorkflowEvent(type=EventType.PROGRESS, workflow_name="wf", progress=0.8))

        assert bus.get_progress("wf") == 0.8
        assert bus.get_progress("unknown") == 0.0


class TestProgressTracker:
    """进度跟踪器测试。"""

    def test_initial_state(self):
        """初始状态。"""
        tracker = ProgressTracker(total_steps=5)
        assert tracker.total_steps == 5
        assert tracker.get_progress() == 0.0
        assert not tracker.is_complete()

    def test_mark_completed(self):
        """标记完成步骤。"""
        tracker = ProgressTracker(total_steps=3)
        tracker.mark_step_completed("s1")
        tracker.mark_step_completed("s2")

        assert len(tracker.completed_steps) == 2
        assert tracker.get_progress() == pytest.approx(2 / 3)

    def test_mark_failed(self):
        """标记失败步骤。"""
        tracker = ProgressTracker(total_steps=4)
        tracker.mark_step_failed("s1")

        assert len(tracker.failed_steps) == 1
        assert tracker.get_progress() == 0.0

    def test_duplicate_step(self):
        """重复标记步骤。"""
        tracker = ProgressTracker(total_steps=2)
        tracker.mark_step_completed("s1")
        tracker.mark_step_completed("s1")  # 重复

        assert len(tracker.completed_steps) == 1

    def test_is_complete(self):
        """完成判断。"""
        tracker = ProgressTracker(total_steps=2)
        tracker.mark_step_completed("s1")
        tracker.mark_step_failed("s2")

        assert tracker.is_complete()
