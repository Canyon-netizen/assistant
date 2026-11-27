"""Tests for agents.interrupt — User interrupt mechanism (C-018-1)."""
from __future__ import annotations

import asyncio
import pytest

from agents.interrupt import (
    InterruptedError,
    InterruptibleTask,
    InterruptManager,
    InterruptRequest,
    InterruptState,
    InterruptType,
)


# ────────────────────────── 类型枚举 ──────────────────────────


class TestEnums:
    def test_interrupt_type_values(self):
        assert InterruptType.USER_CANCEL.value == "user_cancel"
        assert InterruptType.USER_PAUSE.value == "user_pause"
        assert InterruptType.PRIORITY_PREEMPT.value == "priority_preempt"
        assert InterruptType.RESOURCE_LIMIT.value == "resource_limit"

    def test_interrupt_state_values(self):
        assert InterruptState.IDLE.value == "idle"
        assert InterruptState.INTERRUPT_REQUESTED.value == "interrupt_requested"
        assert InterruptState.INTERRUPTING.value == "interrupting"
        assert InterruptState.INTERRUPTED.value == "interrupted"
        assert InterruptState.RESUMING.value == "resuming"


# ────────────────────────── InterruptRequest ──────────────────────────


class TestInterruptRequest:
    def test_defaults(self):
        r = InterruptRequest(
            request_id="r1",
            interrupt_type=InterruptType.USER_CANCEL,
            reason="user cancelled",
        )
        assert r.requested_by is None
        assert r.requested_at > 0

    def test_to_dict(self):
        r = InterruptRequest(
            request_id="r1",
            interrupt_type=InterruptType.USER_CANCEL,
            reason="user cancelled",
            requested_by="alice",
        )
        d = r.to_dict()
        assert d["request_id"] == "r1"
        assert d["interrupt_type"] == "user_cancel"
        assert d["requested_by"] == "alice"


# ────────────────────────── InterruptedError ──────────────────────────


class TestInterruptedError:
    def test_message_without_request(self):
        e = InterruptedError(task_id="t1")
        assert "t1" in str(e)
        assert e.task_id == "t1"
        assert e.request is None

    def test_message_with_request(self):
        req = InterruptRequest(
            request_id="r1",
            interrupt_type=InterruptType.USER_PAUSE,
            reason="pause",
        )
        e = InterruptedError(task_id="t1", request=req)
        msg = str(e)
        assert "t1" in msg
        assert "user_pause" in msg
        assert "pause" in msg


# ────────────────────────── InterruptibleTask ──────────────────────────


class TestInterruptibleTask:
    def test_initial_state(self):
        async def fn():
            return "ok"

        t = InterruptibleTask("t1", fn)
        assert t.is_running is False
        assert t.is_interrupted is False
        assert t.state == InterruptState.IDLE

    def test_run_returns_result(self):
        async def fn():
            await asyncio.sleep(0.01)
            return "done"

        t = InterruptibleTask("t1", fn)
        result = asyncio.run(t.run())
        assert result == "done"

    def test_check_interrupt_raises_when_set(self):
        async def fn():
            return "ok"

        t = InterruptibleTask("t1", fn)
        req = InterruptRequest(
            request_id="r1",
            interrupt_type=InterruptType.USER_CANCEL,
            reason="stop",
        )
        t.request_interrupt(req)
        with pytest.raises(InterruptedError):
            asyncio.run(t.check_interrupt())

    def test_check_interrupt_no_op_when_not_set(self):
        async def fn():
            return "ok"

        t = InterruptibleTask("t1", fn)
        asyncio.run(t.check_interrupt())  # 不应抛

    def test_interrupt_handler_invoked(self):
        handler_called = {"n": 0}

        async def fn():
            return "ok"

        async def handler(req):
            handler_called["n"] += 1
            assert req.interrupt_type == InterruptType.USER_CANCEL

        t = InterruptibleTask("t1", fn, interrupt_handler=handler)
        req = InterruptRequest(
            request_id="r1",
            interrupt_type=InterruptType.USER_CANCEL,
            reason="stop",
        )
        t.request_interrupt(req)
        with pytest.raises(InterruptedError):
            asyncio.run(t.check_interrupt())
        assert handler_called["n"] == 1

    def test_sync_coro_supported(self):
        def fn():
            return "sync-ok"

        t = InterruptibleTask("t1", fn)
        result = asyncio.run(t.run())
        assert result == "sync-ok"

    def test_run_interrupts_when_handler_calls_check(self):
        """任务运行中调用 check_interrupt → 抛出。"""
        t_ref = {}  # 用来在 fn 内引用 t

        async def fn():
            for i in range(100):
                await asyncio.sleep(0.001)
                # 在循环里周期性检查
                await t_ref["t"].check_interrupt()

        t = InterruptibleTask("t1", fn)
        t_ref["t"] = t

        async def runner():
            run_task = asyncio.create_task(t.run())
            await asyncio.sleep(0.01)  # 让任务跑几个 iteration
            # 请求中断
            req = InterruptRequest(
                request_id="r1",
                interrupt_type=InterruptType.USER_CANCEL,
                reason="stop",
            )
            t.request_interrupt(req)
            with pytest.raises(InterruptedError):
                await run_task

        asyncio.run(runner())

    def test_to_dict(self):
        async def fn():
            return "ok"

        t = InterruptibleTask("t1", fn)
        d = t.to_dict()
        assert d["task_id"] == "t1"
        assert d["state"] == "idle"
        assert d["is_running"] is False
        assert d["is_interrupted"] is False


