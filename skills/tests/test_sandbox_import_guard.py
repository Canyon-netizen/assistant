"""pytest tests for python_sandbox AST import guard (B-005-1)."""
from __future__ import annotations

import pytest
from skills.code.python_sandbox import scan_imports


class TestScanImportsSafe:
    def test_empty_code(self):
        assert scan_imports("") == []

    def test_no_imports(self):
        assert scan_imports("print('hello')\nx = 1+2") == []

    def test_safe_import(self):
        assert scan_imports("import math\nimport numpy as np") == []

    def test_safe_from_import(self):
        assert scan_imports("from collections import Counter") == []

    def test_safe_nested_module(self):
        # numpy.linalg — "numpy" is in SAFE_IMPORTS
        assert scan_imports("import numpy.linalg") == []


class TestScanImportsDenied:
    def test_denied_os(self):
        result = scan_imports("import os")
        assert len(result) == 1
        assert result[0]["module"] == "os"
        assert "hard deny" in result[0]["reason"]

    def test_denied_subprocess(self):
        result = scan_imports("import subprocess")
        assert len(result) == 1
        assert result[0]["module"] == "subprocess"

    def test_denied_socket(self):
        result = scan_imports("import socket")
        assert len(result) == 1

    def test_denied_ctypes(self):
        result = scan_imports("import ctypes")
        assert len(result) == 1

    def test_denied_from_os(self):
        result = scan_imports("from os import getcwd")
        assert len(result) == 1
        assert result[0]["module"] == "os"

    def test_denied_nested_module(self):
        # "os.path" → top-level is "os" which is denied (full path recorded)
        result = scan_imports("import os.path")
        assert len(result) == 1
        assert "os" in result[0]["module"]

    def test_multiple_denied(self):
        result = scan_imports("import os\nimport subprocess\nimport socket")
        assert len(result) == 3

    def test_denied_after_safe(self):
        result = scan_imports("import numpy as np\nimport os")
        assert len(result) == 1
        assert result[0]["module"] == "os"


class TestScanImportsAllow:
    def test_custom_allow(self):
        assert scan_imports("import networkx", allow=["networkx"]) == []
        assert scan_imports("import requests", allow=["requests"]) == []

    def test_submodule_allowed(self):
        assert scan_imports("import mypackage.utils", allow=["mypackage"]) == []

    def test_custom_allow_does_not_override_deny(self):
        result = scan_imports("import os", allow=["os"])
        assert len(result) == 1
        assert "hard deny" in result[0]["reason"]

    def test_multiple_custom_allows(self):
        assert scan_imports("import networkx\nimport graphviz",
                           allow=["networkx", "graphviz"]) == []


class TestScanImportsRelative:
    def test_relative_import_blocked(self):
        result = scan_imports("from . import utils")
        assert len(result) == 1
        assert "relative" in result[0]["reason"].lower()


class TestScanImportsSyntaxError:
    def test_syntax_error_returns_violation(self):
        result = scan_imports("import (")
        assert len(result) == 1
        assert result[0]["module"] is None
        assert "SyntaxError" in result[0]["reason"]


class TestRunImportGuard:
    def test_dangerous_code_blocked(self):
        from skills.code.python_sandbox import run
        result = run(code="import os; print(os.getcwd())", block_unsafe=True)
        assert result["success"] is False
        assert result["returncode"] == -2
        assert result["sandbox"] == "ast-import-guard"
        assert "violations" in result
        assert len(result["violations"]) > 0

    def test_safe_code_runs(self):
        from skills.code.python_sandbox import run
        result = run(code="print('hello world')", block_unsafe=True)
        assert result["success"] is True
        assert result["stdout"] == "hello world\n"

    def test_block_unsafe_false_skips_check(self):
        from skills.code.python_sandbox import run
        result = run(code="import os; print(os.getcwd())", block_unsafe=False)
        # With block_unsafe=False, the AST check is skipped (no violations key, no -2)
        assert result.get("returncode", 0) != -2
        assert "violations" not in result
