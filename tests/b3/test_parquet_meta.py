"""Parquet footer tests using local files and explicit dependency isolation."""
from decimal import Decimal

import pytest

from skills.data import parquet_meta


@pytest.fixture
def arrow():
    return pytest.importorskip("pyarrow"), pytest.importorskip("pyarrow.parquet")


@pytest.fixture
def temp_parquet(tmp_path, arrow):
    pa, pq = arrow
    schema = pa.schema([
        pa.field("id", pa.int64(), nullable=False),
        pa.field("name", pa.string()),
        pa.field("price", pa.decimal128(4, 2)),
    ])
    table = pa.Table.from_pydict({
        "id": [2, 17, 5],
        "name": ["foo", None, "bar"],
        "price": [Decimal("1.50"), Decimal("0.20"), Decimal("1.35")],
    }, schema=schema)
    path = tmp_path / "test.parquet"
    pq.write_table(table, path, row_group_size=1)
    return path


def test_missing_pyarrow_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(parquet_meta, "HAS_PYARROW", False)
    with pytest.raises(RuntimeError, match="pyarrow"):
        parquet_meta.run(path=str(tmp_path / "unknown.parquet"))


def test_read_metadata(temp_parquet, arrow, monkeypatch):
    _, pq = arrow

    def reject_scan(*args, **kwargs):
        raise AssertionError("读取 footer 时不应扫描数据行")

    for method in ("read", "read_row_group", "iter_batches"):
        monkeypatch.setattr(pq.ParquetFile, method, reject_scan)

    result = parquet_meta.run(path=str(temp_parquet))
    assert result["file_count"] == result["files_inspected"] == 1
    assert result["total_rows"] == 3
    assert result["row_group_count"] == 3
    assert [group["rows"] for group in result["row_groups"]] == [1, 1, 1]
    cols = {column["name"]: column for column in result["columns"]}
    assert cols["id"]["logical_type"] == "INT64" and cols["id"]["nullable"] is False
    assert (cols["id"]["min"], cols["id"]["max"], cols["id"]["null_count"]) == ("2", "17", 0)
    assert (cols["name"]["logical_type"], cols["name"]["nullable"]) == ("String", True)
    assert (cols["name"]["min"], cols["name"]["max"], cols["name"]["null_count"]) == ("bar", "foo", 1)
    assert cols["price"]["logical_type"].startswith("Decimal(")
    assert (cols["price"]["min"], cols["price"]["max"]) == ("0.20", "1.50")


def test_read_without_stats(temp_parquet):
    result = parquet_meta.run(path=str(temp_parquet), include_stats=False)
    for column in result["columns"]:
        assert column["min"] is column["max"] is column["null_count"] is None


def test_read_empty_file_uses_footer_schema(tmp_path, arrow):
    pa, pq = arrow
    path = tmp_path / "empty.parquet"
    schema = pa.schema([pa.field("id", pa.int64(), nullable=False)])
    with pq.ParquetWriter(path, schema):
        pass
    result = parquet_meta.run(path=str(path))
    assert result["row_group_count"] == result["total_rows"] == 0
    assert result["row_groups"] == []
    assert result["columns"] == [{
        "name": "id", "logical_type": "INT64", "nullable": False,
        "compression": None, "null_count": 0, "min": None, "max": None,
    }]


def test_partitioned_directory_aggregates_matching_footers(tmp_path, arrow):
    pa, pq = arrow
    partition = tmp_path / "group=two"
    partition.mkdir()
    pq.write_table(pa.table({"id": [1, 3]}), tmp_path / "file.parquet", compression="none")
    pq.write_table(pa.table({"id": [2, 20]}), partition / "part.PQ", compression="snappy")

    result = parquet_meta.run(path=str(tmp_path))
    assert result["file_count"] == result["files_inspected"] == 2
    assert result["total_rows"] == 4
    assert [group["index"] for group in result["row_groups"]] == [0, 1]
    column = result["columns"][0]
    assert (column["min"], column["max"], column["compression"]) == ("1", "20", "mixed")


def test_missing_statistics_remain_unknown(tmp_path, arrow):
    pa, pq = arrow
    pq.write_table(pa.table({"id": [1, 2]}), tmp_path / "a.parquet")
    pq.write_table(
        pa.table({"id": [100, None]}), tmp_path / "b.parquet", write_statistics=False,
    )
    column = parquet_meta.run(path=str(tmp_path))["columns"][0]
    assert column["min"] is column["max"] is column["null_count"] is None


def test_partition_cap_discloses_incomplete_totals(tmp_path, arrow, monkeypatch):
    pa, pq = arrow
    pq.write_table(pa.table({"id": [1, 2]}), tmp_path / "a.parquet", row_group_size=1)
    pq.write_table(pa.table({"id": [42]}), tmp_path / "b.parquet")
    monkeypatch.setattr(parquet_meta, "_MAX_FILES", 1)
    monkeypatch.setattr(parquet_meta, "_MAX_REPORTED_ROW_GROUPS", 1)

    result = parquet_meta.run(path=str(tmp_path))
    assert result["file_count"] == 2 and result["files_inspected"] == 1
    assert result["total_rows"] == result["row_group_count"] == 2
    assert len(result["row_groups"]) == 1
    assert "1/2" in result["_warning"]


def test_different_partition_schemas_are_reported(tmp_path, arrow):
    pa, pq = arrow
    pq.write_table(pa.table({"id": [1]}), tmp_path / "a.parquet")
    pq.write_table(pa.table({"id": ["string"]}), tmp_path / "b.parquet")
    with pytest.raises(ValueError, match="列模式不一致"):
        parquet_meta.run(path=str(tmp_path))


def test_nonexistent_path(arrow, tmp_path):
    with pytest.raises(FileNotFoundError, match="路径不存在"):
        parquet_meta.run(path=str(tmp_path / "missing.parquet"))


def test_invalid_file(arrow, tmp_path):
    path = tmp_path / "not-parquet.txt"
    path.write_text("not a parquet file")
    with pytest.raises(ValueError, match="不是 parquet 文件"):
        parquet_meta.run(path=str(path))


def test_to_dict():
    assert parquet_meta.to_dict(None) == {"name": "parquet_meta", "version": "1.0.0"}
