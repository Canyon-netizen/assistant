"""Tests for agents.fallback — Multi-strategy fallback mechanism (C-016-1)."""
from __future__ import annotations

import asyncio
import pytest

from agents.fallback import (
    FallbackManager,
    FallbackResult,
    FallbackStatus,
    FallbackStrategy,
)


# ────────────────────────── FallbackStatus / Result ──────────────────────────


class TestFallbackStatus:
    def test_values(self):
        assert FallbackStatus.PRIMARY.value == "primary"
        assert FallbackStatus.FALLBACK.value == "fallback"
        assert FallbackStatus.FAILED.value == "failed"


class TestFallbackResult:
    def test_defaults(self):
        r = FallbackResult(status=FallbackStatus.PRIMARY, strategy_name="x")
        assert r.result is None
        assert r.error is None
        assert r.attempts == 0
        assert r.latency_ms == 0.0
        assert r.tried_strategies == []

    def test_ok_property(self):
        assert FallbackResult(status=FallbackStatus.PRIMARY, strategy_name="x").ok is True
        assert FallbackResult(status=FallbackStatus.FALLBACK, strategy_name="x").ok is True
        assert FallbackResult(status=FallbackStatus.FAILED, strategy_name="x").ok is False

    def test_to_dict(self):
        r = FallbackResult(
            status=FallbackStatus.PRIMARY,
            strategy_name="main",
            result="hello",
            attempts=2,
            latency_ms=10.5,
            tried_strategies=["main"],
        )
        d = r.to_dict()
        assert d["status"] == "primary"
        assert d["strategy_name"] == "main"
        assert d["result"] == "hello"
        assert d["attempts"] == 2


# ────────────────────────── FallbackManager 基础流 ──────────────────────────


class TestFallbackManagerBasic:
    def test_empty_strategies_returns_failed(self):
        m = FallbackManager()
        result = asyncio.run(m.execute(q="x"))
        assert result.status == FallbackStatus.FAILED
        assert result.strategy_name == "none"

    def test_primary_succeeds_immediately(self):
        m = FallbackManager()

        def primary(q):
            return f"main: {q}"

        m.add_strategy_handler("primary", primary)
        result = asyncio.run(m.execute(q="x"))
        assert result.status == FallbackStatus.PRIMARY
        assert result.strategy_name == "primary"
        assert result.result == "main: x"
        assert result.attempts == 1

    def test_falls_back_to_next_strategy_on_failure(self):
        m = FallbackManager()

        def primary(q):
            raise RuntimeError("primary down")

        def backup(q):
            return f"backup: {q}"

        m.add_strategy_handler("primary", primary)
        m.add_strategy_handler("backup", backup)
        result = asyncio.run(m.execute(q="x"))
        assert result.status == FallbackStatus.FALLBACK
        assert result.strategy_name == "backup"
        assert result.result == "backup: x"
        assert "primary" in result.tried_strategies
        assert "backup" in result.tried_strategies

    def test_all_strategies_fail(self):
        m = FallbackManager()

        def fail1(q):
            raise RuntimeError("1")

        def fail2(q):
            raise ValueError("2")

        m.add_strategy_handler("p1", fail1)
        m.add_strategy_handler("p2", fail2)
        result = asyncio.run(m.execute(q="x"))
        assert result.status == FallbackStatus.FAILED
        # 错误信息应包含所有尝试过的策略
        assert "p1" in result.error or "p2" in result.error
        # 都尝试过
        assert "p1" in result.tried_strategies
        assert "p2" in result.tried_strategies

    def test_sync_entrypoint(self):
        m = FallbackManager()
        m.add_strategy_handler("p", lambda: "ok")
        result = m.execute_sync()
        assert result.status == FallbackStatus.PRIMARY
        assert result.result == "ok"


# ────────────────────────── 异步与超时 ──────────────────────────


class TestAsyncAndTimeout:
    def test_async_handler_supported(self):
        m = FallbackManager()

        async def async_primary(q):
            await asyncio.sleep(0.01)
            return f"async: {q}"

        m.add_strategy_handler("primary", async_primary)
        result = asyncio.run(m.execute(q="x"))
        assert result.result == "async: x"

    def test_timeout_triggers_fallback(self):
        m = FallbackManager()

        async def slow(q):
            await asyncio.sleep(1.0)
            return "slow"

        def fast(q):
            return "fast"

        m.add_strategy_handler("slow", slow, timeout=0.05)
        m.add_strategy_handler("fast", fast, timeout=1.0)
        result = asyncio.run(m.execute(q="x"))
        assert result.strategy_name == "fast"
        assert result.result == "fast"

    def test_retry_within_strategy(self):
        m = FallbackManager()
        calls = {"n": 0}

        def flaky(q):
            calls["n"] += 1
            if calls["n"] < 2:
                raise RuntimeError("transient")
            return f"recovered: {q}"

        m.add_strategy_handler("flaky", flaky, retry_count=3)
        result = asyncio.run(m.execute(q="x"))
        assert result.attempts == 2
        assert result.result == "recovered: x"


# ────────────────────────── 策略管理 ──────────────────────────


