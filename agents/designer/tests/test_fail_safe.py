"""Tests for agents.designer.fail_safe — Fail-safe (C-049-1)."""
from __future__ import annotations

import asyncio
import pytest

from agents.designer.fail_safe import (
    FailEvent,
    FailLevel,
    FailSafe,
    FailSafeAction,
)


class TestFailLevel:
    def test_values(self):
        assert FailLevel.WARN.value == "warn"
        assert FailLevel.DEGRADE.value == "degrade"
        assert FailLevel.FALLBACK.value == "fallback"
        assert FailLevel.ABORT.value == "abort"


class TestFailSafeAction:
    def test_defaults(self):
        a = FailSafeAction(level=FailLevel.WARN)
        assert a.handler is None
        assert a.fallback_value is None


class TestFailSafe:
    def test_execute_success_no_action(self):
        safe = FailSafe()
        assert safe.execute("t1", lambda: "ok") == "ok"

    def test_warn_level_returns_none(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(level=FailLevel.WARN))
        result = safe.execute("t1", lambda: 1 / 0)
        assert result is None
        assert safe.get_failure_count("t1") == 1

    def test_fallback_with_value(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(
            level=FailLevel.FALLBACK, fallback_value="default",
        ))
        result = safe.execute("t1", lambda: 1 / 0)
        assert result == "default"

    def test_fallback_with_handler(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(
            level=FailLevel.FALLBACK,
            handler=lambda: "handled",
        ))
        result = safe.execute("t1", lambda: 1 / 0)
        assert result == "handled"

    def test_fallback_handler_also_fails(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(
            level=FailLevel.FALLBACK,
            handler=lambda: 1 / 0,
            fallback_value="safe-default",
        ))
        result = safe.execute("t1", lambda: 1 / 0)
        assert result == "safe-default"

    def test_abort_level_propagates(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(level=FailLevel.ABORT))
        with pytest.raises(ZeroDivisionError):
            safe.execute("t1", lambda: 1 / 0)

    def test_no_action_registered_propagates(self):
        safe = FailSafe()
        with pytest.raises(ZeroDivisionError):
            safe.execute("unregistered", lambda: 1 / 0)

    def test_async_execute(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(
            level=FailLevel.FALLBACK, fallback_value="async-fallback",
        ))

        async def async_fn():
            raise RuntimeError("async fail")

        result = asyncio.run(safe.execute_async("t1", async_fn))
        assert result == "async-fallback"

    def test_async_execute_success(self):
        safe = FailSafe()

        async def async_fn():
            return "async-ok"

        result = asyncio.run(safe.execute_async("t1", async_fn))
        assert result == "async-ok"

    def test_args_kwargs_passed_through(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(
            level=FailLevel.FALLBACK,
            handler=lambda a, b=10: a + b,
            fallback_value="default",
        ))

        def risky(a, b=10):
            raise RuntimeError("boom")

        # risky 失败 → handler 用相同 args/kwargs 调用
        result = safe.execute("t1", risky, 1, b=2)
        assert result == 3  # handler(1, b=2) = 1 + 2

    def test_unregister(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(level=FailLevel.WARN))
        assert safe.unregister("t1") is True
        assert safe.unregister("t1") is False  # 第二次返回 False

    def test_get_events_all(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(level=FailLevel.WARN))
        safe.register("t2", FailSafeAction(level=FailLevel.WARN))
        safe.execute("t1", lambda: 1 / 0)
        safe.execute("t2", lambda: 1 / 0)
        assert len(safe.get_events()) == 2

    def test_get_events_for_target(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(level=FailLevel.WARN))
        safe.register("t2", FailSafeAction(level=FailLevel.WARN))
        safe.execute("t1", lambda: 1 / 0)
        safe.execute("t2", lambda: 1 / 0)
        events_t1 = safe.get_events("t1")
        assert len(events_t1) == 1
        assert events_t1[0].target == "t1"

    def test_clear_events(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(level=FailLevel.WARN))
        safe.execute("t1", lambda: 1 / 0)
        assert len(safe.get_events()) == 1
        safe.clear_events()
        assert safe.get_events() == []

    def test_is_healthy(self):
        safe = FailSafe()
        safe.register("t1", FailSafeAction(level=FailLevel.WARN))
        assert safe.is_healthy("t1")
        for _ in range(3):
            safe.execute("t1", lambda: 1 / 0)
        assert safe.is_healthy("t1", threshold=5)
        assert not safe.is_healthy("t1", threshold=2)


class TestIntegrationSmoke:
    def test_realistic_llm_scenario(self):
        """LLM 调用失败 → fallback 返回缓存结果。"""
        safe = FailSafe()

        cached_results = {
            "什么是 RAG?": "检索增强生成: 先检索,再生成。",
            "什么是 CoT?": "思维链: 一步步推理。",
        }

        def handler(q):
            return cached_results.get(q, "暂无缓存")

        safe.register("llm_call", FailSafeAction(
            level=FailLevel.FALLBACK, handler=handler,
            fallback_value="我不知道",
        ))

        def risky_llm(q):
            raise ConnectionError("API 挂了")

        result = safe.execute("llm_call", risky_llm, "什么是 RAG?")
        assert "检索增强" in result

        result2 = safe.execute("llm_call", risky_llm, "什么是冷门的?")
        # handler 接 args,kwargs("什么是冷门的?") → 返回 cached_results 里的 fallback "暂无缓存"
        assert result2 == "暂无缓存"