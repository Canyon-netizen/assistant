"""pytest tests for python_sandbox resource limits (B-006-1).

Platform notes (verified empirically on Darwin 25 / macOS 26):
- RLIMIT_CPU works everywhere.
- On macOS the kernel rejects RLIMIT_AS/RLIMIT_DATA/RLIMIT_RSS with EINVAL
  (setrlimit itself fails), so a polling watchdog is the memory fallback.
- Memory overrun shows as exit 137 (watchdog) or SIGKILL (-9).
- CPU overrun shows as SIGXCPU (returncode -24).
"""
from __future__ import annotations

import sys
import pytest
from skills._sandbox_runtime import limits_from_env, _apply_rlimits


class TestLimitsFromEnv:
    def test_missing_env_returns_empty(self, monkeypatch):
        monkeypatch.delenv("SANDBOX_LIMITS", raising=False)
        assert limits_from_env() == {}

    def test_valid_json(self, monkeypatch):
        monkeypatch.setenv("SANDBOX_LIMITS", '{"memory_mb": 256, "cpu_seconds": 5}')
        assert limits_from_env() == {"memory_mb": 256, "cpu_seconds": 5}

    def test_broken_json_returns_empty(self, monkeypatch):
        monkeypatch.setenv("SANDBOX_LIMITS", "{not json")
        assert limits_from_env() == {}

    def test_non_dict_json_returns_empty(self, monkeypatch):
        monkeypatch.setenv("SANDBOX_LIMITS", "[1, 2, 3]")
        assert limits_from_env() == {}


class TestApplyRlimits:
    """_apply_rlimits mutates the CURRENT process — run it in a child interpreter."""

    def _run_in_child(self, snippet: str) -> str:
        import subprocess
        code = (
            "import json, sys; sys.path.insert(0, 'skills');"
            "import _sandbox_runtime as rt;" + snippet
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, cwd=".",
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stdout.strip()

    def test_cpu_limit_always_applies(self):
        import json
        applied = json.loads(self._run_in_child(
            "print(json.dumps(rt._apply_rlimits(None, 7)))"
        ))
        assert applied["cpu_seconds"] == 7

    def test_memory_limit_platform_behavior(self):
        """Whatever the platform does, _apply_rlimits must report it honestly."""
        import json
        applied = json.loads(self._run_in_child(
            "print(json.dumps(rt._apply_rlimits(128, None)))"
        ))
        assert applied["memory_mb"] == 128
        if sys.platform == "darwin":
            # Darwin kernel (25.x) rejects memory rlimits: must be recorded as errors,
            # and the watchdog fallback covers the gap.
            assert applied.get("memory_rlimits") == []
            assert applied.get("memory_errors")
        else:
            assert "RLIMIT_AS" in applied.get("memory_rlimits", [])


class TestRlimitIntegration:
    """End-to-end via run() — quotas flow through env and get reported back."""

    def test_applied_limits_reported(self):
        from skills.code.python_sandbox import run
        result = run(code="print('ok')", max_memory_mb=256, cpu_seconds=10)
        assert result["success"] is True
        applied = result.get("applied_limits") or {}
        assert applied.get("memory_mb") == 256
        assert applied.get("cpu_seconds") == 10

    def test_sandbox_type_includes_rlimit(self):
        from skills.code.python_sandbox import run
        result = run(code="print(1)")
        assert result["sandbox"] == "ast-import-guard+runtime-guard+rlimit+output-limit"

    def test_memory_watchdog_active_on_macos(self):
        """macOS has no kernel memory cap, so the watchdog must be reported."""
        from skills.code.python_sandbox import run
        result = run(code="print('ok')", max_memory_mb=256)
        applied = result.get("applied_limits") or {}
        if sys.platform == "darwin":
            assert applied.get("memory_watchdog") is True
        else:
            assert "RLIMIT_AS" in applied.get("memory_rlimits", [])

    def test_memory_blowup_killed(self):
        """Chunked allocation loop must be stopped by watchdog or kernel limit.

        Chunked (not one giant allocation) so a polling watchdog gets a chance
        to run between allocations — that is the accident shape it defends.
        """
        from skills.code.python_sandbox import run
        result = run(
            code=(
                "chunks = []\n"
                "for _ in range(1000):\n"
                "    chunks.append('a' * (8 * 1024 * 1024))\n"
                "print(sum(len(c) for c in chunks))\n"
            ),
            max_memory_mb=64,
            timeout=20,
        )
        assert result["success"] is False
        assert result.get("memory_exceeded") or result["returncode"] in (-9, 137)

    def test_single_big_allocation_caught_at_exit(self):
        """Single huge allocation finishing before a poll tick is caught by
        the exit-time peak check (macOS has no kernel memory cap)."""
        from skills.code.python_sandbox import run
        result = run(
            code="x = 'a' * (200 * 1024 * 1024)\nprint('done', len(x))\n",
            max_memory_mb=64,
            timeout=20,
        )
        assert result["success"] is False
        assert result["returncode"] == 137
        assert result.get("memory_exceeded") is True

    def test_small_script_survives_limit(self):
        """A normal small script must NOT be killed by the watchdog."""
        from skills.code.python_sandbox import run
        result = run(code="print(sum(range(1000)))", max_memory_mb=64)
        assert result["success"] is True
        assert "499500" in result["stdout"]

    def test_cpu_limit_kills_infinite_loop(self):
        from skills.code.python_sandbox import run
        result = run(
            code="while True:\n    pass",
            cpu_seconds=3,
            timeout=30,
        )
        assert result["success"] is False
        # SIGXCPU = -24 (kernel) or -1 if wall timeout hit first
        assert result["returncode"] in (-24, -1)

    def test_memory_limit_clamped(self):
        from skills.code.python_sandbox import run
        result = run(code="print('ok')", max_memory_mb=8)
        applied = result.get("applied_limits") or {}
        assert applied.get("memory_mb") == 32

    def test_cpu_seconds_defaults_to_timeout(self):
        from skills.code.python_sandbox import run
        result = run(code="print('ok')", timeout=15)
        applied = result.get("applied_limits") or {}
        assert applied.get("cpu_seconds") == 15
