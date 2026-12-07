"""Tests for toml_format skill."""
import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.data import toml_format


class TestTomlFormat:
    def test_toml_not_installed(self):
        """Test that toml module is required."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")

    def test_format_valid_toml(self):
        """Test formatting valid TOML."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        result = toml_format.run(data="a = 1\nb = 2", action="format")
        assert result["success"] is True
        assert "formatted" in result

    def test_validate_valid_toml(self):
        """Test validation of valid TOML."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        result = toml_format.run(data="key = 'value'", action="validate")
        assert result["success"] is True

    def test_validate_invalid_toml(self):
        """Test validation of invalid TOML."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        result = toml_format.run(data="[invalid", action="validate")
        assert result["success"] is False

    def test_json_output(self):
        """Test JSON output."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        result = toml_format.run(data="a = 1\nb = 2", action="json")
        assert result["success"] is True
        assert "json" in result

    def test_convert_to_json(self):
        """Test conversion to JSON."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        result = toml_format.run(data="a = 1", action="convert", convert_to="json")
        assert result["success"] is True

    def test_convert_to_dict(self):
        """Test conversion to dict."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        result = toml_format.run(data="a = 1", action="convert", convert_to="dict")
        assert result["success"] is True

    def test_stats(self):
        """Test stats calculation."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        result = toml_format.run(data="a = 1\nb = 2", action="validate")
        assert "stats" in result
        assert result["stats"]["type"] == "table"

    def test_empty_data(self):
        """Test with empty data."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        result = toml_format.run(data="", action="format")
        # TOML requires at least a key
        assert "success" in result

    def test_validate_function(self):
        """Test validate function directly."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        assert toml_format.validate("a = 1")["valid"] is True

    def test_format_function(self):
        """Test format function directly."""
        try:
            import toml
        except ImportError:
            pytest.skip("toml module not installed")
        formatted = toml_format.format_toml({"a": 1})
        assert "a" in formatted

    def test_register(self):
        """Test register function."""
        registration = toml_format.register()
        assert registration["name"] == "toml_format"
        assert registration["version"] == "1.0.0"
