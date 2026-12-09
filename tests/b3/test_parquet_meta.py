"""Tests for parquet_meta skill."""
import tempfile
from pathlib import Path

import pytest

from skills.data import parquet_meta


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


def test_mock_result():
    """Test that mock data is returned when pyarrow is not available."""
    result = parquet_meta.run(path="test.parquet")
    assert "columns" in result
    assert "file_count" in result
    assert "_warning" in result


def test_read_metadata(temp_parquet):
    """Test reading Parquet metadata."""
    if not temp_parquet:
        pytest.skip("pyarrow not installed")
    result = parquet_meta.run(path=temp_parquet)
    assert result["file_count"] == 1
    assert result["total_rows"] == 3
    assert "columns" in result
    assert "row_groups" in result


def test_read_without_stats(temp_parquet):
    """Test reading metadata without statistics."""
    if not temp_parquet:
        pytest.skip("pyarrow not installed")
    result = parquet_meta.run(path=temp_parquet, include_stats=False)
    # Stats should be None when disabled
    col = result["columns"][0]
    assert col.get("null_count") is None


def test_nonexistent_path_no_pyarrow():
    """Test error for nonexistent path when pyarrow not installed."""
    result = parquet_meta.run(path="/nonexistent/path")
    # Returns mock data
    assert "_warning" in result


def test_invalid_file_no_pyarrow():
    """Test error for non-Parquet file when pyarrow not installed."""
    with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as f:
        f.write(b"not a parquet file")
        f.flush()
        result = parquet_meta.run(path=f.name)
        # Returns mock data
        assert "_warning" in result


def test_to_dict():
    """Test to_dict method."""
    d = parquet_meta.to_dict(None)
    assert d["name"] == "parquet_meta"
    assert d["version"] == "1.0.0"
