"""Tests for agents.retry — Automatic retry mechanism (C-015-1)."""
from __future__ import annotations

import asyncio
import time

import pytest

from agents.retry import (
    RetryConfig,
    RetryError,
    RetryManager,
    RetryStrategy,
    with_retry,
)


# ────────────────────────── RetryConfig ──────────────────────────


class TestRetryConfig:
    def test_defaults(self):
        c = RetryConfig()
        assert c.max_attempts == 3
        assert c.base_delay == 1.0
        assert c.max_delay == 60.0
        assert c.strategy == RetryStrategy.EXPONENTIAL
        assert c.jitter is True
        assert c.retryable_exceptions == (Exception,)

    def test_rejects_max_attempts_zero(self):
        with pytest.raises(ValueError):
            RetryConfig(max_attempts=0)

    def test_rejects_negative_base_delay(self):
        with pytest.raises(ValueError):
            RetryConfig(base_delay=-1.0)

    def test_rejects_max_delay_smaller_than_base(self):
        with pytest.raises(ValueError):
            RetryConfig(base_delay=5.0, max_delay=2.0)

    def test_rejects_inverted_jitter_range(self):
        with pytest.raises(ValueError):
            RetryConfig(jitter_range=(2.0, 1.0))


# ────────────────────────── 延迟策略 ──────────────────────────


class TestDelayStrategy:
    def test_fixed_strategy(self):
        m = RetryManager(RetryConfig(strategy=RetryStrategy.FIXED, base_delay=1.0, jitter=False))
        assert m.calculate_delay(1) == 1.0
        assert m.calculate_delay(2) == 1.0
        assert m.calculate_delay(5) == 1.0

    def test_linear_strategy(self):
        m = RetryManager(RetryConfig(strategy=RetryStrategy.LINEAR, base_delay=1.0, jitter=False))
        assert m.calculate_delay(1) == 1.0
        assert m.calculate_delay(2) == 2.0
        assert m.calculate_delay(5) == 5.0

    def test_exponential_strategy(self):
        m = RetryManager(RetryConfig(strategy=RetryStrategy.EXPONENTIAL, base_delay=1.0, jitter=False))
        assert m.calculate_delay(1) == 1.0
        assert m.calculate_delay(2) == 2.0
        assert m.calculate_delay(3) == 4.0
        assert m.calculate_delay(4) == 8.0

    def test_fibonacci_strategy(self):
        m = RetryManager(RetryConfig(strategy=RetryStrategy.FIBONACCI, base_delay=1.0, jitter=False))
        # 1, 1, 2, 3, 5, 8, 13
        assert m.calculate_delay(1) == 1.0
        assert m.calculate_delay(2) == 1.0
        assert m.calculate_delay(3) == 2.0
        assert m.calculate_delay(4) == 3.0
        assert m.calculate_delay(5) == 5.0

    def test_max_delay_cap(self):
        m = RetryManager(RetryConfig(strategy=RetryStrategy.EXPONENTIAL, base_delay=1.0, max_delay=5.0, jitter=False))
        assert m.calculate_delay(10) == 5.0  # 1024 被截到 5

    def test_jitter_applied(self):
        m = RetryManager(RetryConfig(strategy=RetryStrategy.FIXED, base_delay=2.0, jitter=True, jitter_range=(0.5, 1.5)))
        delays = [m.calculate_delay(1) for _ in range(20)]
        # 抖动后应该不全等于 2.0
        assert any(d != 2.0 for d in delays)
        # 但仍在合理范围内
        assert all(1.0 <= d <= 3.0 for d in delays)

    def test_no_jitter_when_disabled(self):
        m = RetryManager(RetryConfig(strategy=RetryStrategy.FIXED, base_delay=2.0, jitter=False))
        for _ in range(10):
            assert m.calculate_delay(1) == 2.0


# ────────────────────────── execute_with_retry ──────────────────────────


