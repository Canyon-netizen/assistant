"""Tests for mysql_schema skill."""
import pytest

from skills.data import mysql_schema


def test_mock_result():
    """Test that mock data is returned when PyMySQL is not available."""
    result = mysql_schema.run()
    assert "tables" in result
    assert "table_count" in result
    assert "_warning" in result
    assert result["table_count"] == 2


def test_mock_columns():
    """Test that mock columns have correct structure."""
    result = mysql_schema.run()
    users_table = next(t for t in result["tables"] if t["name"] == "users")
    assert "columns" in users_table
    col = users_table["columns"][0]
    assert "name" in col
    assert "type" in col
    assert "nullable" in col
    assert "key" in col


def test_to_dict():
    """Test to_dict method."""
    d = mysql_schema.to_dict(None)
    assert d["name"] == "mysql_schema"
    assert d["version"] == "1.0.0"
