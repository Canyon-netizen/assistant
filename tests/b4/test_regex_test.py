"""Tests for regex_test skill."""
import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.code import regex_test


class TestRegexTest:
    def test_basic_match(self):
        """Test basic regex matching."""
        result = regex_test.run(pattern=r"\d+", test_string="abc 123 def 456")
        assert result["valid"] is True
        assert result["match_count"] == 2
        assert len(result["matches"]) == 2

    def test_no_match(self):
        """Test when no match found."""
        result = regex_test.run(pattern=r"\d+", test_string="abc def")
        assert result["valid"] is True
        assert result["match_count"] == 0
        assert result["matches"] == []

    def test_invalid_regex(self):
        """Test with invalid regex pattern."""
        result = regex_test.run(pattern=r"[", test_string="test")
        assert result["valid"] is False
        assert "error" in result

    def test_capture_groups(self):
        """Test capture groups."""
        result = regex_test.run(pattern=r"(\w+)@(\w+)\.(\w+)", test_string="test@example.com")
        assert result["valid"] is True
        assert result["match_count"] == 1
        assert len(result["matches"][0]["groups"]) == 3

    def test_replace(self):
        """Test replace functionality."""
        result = regex_test.run(
            pattern=r"(\w+)@(\w+)\.(\w+)",
            test_string="test@example.com",
            replace="[REDACTED]"
        )
        assert result["valid"] is True
        assert result["replaced"] == "[REDACTED]"

    def test_split(self):
        """Test split functionality."""
        result = regex_test.run(
            pattern=r",\s*",
            test_string="a, b, c, d",
            split=True
        )
        assert result["valid"] is True
        assert "splitted" in result

    def test_flags_ignorecase(self):
        """Test ignorecase flag."""
        result = regex_test.run(pattern=r"hello", test_string="Hello HELLO", flags="ignorecase")
        assert result["valid"] is True
        assert result["match_count"] == 2

    def test_flags_multiline(self):
        """Test multiline flag."""
        result = regex_test.run(pattern=r"^line", test_string="line1\nline2", flags="multiline")
        assert result["valid"] is True
        assert result["match_count"] == 2

    def test_empty_pattern(self):
        """Test with empty pattern."""
        result = regex_test.run(pattern="", test_string="test")
        assert "error" in result

    def test_validate(self):
        """Test validate function."""
        assert regex_test.validate(r"\d+")["valid"] is True
        assert regex_test.validate(r"[")["valid"] is False

    def test_find_all(self):
        """Test find_all function."""
        matches = regex_test.find_all(r"\d+", "a1b2c3")
        assert matches == ["1", "2", "3"]

    def test_register(self):
        """Test register function."""
        registration = regex_test.register()
        assert registration["name"] == "regex_test"
        assert registration["version"] == "1.0.0"
