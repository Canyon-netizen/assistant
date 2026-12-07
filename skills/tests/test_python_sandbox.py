r"""Tests for python_sandbox skill — AST import scanning and graceful degradation."""
from __future__ import annotations

import pytest

from skills.code.python_sandbox import (
    scan_imports,
    run,
    SAFE_IMPORTS,
    DENIED_IMPORTS,
)


# ─── scan_imports ──────────────────────────────────────────────────────────


class TestScanImports:
    def test_safe_imports(self):
        code = "import math\nimport statistics\nx = math.sqrt(4)"
        result = scan_imports(code)
        assert result == []

    def test_denied_import_os(self):
        code = "import os\nprint(os.getcwd())"
        result = scan_imports(code)
        assert len(result) == 1
        assert result[0]["module"] == "os"

    def test_denied_import_subprocess(self):
        code = "import subprocess\nsubprocess.run(['ls'])"
        result = scan_imports(code)
        assert len(result) == 1
        assert result[0]["module"] == "subprocess"

    def test_denied_import_sys(self):
        code = "import sys\nprint(sys.version)"
        result = scan_imports(code)
        assert len(result) == 1
        assert result[0]["module"] == "sys"

    def test_denied_import_socket(self):
        code = "import socket\ns = socket.socket()"
        result = scan_imports(code)
        assert len(result) == 1
        assert result[0]["module"] == "socket"

    def test_denied_import_pickle(self):
        code = "import pickle"
        result = scan_imports(code)
        assert len(result) == 1
        assert result[0]["module"] == "pickle"

    def test_multiple_violations(self):
        code = "import os\nimport sys\nimport socket"
        result = scan_imports(code)
        assert len(result) == 3

    def test_syntax_error(self):
        code = "import = bad syntax"
        result = scan_imports(code)
        assert len(result) == 1
        assert "SyntaxError" in result[0]["reason"]

    def test_from_import(self):
        code = "from os import getcwd"
        result = scan_imports(code)
        assert len(result) == 1
        assert result[0]["module"] == "os"

    def test_nested_package(self):
        code = "import os.path"
        result = scan_imports(code)
        # 嵌套包会被报告为完整路径 os.path
        assert len(result) == 1
        assert "os" in result[0]["module"]

    def test_allowed_with_explicit_allow(self):
        code = "import math"
        result = scan_imports(code, allow=["math"])
        assert result == []

    def test_relative_import(self):
        code = "from . import sibling"
        result = scan_imports(code)
        # 相对导入会被检测为不安全
        assert len(result) == 1
        assert "relative" in result[0]["reason"].lower()


# ─── DENIED_IMPORTS coverage ────────────────────────────────────────────────


class TestDeniedImportsCoverage:
    def test_critical_modules_are_denied(self):
        critical = ["os", "sys", "subprocess", "socket", "ctypes",
                    "shutil", "importlib", "pickle", "builtins"]
        for mod in critical:
            assert mod in DENIED_IMPORTS, f"{mod} should be in DENIED_IMPORTS"


class TestSafeImportsCoverage:
    def test_scientific_modules_are_safe(self):
        scientific = ["math", "statistics", "numpy", "pandas", "random"]
        for mod in scientific:
            assert mod in SAFE_IMPORTS, f"{mod} should be in SAFE_IMPORTS"


# ─── run() ───────────────────────────────────────────────────────────────


class TestRun:
    def test_safe_code(self):
        result = run(code="print('hello world')")
        assert isinstance(result, dict)
        assert "stdout" in result or "result" in result or "output" in result

    def test_denied_import_returns_error(self):
        result = run(code="import os\nprint(os.getcwd())")
        assert isinstance(result, dict)
        # Should either be rejected at AST level or at execution level
        assert "error" in result or "violations" in result or result.get("denied") is not None

    def test_syntax_error(self):
        result = run(code="import = bad")
        assert isinstance(result, dict)
        assert "error" in result or "violations" in result

    def test_graceful_degradation(self):
        # Even with edge cases, should return a dict, not crash
        try:
            result = run(code="import math\nimport numpy as np\nprint(np.pi)")
            assert isinstance(result, dict)
        except Exception:
            pytest.fail("run() should not raise, should return error dict")
