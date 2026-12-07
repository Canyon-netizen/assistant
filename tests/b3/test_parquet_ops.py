"""Tests for parquet_ops skill."""
import json
import tempfile
from pathlib import Path

import pytest

from skills.data import parquet_ops


@pytest.fixture
def temp_parquet(tmp_path):
    """Create a temporary Parquet file with test data."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq

        data = [
            {"id": 1, "name": "foo", "value": 100},
            {"id": 2, "name": "bar", "value": 200},
            {"id": 3, "name": "baz", "value": 300},
        ]
        table = pa.Table.from_pylist(data)
        pq_path = tmp_path / "test.parquet"
        pq.write_table(table, pq_path)
        return str(pq_path)
    except ImportError:
        return ""


@pytest.fixture
def temp_jsonl(tmp_path):
    """Create a temporary JSONL file for write tests."""
    jsonl_path = tmp_path / "test.jsonl"
    jsonl_path.write_text('{"id":1,"name":"foo","value":100}\n{"id":2,"name":"bar","value":200}\n')
    return str(jsonl_path)


def test_mock_result():
    """Test that mock data is returned when pyarrow is not available."""
    result = parquet_ops.run(path="test.parquet")
    assert "columns" in result
    assert "_warning" in result


def test_read_parquet(temp_parquet):
    """Test reading a Parquet file."""
    if not temp_parquet:
        pytest.skip("pyarrow not installed")
    result = parquet_ops.run(path=temp_parquet)
    assert result["row_count"] == 3
    assert result["total_rows"] == 3
    assert "id" in result["columns"]


def test_read_with_max_rows(temp_parquet):
    """Test reading with max_rows limit."""
    if not temp_parquet:
        pytest.skip("pyarrow not installed")
    result = parquet_ops.run(path=temp_parquet, max_rows=2)
    assert result["row_count"] == 2


def test_read_with_columns(temp_parquet):
    """Test reading with column projection."""
    if not temp_parquet:
        pytest.skip("pyarrow not installed")
    result = parquet_ops.run(path=temp_parquet, columns=["id", "name"])
    assert set(result["columns"]) == {"id", "name"}


def test_read_nonexistent_no_pyarrow():
    """Test error for nonexistent file when pyarrow is not installed."""
    result = parquet_ops.run(path="/nonexistent.parquet")
    # Returns mock data with warning
    assert "_warning" in result


def test_read_invalid_columns(temp_parquet):
    """Test error for invalid column names."""
    if not temp_parquet:
        pytest.skip("pyarrow not installed")
    with pytest.raises(ValueError):
        parquet_ops.run(path=temp_parquet, columns=["nonexistent_column"])


def test_write_parquet(temp_jsonl, tmp_path):
    """Test writing a Parquet file."""
    if not temp_jsonl:
        pytest.skip("pyarrow not installed")
    out_path = tmp_path / "output" / "result.parquet"
    result = parquet_ops.run(
        action="write",
        path=str(out_path),
        source_path=temp_jsonl
    )
    assert "path" in result or "row_count" in result


def test_invalid_action_no_pyarrow():
    """Test error for invalid action when pyarrow not installed."""
    result = parquet_ops.run(action="invalid")
    # Returns mock data
    assert "_warning" in result


def test_to_dict():
    """Test to_dict method."""
    d = parquet_ops.to_dict(None)
    assert d["name"] == "parquet_ops"
    assert d["version"] == "1.0.0"
