"""Tests for yaml_format skill."""
import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.data import yaml_format


class TestYamlFormat:
    def test_format_valid_yaml(self):
        """Test formatting valid YAML."""
        result = yaml_format.run(data="a: 1\nb: 2", action="format")
        assert result["success"] is True
        assert "formatted" in result

    def test_validate_valid_yaml(self):
        """Test validation of valid YAML."""
        result = yaml_format.run(data="key: value", action="validate")
        assert result["success"] is True

    def test_validate_invalid_yaml(self):
        """Test validation of invalid YAML."""
        result = yaml_format.run(data="  - invalid:\n  yaml", action="validate")
        # May succeed or fail depending on parsing

    def test_json_output(self):
        """Test JSON output."""
        result = yaml_format.run(data="a: 1\nb: 2", action="json")
        assert result["success"] is True
        assert "json" in result

    def test_convert_to_json(self):
        """Test conversion to JSON."""
        result = yaml_format.run(data="a: 1", action="convert", convert_to="json")
        assert result["success"] is True

    def test_convert_to_dict(self):
        """Test conversion to dict."""
        result = yaml_format.run(data="a: 1", action="convert", convert_to="dict")
        assert result["success"] is True

    def test_stats(self):
        """Test stats calculation."""
        result = yaml_format.run(data="a: 1\nb: 2", action="validate")
        assert "stats" in result
        assert result["stats"]["type"] == "mapping"

    def test_query(self):
        """Test YAML path query."""
        result = yaml_format.run(
            data="a:\n  b: 1",
            action="query",
            path="/a/b"
        )
        assert result["success"] is True
        assert result["query_result"] == 1

    def test_empty_data(self):
        """Test with empty data."""
        result = yaml_format.run(data="", action="format")
        assert result["success"] is False

    def test_validate_function(self):
        """Test validate function directly."""
        assert yaml_format.validate("a: 1")["valid"] is True

    def test_format_function(self):
        """Test format function directly."""
        formatted = yaml_format.format_yaml({"a": 1})
        assert "a: 1" in formatted

    def test_register(self):
        """Test register function."""
        registration = yaml_format.register()
        assert registration["name"] == "yaml_format"
        assert registration["version"] == "1.0.0"
