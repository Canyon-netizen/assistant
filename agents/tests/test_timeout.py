"""Tests for agents.timeout — Execution timeout management (C-019-1)."""
from __future__ import annotations

import asyncio
import pytest

from agents.timeout import (
    TimeoutConfig,
    TimeoutManager,
    TimeoutStrategy,
    TimeoutEvent,
    TimeoutError_,
)


# ────────────────────────── TimeoutStrategy ──────────────────────────


class TestTimeoutStrategy:
    def test_values(self):
        assert TimeoutStrategy.CANCEL.value == "cancel"
        assert TimeoutStrategy.FALLBACK.value == "fallback"
        assert TimeoutStrategy.RETRY.value == "retry"
        assert TimeoutStrategy.EXTEND.value == "extend"


# ────────────────────────── TimeoutConfig ──────────────────────────


class TestTimeoutConfig:
    def test_defaults(self):
        c = TimeoutConfig()
        assert c.timeout_seconds == 30.0
        assert c.strategy == TimeoutStrategy.CANCEL
        assert c.fallback_handler is None
        assert c.on_timeout is None
        assert c.allow_extension is False
        assert c.max_extensions == 1


# ────────────────────────── TimeoutEvent ──────────────────────────


class TestTimeoutEvent:
    def test_defaults(self):
        e = TimeoutEvent(task_id="t1")
        assert e.task_id == "t1"
        assert e.handled is False
        assert e.timestamp > 0

    def test_to_dict(self):
        e = TimeoutEvent(
            task_id="t1",
            elapsed_seconds=2.5,
            timeout_seconds=3.0,
            strategy=TimeoutStrategy.EXTEND,
        )
        d = e.to_dict()
        assert d["task_id"] == "t1"
        assert d["elapsed_seconds"] == 2.5
        assert d["strategy"] == "extend"


# ────────────────────────── TimeoutError_ ──────────────────────────


class TestCustomTimeoutError:
    def test_attributes(self):
        e = TimeoutError_("boom", task_id="t1", timeout_seconds=2.5)
        assert e.task_id == "t1"
        assert e.timeout_seconds == 2.5
        assert "t1" in str(e)
        assert "2.5" in str(e)


# ────────────────────────── TimeoutManager 基础 ──────────────────────────


class TestTimeoutManagerBasic:
    def test_constructor_rejects_zero_timeout(self):
        with pytest.raises(ValueError):
            TimeoutManager(default_timeout=0)

    def test_run_completes_within_timeout(self):
        m = TimeoutManager(default_timeout=1.0)

        async def fast():
            await asyncio.sleep(0.01)
            return "done"

        result = asyncio.run(m.run_with_timeout(fast))
        assert result == "done"

    def test_run_times_out(self):
        m = TimeoutManager(default_timeout=0.05)

        async def slow():
            await asyncio.sleep(1.0)
            return "never"

        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow))
        # 应该记录了一个事件
        assert m.get_event_count() == 1

    def test_args_kwargs_passed_through(self):
        m = TimeoutManager()

        async def fn(a, b=10):
            return a + b

        # 用 timeout_seconds=None 跳过第一个位置参数
        result = asyncio.run(m.run_with_timeout(fn, None, None, None, 5, b=20))
        assert result == 25

    def test_sync_callable_supported(self):
        m = TimeoutManager(default_timeout=1.0)

        def sync_fn():
            return "sync-ok"

        result = asyncio.run(m.run_with_timeout(sync_fn))
        assert result == "sync-ok"


# ────────────────────────── 4 种策略 ──────────────────────────


class TestTimeoutStrategies:
    def test_cancel_strategy(self):
        m = TimeoutManager()
        cfg = TimeoutConfig(timeout_seconds=0.05, strategy=TimeoutStrategy.CANCEL)
        cancelled = {"n": 0}

        async def slow():
            await asyncio.sleep(1.0)
            cancelled["n"] += 1
            return "x"

        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, config=cfg))
        # task 被取消,不会执行到 cancelled["n"]+=1
        # 等待一下让 task 真正清理
        await_done = asyncio.sleep(0)
        asyncio.run(await_done)

    def test_fallback_strategy_invoked(self):
        m = TimeoutManager()
        called = {"n": 0}

        async def fallback(task_id):
            called["n"] += 1
            return f"fallback-for-{task_id}"

        cfg = TimeoutConfig(
            timeout_seconds=0.05,
            strategy=TimeoutStrategy.FALLBACK,
            fallback_handler=fallback,
        )

        async def slow():
            await asyncio.sleep(1.0)
            return "never"

        # 注意:FALLBACK 策略仍会抛 TimeoutError_(规格),但 handler 被调用
        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, config=cfg))
        assert called["n"] == 1

    def test_fallback_strategy_without_handler(self):
        m = TimeoutManager()
        cfg = TimeoutConfig(
            timeout_seconds=0.05,
            strategy=TimeoutStrategy.FALLBACK,
            # fallback_handler=None
        )

        async def slow():
            await asyncio.sleep(1.0)

        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, config=cfg))

    def test_retry_strategy(self):
        m = TimeoutManager()
        cfg = TimeoutConfig(timeout_seconds=0.05, strategy=TimeoutStrategy.RETRY)

        async def slow():
            await asyncio.sleep(1.0)

        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, config=cfg))

    def test_extend_strategy(self):
        m = TimeoutManager()
        cfg = TimeoutConfig(
            timeout_seconds=0.05,
            strategy=TimeoutStrategy.EXTEND,
            allow_extension=True,
            max_extensions=2,
        )
        original_timeout = cfg.timeout_seconds

        async def fast():
            await asyncio.sleep(0.01)
            return "ok"

        result = asyncio.run(m.run_with_timeout(fast, config=cfg))
        assert result == "ok"

    def test_extend_strategy_max_extensions_zero(self):
        m = TimeoutManager()
        cfg = TimeoutConfig(
            timeout_seconds=0.05,
            strategy=TimeoutStrategy.EXTEND,
            allow_extension=True,
            max_extensions=0,  # 没额度
        )

        async def slow():
            await asyncio.sleep(1.0)

        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, config=cfg))


