"""Tests for duckdb_export skill."""

import csv
import json

import pytest

from skills.data import duckdb_export, duckdb_query
from workflows.engine import _classify_result


@pytest.fixture
def source(tmp_path):
    csv_path = tmp_path / "输入's.csv"
    csv_path.write_text("id,name,value\n1,foo,100\n2,bar,200\n3,baz,300\n")
    return csv_path


@pytest.fixture
def output_dir(monkeypatch, tmp_path):
    directory = tmp_path / "导出's"
    monkeypatch.setattr(duckdb_export, "ALLOWED_ROOTS", (directory,))
    return directory


def test_missing_dependency_is_reported_as_failure(source, output_dir, monkeypatch):
    monkeypatch.setattr(duckdb_export, "HAS_DUCKDB", False)
    result = duckdb_export.run("SELECT * FROM data", str(source), str(output_dir / "out.parquet"))

    assert "duckdb" in result["error"]
    assert "out_path" not in result
    assert "rows_written" not in result
    assert "bytes" not in result
    assert _classify_result(result)[0] == "failed"
    assert not output_dir.exists()


def test_invalid_format(source, output_dir):
    pytest.importorskip("duckdb")
    with pytest.raises(ValueError, match="format"):
        duckdb_export.run("SELECT * FROM data", str(source), str(output_dir / "out.xyz"), format="invalid")


def test_output_path_outside_allowed_roots(source, output_dir):
    pytest.importorskip("duckdb")
    with pytest.raises(PermissionError):
        duckdb_export.run("SELECT * FROM data", str(source), str(output_dir.parent / "out.parquet"))


@pytest.mark.parametrize("create_root", [False, True])
def test_output_path_equal_to_allowed_root_is_rejected(source, output_dir, create_root):
    pytest.importorskip("duckdb")
    if create_root:
        output_dir.mkdir()
    before_parent_entries = set(output_dir.parent.iterdir())

    with pytest.raises(PermissionError):
        duckdb_export.run("SELECT * FROM data", str(source), str(output_dir), overwrite=True)

    assert set(output_dir.parent.iterdir()) == before_parent_entries


@pytest.mark.parametrize("overwrite", [False, True])
def test_output_path_existing_subdir_inside_allowed_root_is_rejected(source, output_dir, overwrite):
    pytest.importorskip("duckdb")
    existing_subdir = output_dir / "nested_dir"
    existing_subdir.mkdir(parents=True)
    before_entries = set(output_dir.iterdir())

    with pytest.raises(IsADirectoryError):
        duckdb_export.run("SELECT * FROM data", str(source), str(existing_subdir), overwrite=overwrite)

    assert set(output_dir.iterdir()) == before_entries
    assert list(existing_subdir.iterdir()) == []


def test_export_rejects_parenthesis_breakout_injection(source, output_dir, tmp_path):
    pytest.importorskip("duckdb")
    evil = tmp_path / "evil_breakout.csv"
    malicious = f"SELECT 1) TO '{evil}' --"

    with pytest.raises((PermissionError, ValueError)):
        duckdb_export.run(malicious, str(source), str(output_dir / "out.csv"), format="csv")

    assert not evil.exists()
    assert not output_dir.exists()


def test_export_rejects_multistatement_copy_injection(source, output_dir, tmp_path):
    pytest.importorskip("duckdb")
    evil = tmp_path / "evil_multi.csv"
    malicious = f"SELECT 1; COPY (SELECT 1) TO '{evil}'"

    with pytest.raises(PermissionError):
        duckdb_export.run(malicious, str(source), str(output_dir / "out.csv"), format="csv")

    assert not evil.exists()
    assert not output_dir.exists()


