"""Tests for workflows.retry — Retry policy (C-063-1)."""
from __future__ import annotations

import pytest

from workflows.retry import RetryPolicy, RetryRunner


class TestRetryPolicy:
    def test_defaults(self):
        p = RetryPolicy()
        assert p.max_attempts == 3
        assert p.backoff == "exponential"

    def test_calculate_delay_none(self):
        p = RetryPolicy(backoff="none", base_delay=0.5)
        assert p.calculate_delay(1) == 0
        assert p.calculate_delay(3) == 0

    def test_calculate_delay_linear(self):
        p = RetryPolicy(backoff="linear", base_delay=0.1)
        assert p.calculate_delay(1) == pytest.approx(0.1)
        assert p.calculate_delay(3) == pytest.approx(0.3)

    def test_calculate_delay_exponential(self):
        p = RetryPolicy(backoff="exponential", base_delay=0.1)
        assert p.calculate_delay(1) == pytest.approx(0.1)
        assert p.calculate_delay(3) == pytest.approx(0.4)

    def test_max_delay_cap(self):
        p = RetryPolicy(backoff="exponential", base_delay=1.0, max_delay=2.0)
        assert p.calculate_delay(10) == 2.0


class TestRetryRunner:
    def test_success_first_try(self):
        runner = RetryRunner(RetryPolicy(max_attempts=3, base_delay=0.001))
        result = runner.execute("s1", lambda: "ok")
        assert result == "ok"
        assert len(runner.get_log()) == 1

    def test_success_after_retries(self):
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] < 2:
                raise RuntimeError("transient")
            return "ok"

        runner = RetryRunner(RetryPolicy(max_attempts=3, base_delay=0.001))
        result = runner.execute("s1", flaky)
        assert result == "ok"
        assert calls["n"] == 2

    def test_all_attempts_fail(self):
        runner = RetryRunner(RetryPolicy(max_attempts=2, base_delay=0.001))
        with pytest.raises(ZeroDivisionError):
            runner.execute("s1", lambda: 1 / 0)
        log = runner.get_log()
        assert len(log) == 2
        assert all(e["status"] == "failed" for e in log)

    def test_reset(self):
        runner = RetryRunner(RetryPolicy(max_attempts=1))
        runner.execute("s1", lambda: "ok")
        runner.reset()
        assert runner.get_log() == []


class TestIntegrationSmoke:
    def test_realistic_workflow_step_retry(self):
        """步骤调用 API 偶尔失败,重试后成功。"""
        calls = {"n": 0}

        def api_call(endpoint):
            calls["n"] += 1
            if calls["n"] < 3:
                raise ConnectionError("timeout")
            return {"status": 200, "endpoint": endpoint}

        runner = RetryRunner(RetryPolicy(max_attempts=5, base_delay=0.001))
        result = runner.execute("fetch", api_call, "/api/data")
        assert result["status"] == 200
        assert calls["n"] == 3