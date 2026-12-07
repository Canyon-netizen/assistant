"""pytest tests for python_sandbox output truncation and process-group kill (B-006-2)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from skills.code.python_sandbox import _truncate, _run_limited, run


class TestTruncate:
    def test_under_limit_unchanged(self):
        text = "a" * 100
        out, cut = _truncate(text, 200, "stdout")
        assert out == text
        assert cut is False

    def test_exactly_at_limit_unchanged(self):
        text = "a" * 200
        out, cut = _truncate(text, 200, "stdout")
        assert out == text
        assert cut is False

    def test_over_limit_folds_middle(self):
        text = "H" * 100 + "M" * 800 + "T" * 100
        out, cut = _truncate(text, 200, "stdout")
        assert cut is True
        assert out.startswith("H" * 60)          # head 60% of 200 = 120... check prefix kept
        assert out.endswith("T" * 80)            # tail 40% of 200 = 80
        assert "truncated" in out
        assert "stdout" in out
        assert len(out) < len(text)

    def test_marker_reports_omitted_count(self):
        text = "x" * 1000
        out, cut = _truncate(text, 100, "stderr")
        # omitted = 1000 - 60 - 40 = 900
        assert "900 of 1000 chars omitted" in out

    def test_zero_limit_disables_truncation(self):
        text = "x" * 5000
        out, cut = _truncate(text, 0, "stdout")
        assert out == text
        assert cut is False

    def test_tail_preserved_so_traceback_survives(self):
        """The tail is where tracebacks and final results live."""
        text = "noise\n" * 1000 + "ZeroDivisionError: division by zero"
        out, cut = _truncate(text, 300, "stderr")
        assert cut is True
        assert out.rstrip().endswith("ZeroDivisionError: division by zero")


class TestRunOutputLimit:
    def test_normal_output_not_truncated(self):
        result = run(code="print('hello')", max_output_bytes=10000)
        assert result["truncated"] == {"stdout": False, "stderr": False}
        assert result["timed_out"] is False
        assert result["success"] is True

    def test_long_output_truncated_but_tail_kept(self):
        result = run(
            code=(
                "for i in range(20000):\n"
                "    print('line', i)\n"
            ),
            max_output_bytes=4096,
        )
        assert result["truncated"]["stdout"] is True
        assert "truncated" in result["stdout"]
        # the LAST line printed must survive truncation
        assert "line 19999" in result["stdout"]
        assert result["success"] is True

    def test_truncated_flag_false_when_under_budget(self):
        result = run(code="print('x' * 100)", max_output_bytes=4096)
        assert result["truncated"]["stdout"] is False

    def test_max_output_bytes_reported(self):
        result = run(code="print(1)", max_output_bytes=2048)
        assert result["max_output_bytes"] == 2048

    def test_max_output_bytes_clamped(self):
        result = run(code="print(1)", max_output_bytes=10)
        assert result["max_output_bytes"] == 1024


class TestRunTimeoutKillsGroup:
    def test_timeout_sets_flags(self):
        result = run(code="import time\ntime.sleep(60)", timeout=2)
        assert result["timed_out"] is True
        assert result["killed_process_group"] is True
        assert result["success"] is False
        assert result["returncode"] == -1
        assert "timeout after 2s" in result["stderr"]

    def test_timeout_keeps_partial_output(self):
        result = run(
            code="print('before sleeping', flush=True)\nimport time\ntime.sleep(60)",
            timeout=2,
        )
        assert result["timed_out"] is True
        assert "before sleeping" in result["stdout"]


class TestProcessGroupKill:
    """_run_limited is exercised directly: the sandbox AST guard would block the
    very imports a grandchild-spawning script needs."""

    def test_grandchild_is_killed_with_group(self):
        """A grandchild must not survive the timeout — that orphan is the bug
        start_new_session + killpg exists to prevent."""
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "grandchild.pid"
            child_code = (
                "import subprocess, sys, time\n"
                "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
                f"open({str(pid_file)!r}, 'w').write(str(gc.pid))\n"
                "time.sleep(120)\n"
            )
            result = _run_limited(
                [sys.executable, "-c", child_code],
                timeout=3,
                env=None,
                max_output_bytes=10000,
            )
            assert result["timed_out"] is True
            assert result["killed_process_group"] is True

            # give the kernel a moment to reap
            deadline = time.time() + 5
            alive = True
            while time.time() < deadline:
                if pid_file.exists() and pid_file.read_text().strip():
                    pid = int(pid_file.read_text().strip())
                    try:
                        os.kill(pid, 0)
                        alive = True
                    except ProcessLookupError:
                        alive = False
                    if not alive:
                        break
                time.sleep(0.1)
            assert pid_file.exists(), "grandchild never recorded its pid"
            assert alive is False, "grandchild survived the process-group kill"

    def test_returns_negative_one_returncode_on_timeout(self):
        result = _run_limited(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            timeout=2,
            env=None,
            max_output_bytes=10000,
        )
        assert result["returncode"] == -1
        assert result["timed_out"] is True

    def test_normal_completion_reports_real_returncode(self):
        result = _run_limited(
            [sys.executable, "-c", "print('done')"],
            timeout=10,
            env=None,
            max_output_bytes=10000,
        )
        assert result["returncode"] == 0
        assert result["timed_out"] is False
        assert result["killed_process_group"] is False
        assert "done" in result["stdout"]