class TestExecuteWithRetry:
    def test_succeeds_on_first_try(self):
        m = RetryManager(RetryConfig(max_attempts=3, base_delay=0.001, jitter=False))

        def success():
            return "ok"

        result = asyncio.run(m.execute_with_retry(success))
        assert result == "ok"
        stats = m.get_stats()
        assert stats["total_attempts"] == 1
        assert stats["successful_retries"] == 0
        assert stats["failed_retries"] == 0

    def test_succeeds_after_retries(self):
        m = RetryManager(RetryConfig(max_attempts=3, base_delay=0.001, jitter=False))
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("transient")
            return "ok"

        result = asyncio.run(m.execute_with_retry(flaky))
        assert result == "ok"
        assert calls["n"] == 3
        stats = m.get_stats()
        assert stats["total_attempts"] == 3
        assert stats["successful_retries"] == 1

    def test_raises_retry_error_when_exhausted(self):
        m = RetryManager(RetryConfig(max_attempts=2, base_delay=0.001, jitter=False))

        def always_fail():
            raise ValueError("nope")

        with pytest.raises(RetryError) as exc_info:
            asyncio.run(m.execute_with_retry(always_fail))
        assert exc_info.value.attempts == 2
        assert isinstance(exc_info.value.last_exception, ValueError)

    def test_non_retryable_exception_propagates_immediately(self):
        m = RetryManager(RetryConfig(
            max_attempts=5, base_delay=0.001, jitter=False,
            retryable_exceptions=(ValueError,),  # 不含 TypeError
        ))

        def raise_type_error():
            raise TypeError("not retryable")

        with pytest.raises(TypeError):
            asyncio.run(m.execute_with_retry(raise_type_error))
        # 不应被重试
        assert m.get_stats()["total_attempts"] == 1

    def test_async_function_supported(self):
        m = RetryManager(RetryConfig(max_attempts=3, base_delay=0.001, jitter=False))

        async def async_fn():
            return "async-ok"

        result = asyncio.run(m.execute_with_retry(async_fn))
        assert result == "async-ok"

    def test_async_with_retries(self):
        m = RetryManager(RetryConfig(max_attempts=3, base_delay=0.001, jitter=False))
        calls = {"n": 0}

        async def flaky_async():
            calls["n"] += 1
            if calls["n"] < 2:
                raise ConnectionError("net down")
            return "ok"

        result = asyncio.run(m.execute_with_retry(flaky_async))
        assert result == "ok"
        assert calls["n"] == 2

    def test_on_retry_callback_invoked(self):
        retries = []

        def on_retry(attempt, exc, delay):
            retries.append((attempt, type(exc).__name__, delay))

        m = RetryManager(RetryConfig(
            max_attempts=3, base_delay=0.001, jitter=False, on_retry=on_retry,
        ))

        def always_fail():
            raise RuntimeError("x")

        with pytest.raises(RetryError):
            asyncio.run(m.execute_with_retry(always_fail))
        # 应该调了 2 次（最后 1 次不再重试）
        assert len(retries) == 2
        assert retries[0][0] == 1
        assert retries[1][0] == 2

    def test_on_retry_exception_does_not_break(self):
        def bad_callback(attempt, exc, delay):
            raise RuntimeError("callback boom")

        m = RetryManager(RetryConfig(
            max_attempts=2, base_delay=0.001, jitter=False, on_retry=bad_callback,
        ))

        def always_fail():
            raise ValueError("x")

        # 回调抛异常不应影响重试本身
        with pytest.raises(RetryError):
            asyncio.run(m.execute_with_retry(always_fail))

    def test_sync_entrypoint(self):
        m = RetryManager(RetryConfig(max_attempts=2, base_delay=0.001, jitter=False))

        def success():
            return "sync-ok"

        result = m.execute_with_retry_sync(success)
        assert result == "sync-ok"

    def test_args_and_kwargs_passed_through(self):
        m = RetryManager(RetryConfig(max_attempts=2, base_delay=0.001, jitter=False))

        def fn(a, b, c=None):
            return a + b + (c or 0)

        result = asyncio.run(m.execute_with_retry(fn, 1, 2, c=3))
        assert result == 6


