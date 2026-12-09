"""Tests for lint_runner skill."""
import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.research import lint_runner


class TestLintRunner:
    def test_lint_nonexistent_target(self):
        """Test with non-existent target."""
        result = lint_runner.run(target="/tmp/does_not_exist_12345.py")
        assert "success" in result

    def test_lint_with_pylint(self):
        """Test with pylint tool."""
        result = lint_runner.run(target="/tmp/test.py", tool="pylint")
        assert "success" in result

    def test_lint_with_flake8(self):
        """Test with flake8 tool."""
        result = lint_runner.run(target="/tmp/test.py", tool="flake8")
        assert "success" in result

    def test_lint_with_ruff(self):
        """Test with ruff tool."""
        result = lint_runner.run(target="/tmp/test.py", tool="ruff")
        assert "success" in result

    def test_lint_with_eslint(self):
        """Test with eslint tool."""
        result = lint_runner.run(target="/tmp/test.js", tool="eslint")
        assert "success" in result

    def test_lint_auto_detect(self):
        """Test auto detection."""
        result = lint_runner.run(target="/tmp/test.py", auto_detect=True)
        assert "success" in result

    def test_detect_linter(self):
        """Test linter detection."""
        # Python file should detect as ruff
        tool = lint_runner._detect_linter("/tmp/test.py")
        assert tool == "ruff"

    def test_invalid_tool(self):
        """Test with invalid tool."""
        result = lint_runner.run(target="/tmp/test.py", tool="nonexistent")
        assert result["success"] is False

    def test_register(self):
        """Test register function."""
        registration = lint_runner.register()
        assert registration["name"] == "lint_runner"
        assert registration["version"] == "1.0.0"