# ────────────────────────── InterruptManager 基础流 ──────────────────────────


class TestInterruptManagerBasic:
    def test_register_task_chainable(self):
        m = InterruptManager()

        async def fn():
            return "ok"

        result = m.register_task("t1", fn)
        assert isinstance(result, InterruptibleTask)
        assert "t1" in m._tasks

    def test_register_task_rejects_empty_id(self):
        m = InterruptManager()

        async def fn():
            return "ok"

        with pytest.raises(ValueError):
            m.register_task("", fn)

    def test_remove_task(self):
        m = InterruptManager()

        async def fn():
            return "ok"

        m.register_task("t1", fn)
        assert m.remove_task("t1") is True
        assert m.remove_task("t1") is False  # 第二次返回 False

    def test_request_interrupt_unknown_task(self):
        m = InterruptManager()
        result = m.request_interrupt(
            "nonexistent", InterruptType.USER_CANCEL, "test"
        )
        assert result is None

    def test_request_interrupt_creates_request(self):
        m = InterruptManager()

        async def fn():
            await asyncio.sleep(1.0)

        m.register_task("t1", fn)
        req = m.request_interrupt(
            "t1", InterruptType.USER_CANCEL, "user changed mind", requested_by="alice"
        )
        assert req is not None
        assert req.interrupt_type == InterruptType.USER_CANCEL
        assert req.reason == "user changed mind"
        assert req.requested_by == "alice"
        assert req.request_id in m.get_interrupts()

    def test_request_interrupt_all(self):
        m = InterruptManager()

        async def fn():
            await asyncio.sleep(1.0)

        for i in range(3):
            m.register_task(f"t{i}", fn)
        reqs = m.request_interrupt_all(InterruptType.RESOURCE_LIMIT, "oom")
        assert len(reqs) == 3
        # 所有任务都被标记为中断
        for task in m._tasks.values():
            assert task.is_interrupted


# ────────────────────────── cancel_task / clear ──────────────────────────


class TestCancelAndClear:
    def test_cancel_task_no_task(self):
        m = InterruptManager()

        async def fn():
            return "ok"

        m.register_task("t1", fn)
        # 还没 run,没有 _task
        assert m.cancel_task("t1") is False

    def test_cancel_task_running(self):
        m = InterruptManager()

        async def fn():
            await asyncio.sleep(10.0)
            return "ok"

        t = m.register_task("t1", fn)

        async def runner():
            run_task = asyncio.create_task(t.run())
            await asyncio.sleep(0.01)  # 让它跑起来
            cancelled = m.cancel_task("t1")
            assert cancelled is True
            with pytest.raises(asyncio.CancelledError):
                await run_task

        asyncio.run(runner())

    def test_clear_interrupts_resets_state(self):
        m = InterruptManager()

        async def fn():
            return "ok"

        m.register_task("t1", fn)
        m.request_interrupt("t1", InterruptType.USER_CANCEL, "test")
        assert m.get_state() != InterruptState.IDLE

        m.clear_interrupts()
        assert m.get_interrupts() == []
        assert m.get_state() == InterruptState.IDLE
        assert m._tasks["t1"].is_interrupted is False


# ────────────────────────── 状态查询 ──────────────────────────


class TestStatusQueries:
    def test_get_active_tasks_empty(self):
        m = InterruptManager()
        assert m.get_active_tasks() == []

    def test_get_active_tasks_lists_all(self):
        m = InterruptManager()

        async def fn():
            return "ok"

        m.register_task("t1", fn)
        m.register_task("t2", fn)
        tasks = m.get_active_tasks()
        assert len(tasks) == 2
        assert {t["task_id"] for t in tasks} == {"t1", "t2"}

    def test_get_task(self):
        m = InterruptManager()

        async def fn():
            return "ok"

        t = m.register_task("t1", fn)
        assert m.get_task("t1") is t
        assert m.get_task("nonexistent") is None


# ────────────────────────── 集成冒烟 ──────────────────────────


class TestIntegrationSmoke:
    def test_full_interrupt_flow(self):
        """完整流程: 注册 → 运行 → 中断 → 任务响应。"""
        m = InterruptManager()
        iterations = []

        async def long_task():
            for i in range(100):
                iterations.append(i)
                await asyncio.sleep(0.001)
                # 在循环里检查中断
                task = m.get_task("t1")
                if task:
                    try:
                        await task.check_interrupt()
                    except InterruptedError:
                        raise
            return "done"

        m.register_task("t1", long_task)
        task = m.get_task("t1")

        async def runner():
            run_task = asyncio.create_task(task.run())
            await asyncio.sleep(0.01)  # 跑几个 iteration
            m.request_interrupt("t1", InterruptType.USER_CANCEL, "changed mind")
            with pytest.raises(InterruptedError):
                await run_task

        asyncio.run(runner())
        # 跑了一些但没跑完
        assert len(iterations) > 0
        assert len(iterations) < 100
        assert task.state == InterruptState.INTERRUPTED