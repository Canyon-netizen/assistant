"""Tests for json_format skill."""
import pytest
import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from skills.data import json_format


class TestJsonFormat:
    def test_format_valid_json(self):
        """Test formatting valid JSON."""
        result = json_format.run(data='{"a":1,"b":2}', action="format")
        assert result["success"] is True
        assert "formatted" in result
        assert '"a": 1' in result["formatted"]

    def test_format_with_indent(self):
        """Test formatting with custom indent."""
        result = json_format.run(data='{"a":1}', action="format", indent=4)
        assert result["success"] is True

    def test_minify(self):
        """Test minifying JSON."""
        result = json_format.run(data='{\n  "a": 1\n}', action="minify")
        assert result["success"] is True
        assert "minified" in result
        assert result["minified"] == '{"a":1}'

    def test_validate(self):
        """Test JSON validation."""
        result = json_format.run(data='{"valid":true}', action="validate")
        assert result["success"] is True
        assert result.get("valid") is True

    def test_validate_invalid(self):
        """Test validation of invalid JSON."""
        result = json_format.run(data='{invalid}', action="validate")
        assert result["success"] is False
        assert "error" in result

    def test_query(self):
        """Test JSON path query."""
        result = json_format.run(
            data='{"a":{"b":1}}',
            action="query",
            path="/a/b"
        )
        assert result["success"] is True
        assert result["query_result"] == 1

    def test_query_array(self):
        """Test JSON path query for array."""
        result = json_format.run(
            data='{"items":[0,1,2]}',
            action="query",
            path="/items/1"
        )
        assert result["query_result"] == 1

    def test_convert_to_dict(self):
        """Test conversion to dict."""
        result = json_format.run(data='{"a":1}', action="convert", convert_to="dict")
        assert result["success"] is True

    def test_stats(self):
        """Test stats calculation."""
        result = json_format.run(data='{"a":1,"b":2}', action="validate")
        assert "stats" in result
        assert result["stats"]["type"] == "object"
        assert result["stats"]["keys"] == 2

    def test_array_stats(self):
        """Test stats for array."""
        result = json_format.run(data='[1,2,3]', action="validate")
        assert result["stats"]["type"] == "array"
        assert result["stats"]["length"] == 3

    def test_empty_data(self):
        """Test with empty data."""
        result = json_format.run(data="", action="format")
        assert result["success"] is False

    def test_validate_function(self):
        """Test validate function directly."""
        assert json_format.validate('{"a":1}')["valid"] is True
        assert json_format.validate("invalid")["valid"] is False

    def test_format_function(self):
        """Test format function directly."""
        formatted = json_format.format_json({"a": 1})
        assert '"a": 1' in formatted

    def test_minify_function(self):
        """Test minify function directly."""
        minified = json_format.minify_json({"a": 1})
        assert minified == '{"a":1}'

    def test_register(self):
        """Test register function."""
        registration = json_format.register()
        assert registration["name"] == "json_format"
        assert registration["version"] == "1.0.0"
