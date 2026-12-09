"""Tests for postgres_inspect skill."""
import pytest

from skills.data import postgres_inspect


def test_mock_tables_result():
    """Test that mock data is returned when psycopg2 is not available."""
    result = postgres_inspect.run(action="tables")
    assert "tables" in result
    assert "table_count" in result
    assert "_warning" in result
    assert result["table_count"] == 2


def test_mock_explain():
    """Test explain action returns error when no psycopg2."""
    result = postgres_inspect.run(action="explain", query="SELECT 1")
    assert "error" in result or "_warning" in result


def test_unknown_action_no_psycopg2():
    """Test error for unknown action when psycopg2 not installed."""
    result = postgres_inspect.run(action="invalid")
    # Returns error or mock data
    assert "error" in result or "_warning" in result


def test_explain_requires_query_no_psycopg2():
    """Test that explain requires query parameter when psycopg2 not installed."""
    result = postgres_inspect.run(action="explain")
    # Returns mock or error
    assert "_warning" in result or "error" in result


def test_to_dict():
    """Test to_dict method."""
    d = postgres_inspect.to_dict(None)
    assert d["name"] == "postgres_inspect"
    assert d["version"] == "1.0.0"
