"""Tests for parquet_ops skill."""
import pytest

from skills.data import parquet_ops


@pytest.fixture
def arrow():
    return pytest.importorskip("pyarrow"), pytest.importorskip("pyarrow.parquet")


@pytest.fixture
def temp_parquet(tmp_path, arrow):
    pa, pq = arrow
    table = pa.Table.from_pylist([
        {"id": 1, "name": "foo", "value": 100},
        {"id": 2, "name": "bar", "value": 200},
        {"id": 3, "name": "baz", "value": 300},
    ])
    path = tmp_path / "test.parquet"
    pq.write_table(table, path)
    return str(path)


@pytest.fixture
def temp_jsonl(tmp_path):
    """Create a temporary JSONL file for write tests."""
    jsonl_path = tmp_path / "test.jsonl"
    jsonl_path.write_text('{"id":1,"name":"foo","value":100}\n{"id":2,"name":"bar","value":200}\n')
    return str(jsonl_path)


@pytest.mark.parametrize("action", ["read", "write"])
def test_missing_pyarrow_is_reported(action, monkeypatch, tmp_path):
    monkeypatch.setattr(parquet_ops, "HAS_PYARROW", False)
    path = tmp_path / "output.parquet"
    with pytest.raises(RuntimeError, match="pyarrow"):
        parquet_ops.run(action=action, path=str(path))
    assert not path.exists()


def test_read_parquet(temp_parquet):
    """Test reading a Parquet file."""
    result = parquet_ops.run(path=temp_parquet)
    assert result["row_count"] == 3
    assert result["total_rows"] == 3
    assert "id" in result["columns"]


def test_read_with_max_rows(temp_parquet):
    """Test reading with max_rows limit."""
    result = parquet_ops.run(path=temp_parquet, max_rows=2)
    assert result["row_count"] == 2


def test_read_with_columns(temp_parquet):
    """Test reading with column projection."""
    result = parquet_ops.run(path=temp_parquet, columns=["id", "name"])
    assert set(result["columns"]) == {"id", "name"}


def test_empty_parquet_preserves_column_projection(tmp_path, arrow):
    pa, pq = arrow
    path = tmp_path / "empty.parquet"
    schema = pa.schema([("id", pa.int64()), ("name", pa.string())])
    with pq.ParquetWriter(path, schema):
        pass
    result = parquet_ops.run(path=str(path), columns=["name"])
    assert result["columns"] == ["name"]
    assert result["rows"] == [] and result["total_rows"] == 0


def test_read_nonexistent(arrow, tmp_path):
    with pytest.raises(FileNotFoundError, match="parquet 不存在"):
        parquet_ops.run(path=str(tmp_path / "missing.parquet"))


def test_read_invalid_columns(temp_parquet):
    """Test error for invalid column names."""
    with pytest.raises(ValueError):
        parquet_ops.run(path=temp_parquet, columns=["nonexistent_column"])


def test_write_parquet(temp_jsonl, tmp_path, arrow):
    """Test writing and reading back a real Parquet file."""
    out_path = tmp_path / "output" / "result.parquet"
    result = parquet_ops.run(
        action="write",
        path=str(out_path),
        source_path=temp_jsonl
    )
    assert result["path"] == str(out_path) and result["row_count"] == 2
    assert parquet_ops.run(path=str(out_path))["rows"] == [
        {"id": 1, "name": "foo", "value": 100},
        {"id": 2, "name": "bar", "value": 200},
    ]


def test_invalid_action():
    with pytest.raises(ValueError, match="未知 action"):
        parquet_ops.run(action="invalid")


def test_to_dict():
    """Test to_dict method."""
    d = parquet_ops.to_dict(None)
    assert d["name"] == "parquet_ops"
    assert d["version"] == "1.0.0"
