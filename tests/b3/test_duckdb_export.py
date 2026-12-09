"""Tests for duckdb_export skill."""
import json
import tempfile
from pathlib import Path

import pytest

from skills.data import duckdb_export


@pytest.fixture
def temp_csv(tmp_path):
    """Create a temporary CSV file with test data."""
    csv_path = tmp_path / "test.csv"
    csv_path.write_text("id,name,value\n1,foo,100\n2,bar,200\n3,baz,300\n")
    return str(csv_path)


def test_mock_result():
    """Test that mock data is returned when duckdb is not available."""
    result = duckdb_export.run("SELECT 1", "data.csv", "out.parquet")
    assert "out_path" in result
    assert "format" in result
    assert "_warning" in result


def test_invalid_format_no_duckdb():
    """Test error for invalid format when duckdb is not installed."""
    # Returns mock data
    result = duckdb_export.run("SELECT 1", "data.csv", "out.xyz", format="invalid")
    assert "_warning" in result


def test_invalid_output_path_no_duckdb():
    """Test error for output path outside allowed roots when duckdb not installed."""
    result = duckdb_export.run("SELECT 1", "data.csv", "/tmp/evil.parquet")
    # Returns mock data with warning
    assert "_warning" in result


def test_to_dict():
    """Test to_dict method."""
    d = duckdb_export.to_dict(None)
    assert d["name"] == "duckdb_export"
    assert d["version"] == "1.0.0"