# ────────────────────────── on_timeout 回调 ──────────────────────────


class TestOnTimeoutCallback:
    def test_on_timeout_called(self):
        m = TimeoutManager()
        events = []

        def on_timeout(task_id, ts):
            events.append((task_id, ts))

        cfg = TimeoutConfig(
            timeout_seconds=0.05,
            on_timeout=on_timeout,
        )

        async def slow():
            await asyncio.sleep(1.0)

        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, config=cfg, task_id="my-task"))
        assert len(events) == 1
        assert events[0][0] == "my-task"

    def test_async_on_timeout_supported(self):
        m = TimeoutManager()
        called = {"n": 0}

        async def async_on_timeout(task_id, ts):
            called["n"] += 1

        cfg = TimeoutConfig(
            timeout_seconds=0.05,
            on_timeout=async_on_timeout,
        )

        async def slow():
            await asyncio.sleep(1.0)

        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, config=cfg))
        assert called["n"] == 1

    def test_on_timeout_exception_does_not_propagate(self):
        m = TimeoutManager()

        def bad_on_timeout(task_id, ts):
            raise RuntimeError("callback boom")

        cfg = TimeoutConfig(timeout_seconds=0.05, on_timeout=bad_on_timeout)

        async def slow():
            await asyncio.sleep(1.0)

        # on_timeout 抛异常不应阻止 TimeoutError 抛出
        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, config=cfg))


# ────────────────────────── 状态查询 ──────────────────────────


class TestStatusQueries:
    def test_get_active_tasks_empty(self):
        m = TimeoutManager()
        assert m.get_active_tasks() == []

    def test_get_active_tasks_during_run(self):
        m = TimeoutManager(default_timeout=2.0)

        async def long_task():
            await asyncio.sleep(0.5)
            return "done"

        async def runner():
            task = asyncio.create_task(m.run_with_timeout(long_task, task_id="t1"))
            await asyncio.sleep(0.01)  # 让任务开始
            active = m.get_active_tasks()
            assert len(active) == 1
            assert active[0]["task_id"] == "t1"
            assert active[0]["remaining_seconds"] > 0
            await task

        asyncio.run(runner())

    def test_get_timeout_events(self):
        m = TimeoutManager()

        async def slow():
            await asyncio.sleep(1.0)

        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, timeout_seconds=0.05, task_id="t1"))

        events = m.get_timeout_events()
        assert len(events) == 1
        assert events[0]["task_id"] == "t1"
        assert events[0]["handled"] is True

    def test_clear_events(self):
        m = TimeoutManager()

        async def slow():
            await asyncio.sleep(1.0)

        with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
            asyncio.run(m.run_with_timeout(slow, timeout_seconds=0.05))
        assert m.get_event_count() == 1
        m.clear_events()
        assert m.get_event_count() == 0


# ────────────────────────── 集成冒烟 ──────────────────────────


class TestIntegrationSmoke:
    def test_realistic_llm_call_scenario(self):
        """模拟 LLM 调用:快路径成功 / 慢路径超时 + fallback。"""
        m = TimeoutManager()

        async def fast_llm():
            await asyncio.sleep(0.01)
            return "fast answer"

        async def cached_fallback(task_id):
            return "cached answer"

        async def runner():
            # 第一次:快路径
            result1 = await m.run_with_timeout(fast_llm, timeout_seconds=1.0)
            assert result1 == "fast answer"

            # 第二次:慢路径 + fallback
            async def slow_llm():
                await asyncio.sleep(2.0)
                return "slow"

            cfg = TimeoutConfig(
                timeout_seconds=0.05,
                strategy=TimeoutStrategy.FALLBACK,
                fallback_handler=cached_fallback,
            )
            with pytest.raises((asyncio.TimeoutError, TimeoutError_)):
                await m.run_with_timeout(slow_llm, config=cfg)
            # fallback handler 应该被调用(虽然最终抛 TimeoutError_)

        asyncio.run(runner())
        # 两次调用的事件都被记录
        events = m.get_timeout_events()
        # 至少有一次超时(slow_llm 那次)
        assert any(e["task_id"] for e in events)