"""pytest tests for python_sandbox runtime audit hook (B-005-2).

IMPORTANT: never call install_audit_hook()/sanitize_builtins() inside the
pytest process — sys.addaudithook cannot be removed and patched builtins
would break the entire test session. All verification happens in subprocesses
via run().
"""
from __future__ import annotations

import pytest


class TestRuntimeGuardConstants:
    """Test runtime guard constants (no hook installation)."""

    def test_blocked_events_defined(self):
        import skills._sandbox_runtime as rt
        assert isinstance(rt.BLOCKED_EVENTS, frozenset)
        assert "subprocess.Popen" in rt.BLOCKED_EVENTS
        assert "os.system" in rt.BLOCKED_EVENTS
        assert "socket.connect" in rt.BLOCKED_EVENTS

    def test_blocked_prefixes_defined(self):
        import skills._sandbox_runtime as rt
        assert isinstance(rt.BLOCKED_PREFIXES, tuple)
        assert "ctypes." in rt.BLOCKED_PREFIXES
        assert "socket." in rt.BLOCKED_PREFIXES

    def test_banned_builtins_defined(self):
        import skills._sandbox_runtime as rt
        for name in ("input", "breakpoint", "help", "exit", "quit"):
            assert name in rt.UNCONDITIONAL_BANNED_BUILTINS
        for name in ("open", "__import__"):
            assert name in rt.STRICT_BANNED_BUILTINS

    def test_real_builtins_preserved(self):
        """_REAL_* must be bound to the originals at import time."""
        import skills._sandbox_runtime as rt
        import builtins
        assert rt._REAL_EXEC is builtins.exec
        assert rt._REAL_EVAL is builtins.eval
        assert rt._REAL_COMPILE is builtins.compile


class TestRuntimeGuardIntegration:
    """Integration tests that run code in a subprocess (safe — hook dies with child)."""

    def test_eval_blocked_in_subprocess(self):
        from skills.code.python_sandbox import run
        result = run(code="print(eval('1+1'))", runtime_guard=True)
        assert result["success"] is False
        assert "blocked" in result["stderr"]

    def test_exec_blocked_in_subprocess(self):
        from skills.code.python_sandbox import run
        result = run(code="exec('x = 1')", runtime_guard=True)
        assert result["success"] is False
        assert "blocked" in result["stderr"]

    def test_compile_blocked_in_subprocess(self):
        from skills.code.python_sandbox import run
        result = run(code="compile('1+1', '<s>', 'eval')", runtime_guard=True)
        assert result["success"] is False
        assert "blocked" in result["stderr"]

    def test_safe_code_runs_with_guard(self):
        from skills.code.python_sandbox import run
        result = run(code="print('hello world')", runtime_guard=True)
        assert result["success"] is True
        assert "hello world" in result["stdout"]

    def test_math_still_works_under_guard(self):
        from skills.code.python_sandbox import run
        result = run(code="import math\nprint(math.factorial(5))", runtime_guard=True)
        assert result["success"] is True
        assert "120" in result["stdout"]

    def test_pure_python_imports_work_under_guard(self):
        """REGRESSION: importlib uses exec internally — pure-Python module
        imports (json/collections/re) must keep working."""
        from skills.code.python_sandbox import run
        result = run(
            code=(
                "import json, collections, re\n"
                "print(json.dumps({'a': 1}))\n"
                "print(collections.Counter('aab').most_common(1))\n"
                "print(re.findall(r'\\d+', 'ab12'))\n"
            ),
            runtime_guard=True,
        )
        assert result["success"] is True, result["stderr"]
        assert '{"a": 1}' in result["stdout"]

    def test_dataclass_works_under_guard(self):
        """dataclasses uses eval internally — must not be blocked."""
        from skills.code.python_sandbox import run
        result = run(
            code=(
                "from dataclasses import dataclass\n"
                "@dataclass\n"
                "class P:\n"
                "    x: int\n"
                "print(P(42).x)\n"
            ),
            runtime_guard=True,
        )
        assert result["success"] is True, result["stderr"]
        assert "42" in result["stdout"]

    def test_runtime_guard_false_allows_eval(self):
        from skills.code.python_sandbox import run
        result = run(code="print(eval('1+1'))", runtime_guard=False)
        assert result["success"] is True
        assert "2" in result["stdout"]

    def test_sandbox_type_reported(self):
        from skills.code.python_sandbox import run
        result = run(code="print(1)", runtime_guard=True)
        assert result["sandbox"] == "ast-import-guard+runtime-guard+rlimit+output-limit"

    def test_runtime_guard_false_reports_plain_type(self):
        from skills.code.python_sandbox import run
        result = run(code="print('hello')", runtime_guard=False)
        # output-limit applies regardless of the runtime guard
        assert result["sandbox"] == "ast-import-guard+output-limit"
        assert result["success"] is True

    def test_subprocess_blocked_at_runtime(self):
        """Dynamic use of a denied operation is caught by the audit hook."""
        from skills.code.python_sandbox import run
        result = run(
            code="import shutil\nshutil.rmtree('/tmp/definitely-not-exist-xyz')",
            allow_imports=["shutil"],
            runtime_guard=True,
        )
        assert result["success"] is False

    def test_strict_builtins_blocks_open(self):
        from skills.code.python_sandbox import run
        result = run(code="open('/etc/hosts')", runtime_guard=True, strict_builtins=True)
        assert result["success"] is False
        assert "blocked" in result["stderr"]