@pytest.mark.parametrize(
    "query_template",
    [
        "COPY (SELECT 1) TO '{evil}'",
        "ATTACH '{evil}' AS evil_db",
        "PRAGMA database_list",
        "SET memory_limit='128MB'",
        "INSTALL httpfs",
        "LOAD httpfs",
        "CREATE TABLE evil_tbl (id INT)",
        "DROP VIEW data",
        "INSERT INTO data VALUES (9, 'x', 0)",
        "UPDATE data SET name='x'",
        "DELETE FROM data",
        "EXPLAIN SELECT * FROM data",
        "EXPLAIN ANALYZE COPY (SELECT 1) TO '{evil}'",
    ],
)
def test_export_rejects_non_select_statements(source, output_dir, tmp_path, query_template):
    pytest.importorskip("duckdb")
    evil = tmp_path / "evil_stmt.out"
    malicious = query_template.format(evil=evil)

    with pytest.raises(PermissionError):
        duckdb_export.run(malicious, str(source), str(output_dir / "out.csv"), format="csv")

    assert not evil.exists()
    assert not output_dir.exists()


@pytest.mark.parametrize("empty_query", ["", "   ", ";;;", "-- comment only"])
def test_export_rejects_empty_or_comment_only_queries(source, output_dir, empty_query):
    pytest.importorskip("duckdb")
    with pytest.raises(ValueError):
        duckdb_export.run(empty_query, str(source), str(output_dir / "out.csv"), format="csv")
    assert not output_dir.exists()


def test_export_filename_with_sql_payload_never_enters_copy_sql(source, output_dir, tmp_path):
    pytest.importorskip("duckdb")
    evil = tmp_path / "evil_name.csv"
    tricky_output = output_dir / f"a'); COPY (SELECT 1) TO '{evil.name}'; --.csv"
    result = duckdb_export.run(
        "SELECT id, name FROM data WHERE id = 1;",
        str(source), str(tricky_output), format="csv",
    )

    assert result["rows_written"] == 1
    assert tricky_output.exists()
    assert not evil.exists()
    assert list(output_dir.iterdir()) == [tricky_output]


@pytest.mark.parametrize("format", ["csv", "json", "parquet"])
def test_export_round_trip(source, output_dir, format):
    pytest.importorskip("duckdb")
    output = output_dir / f"文件's.{format}"
    result = duckdb_export.run(
        "SELECT id, name FROM data WHERE value >= 200 ORDER BY id;",
        str(source), str(output), format=format,
    )

    assert result["out_path"] == str(output.resolve())
    assert result["format"] == format
    assert result["bytes"] == output.stat().st_size > 0
    assert result["rows_written"] == 2
    queried = duckdb_query.run(str(output), "SELECT * FROM data ORDER BY id")
    assert queried["rows"] == [{"id": 2, "name": "bar"}, {"id": 3, "name": "baz"}]


def test_empty_export_has_zero_rows(source, output_dir):
    pytest.importorskip("duckdb")
    output = output_dir / "empty.json"
    result = duckdb_export.run("SELECT * FROM data WHERE false", str(source), str(output), format="json")

    assert output.read_bytes() == b""
    assert result["bytes"] == result["rows_written"] == 0


def test_multiple_sources_and_overwrite(source, output_dir):
    duckdb = pytest.importorskip("duckdb")
    output_dir.mkdir()
    output = output_dir / "out.csv"
    output.write_text("previous contents")
    other = source.with_name("额外.ndjson")
    other.write_text(json.dumps({"id": 2, "score": 20}) + "\n")
    args = (
        "SELECT data.name, data2.score FROM data JOIN data2 USING (id)",
        str(source), str(output),
    )

    with pytest.raises(FileExistsError):
        duckdb_export.run(*args, extra_paths=[str(other)], format="csv")
    assert output.read_text() == "previous contents"

    with pytest.raises(duckdb.BinderException, match="missing_column"):
        duckdb_export.run(
            "SELECT missing_column FROM data", str(source), str(output), format="csv", overwrite=True,
        )
    assert output.read_text() == "previous contents"

    result = duckdb_export.run(*args, extra_paths=[str(other)], format="csv", overwrite=True)
    assert result["rows_written"] == 1
    with output.open(newline="") as exported:
        assert list(csv.DictReader(exported)) == [{"name": "bar", "score": "20"}]
    assert list(output_dir.iterdir()) == [output]


def test_to_dict():
    result = duckdb_export.to_dict(None)
    assert result["name"] == "duckdb_export"
    assert result["version"] == "1.0.0"