# ────────────────────────── 装饰器 ──────────────────────────


class TestWithRetryDecorator:
    def test_async_decorator(self):
        call_count = {"n": 0}

        @with_retry(RetryConfig(max_attempts=3, base_delay=0.001, jitter=False))
        async def flaky():
            call_count["n"] += 1
            if call_count["n"] < 2:
                raise RuntimeError("transient")
            return "decorated-ok"

        result = asyncio.run(flaky())
        assert result == "decorated-ok"
        assert call_count["n"] == 2

    def test_sync_decorator(self):
        @with_retry(RetryConfig(max_attempts=3, base_delay=0.001, jitter=False))
        def fn():
            return "sync-decorated"

        result = fn()
        assert result == "sync-decorated"

    def test_sync_decorator_with_retries(self):
        call_count = {"n": 0}

        @with_retry(RetryConfig(max_attempts=3, base_delay=0.001, jitter=False))
        def flaky():
            call_count["n"] += 1
            if call_count["n"] < 3:
                raise ValueError("x")
            return "ok"

        result = flaky()
        assert result == "ok"
        assert call_count["n"] == 3

    def test_default_decorator_uses_defaults(self):
        @with_retry()
        def fn():
            return "default-config"

        result = fn()
        assert result == "default-config"


# ────────────────────────── 统计 ──────────────────────────


class TestStats:
    def test_initial_stats_zero(self):
        m = RetryManager()
        stats = m.get_stats()
        assert stats["total_attempts"] == 0
        assert stats["successful_retries"] == 0
        assert stats["failed_retries"] == 0
        assert stats["total_delay_ms"] == 0

    def test_stats_track_attempts(self):
        m = RetryManager(RetryConfig(max_attempts=3, base_delay=0.001, jitter=False))

        def fail():
            raise RuntimeError("x")

        with pytest.raises(RetryError):
            asyncio.run(m.execute_with_retry(fail))

        stats = m.get_stats()
        assert stats["total_attempts"] == 3
        assert stats["failed_retries"] == 1

    def test_reset_stats(self):
        m = RetryManager(RetryConfig(max_attempts=2, base_delay=0.001, jitter=False))

        def fail():
            raise RuntimeError("x")

        with pytest.raises(RetryError):
            asyncio.run(m.execute_with_retry(fail))

        m.reset_stats()
        stats = m.get_stats()
        assert stats["total_attempts"] == 0


# ────────────────────────── RetryError ──────────────────────────


class TestRetryError:
    def test_message_with_exception(self):
        e = RetryError(attempts=3, last_exception=ValueError("bad"))
        msg = str(e)
        assert "3 attempts" in msg
        assert "ValueError" in msg
        assert "bad" in msg

    def test_message_without_exception(self):
        e = RetryError(attempts=5)
        msg = str(e)
        assert "5 attempts" in msg

    def test_attributes(self):
        orig = RuntimeError("original")
        e = RetryError(attempts=2, last_exception=orig)
        assert e.attempts == 2
        assert e.last_exception is orig


# ────────────────────────── 集成:与已有组件(冒烟) ──────────────────────────


class TestIntegrationSmoke:
    def test_retry_then_succeed_via_callback(self):
        """完整链路:重试 → 计数 → 最终成功 → 回调被触发。"""
        events = []

        def on_retry(attempt, exc, delay):
            events.append(f"retry {attempt}: {type(exc).__name__}")

        config = RetryConfig(
            max_attempts=4,
            base_delay=0.001,
            jitter=False,
            strategy=RetryStrategy.EXPONENTIAL,
            on_retry=on_retry,
        )
        m = RetryManager(config)

        async def flaky():
            if len(events) < 2:
                raise ConnectionError("net")
            return "done"

        result = asyncio.run(m.execute_with_retry(flaky))
        assert result == "done"
        assert len(events) == 2
        assert "retry 1" in events[0]
        assert "retry 2" in events[1]