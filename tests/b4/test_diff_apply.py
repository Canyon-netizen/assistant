"""Tests for diff_apply skill."""
import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.code import diff_apply


class TestDiffApply:
    def test_diff_apply_no_diff(self):
        """Test with no diff content."""
        result = diff_apply.run(diff="", file_path="/tmp/test.py")
        assert result["success"] is False

    def test_diff_apply_check_mode(self):
        """Test check mode."""
        diff_content = """--- a/test.py
+++ b/test.py
@@ -1 +1 @@
-hello
+world
"""
        result = diff_apply.run(diff=diff_content, mode="check")
        assert "success" in result

    def test_diff_apply_without_target(self):
        """Test without target file."""
        result = diff_apply.run(diff="some diff")
        assert result["success"] is False

    def test_parse_hunks(self):
        """Test hunk parsing."""
        diff_content = """--- a/test.py
+++ b/test.py
@@ -1,3 +1,3 @@
 line1
-hello
+world
 line3
"""
        hunks = diff_apply._parse_hunks(diff_content)
        assert len(hunks) > 0

    def test_check_apply(self):
        """Test check_apply function."""
        result = diff_apply.check_apply("diff content", "/tmp/test.py")
        assert "success" in result

    def test_register(self):
        """Test register function."""
        registration = diff_apply.register()
        assert registration["name"] == "diff_apply"
        assert registration["version"] == "1.0.0"