class TestStrategyManagement:
    def test_add_strategy_chainable(self):
        m = FallbackManager()
        result = m.add_strategy_handler("p", lambda: "ok")
        assert result is m

    def test_disable_strategy(self):
        m = FallbackManager()
        m.add_strategy_handler("primary", lambda: "main")
        m.add_strategy_handler("backup", lambda: "backup")
        m.disable_strategy("primary")
        result = asyncio.run(m.execute())
        assert result.strategy_name == "backup"

    def test_disable_unknown_strategy_returns_false(self):
        m = FallbackManager()
        m.add_strategy_handler("p", lambda: "ok")
        assert m.disable_strategy("nonexistent") is False

    def test_enable_strategy(self):
        m = FallbackManager()
        m.add_strategy_handler("primary", lambda: "main")
        m.add_strategy_handler("backup", lambda: "backup")
        m.disable_strategy("primary")
        m.enable_strategy("primary")
        result = asyncio.run(m.execute())
        assert result.strategy_name == "primary"

    def test_disabled_strategies_skipped(self):
        m = FallbackManager()
        m.add_strategy_handler("p1", lambda: "1")
        m.add_strategy_handler("p2", lambda: "2")
        m.disable_strategy("p1")
        m.disable_strategy("p2")
        m.add_strategy_handler("p3", lambda: "3")
        result = asyncio.run(m.execute())
        assert result.strategy_name == "p3"

    def test_reset_enables_all(self):
        m = FallbackManager()
        m.add_strategy_handler("p1", lambda: "1")
        m.add_strategy_handler("p2", lambda: "2")
        m.disable_strategy("p1")
        m.disable_strategy("p2")
        m.reset()
        assert all(s.enabled for s in m.strategies)
        assert m.get_status() == FallbackStatus.PRIMARY

    def test_add_strategy_rejects_empty_name(self):
        m = FallbackManager()
        with pytest.raises(ValueError):
            m.add_strategy_handler("", lambda: "x")

    def test_list_strategies(self):
        m = FallbackManager()
        m.add_strategy_handler("p1", lambda: "1", timeout=5.0, retry_count=2)
        m.disable_strategy("p1")
        info = m.list_strategies()
        assert len(info) == 1
        assert info[0]["name"] == "p1"
        assert info[0]["enabled"] is False
        assert info[0]["timeout"] == 5.0
        assert info[0]["retry_count"] == 2


# ────────────────────────── FallbackStrategy ──────────────────────────


class TestFallbackStrategy:
    def test_defaults(self):
        def fn():
            pass
        s = FallbackStrategy(name="x", handler=fn)
        assert s.timeout == 30.0
        assert s.enabled is True
        assert s.retry_count == 1

    def test_custom_values(self):
        def fn():
            pass
        s = FallbackStrategy(
            name="custom",
            handler=fn,
            timeout=10.0,
            enabled=False,
            retry_count=3,
        )
        assert s.timeout == 10.0
        assert s.enabled is False
        assert s.retry_count == 3


# ────────────────────────── 状态追踪 ──────────────────────────


class TestStatusTracking:
    def test_initial_status_is_primary(self):
        m = FallbackManager()
        assert m.get_status() == FallbackStatus.PRIMARY

    def test_status_after_primary_success(self):
        m = FallbackManager()
        m.add_strategy_handler("p", lambda: "ok")
        asyncio.run(m.execute())
        assert m.get_status() == FallbackStatus.PRIMARY

    def test_status_after_fallback(self):
        m = FallbackManager()

        def fail():
            raise RuntimeError()

        m.add_strategy_handler("p1", fail)
        m.add_strategy_handler("p2", lambda: "ok")
        asyncio.run(m.execute())
        assert m.get_status() == FallbackStatus.FALLBACK

    def test_status_after_all_failed(self):
        m = FallbackManager()

        def fail():
            raise RuntimeError()

        m.add_strategy_handler("p1", fail)
        m.add_strategy_handler("p2", fail)
        asyncio.run(m.execute())
        assert m.get_status() == FallbackStatus.FAILED


# ────────────────────────── 集成:多策略链(冒烟) ──────────────────────────


class TestIntegrationSmoke:
    def test_three_tier_fallback_chain(self):
        """真实场景: 主 → 备用 → 缓存。"""
        m = FallbackManager()

        def primary(q):
            raise ConnectionError("网络不可达")

        def backup(q):
            raise TimeoutError("备用超时")

        def cache(q):
            return f"缓存结果: {q}"

        m.add_strategy_handler("main", primary, timeout=0.1, retry_count=1)
        m.add_strategy_handler("backup", backup, timeout=0.1, retry_count=1)
        m.add_strategy_handler("cache", cache, timeout=0.1, retry_count=1)

        result = asyncio.run(m.execute(q="DPR"))
        assert result.ok
        assert result.strategy_name == "cache"
        assert result.result == "缓存结果: DPR"
        assert result.tried_strategies == ["main", "backup", "cache"]

    def test_args_kwargs_passed_to_all_handlers(self):
        m = FallbackManager()
        calls = []

        def p1(q, top_k=5):
            calls.append(("p1", q, top_k))
            raise RuntimeError()

        def p2(q, top_k=5):
            calls.append(("p2", q, top_k))
            return f"got {q} top_k={top_k}"

        m.add_strategy_handler("p1", p1)
        m.add_strategy_handler("p2", p2)
        result = asyncio.run(m.execute("DPR", top_k=3))
        assert result.result == "got DPR top_k=3"
        assert calls == [("p1", "DPR", 3), ("p2", "DPR", 3)]