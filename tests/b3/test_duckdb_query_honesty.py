"""duckdb_query 的降级契约：**查不到就一个数据行都不给**。

## 为什么要单独一个文件（而不是并进 test_sql_query_honesty.py）

这个 skill 比另外两个 SQL skill **更危险**：入参是**文件路径**。
原判据里有一条：

    test_nonexistent_file_no_duckdb → run("/nonexistent/file.csv", "SELECT 1")
                                      assert "_warning" in result

也就是说**路径打错也返回三行编造数据**（`row_count: 3`）。
用户看到 `row_count: 3` 会以为文件真的读到了 —— 而那个文件根本不存在。

所以这里的判据除了「不给假行」，还要钉住**每条失败路径都不给**：
驱动未装、文件不存在、类型不支持。

其余理由（同 `test_sql_query_honesty.py` 的文件头）：
`_warning` 下划线开头，不匹配 `workflows/engine.py::_ERROR_KEYS`
（`error`/`errors`/`write_error`/`warning`/`warnings`）⇒ 步骤判 `ok`。
"""
import pytest

from skills.data import duckdb_query
from workflows.engine import _classify_result

_FABRICATED = "sample_1"


@pytest.fixture(autouse=True)
def no_duckdb(monkeypatch):
    monkeypatch.setattr(duckdb_query, "HAS_DUCKDB", False)


def _assert_honest(result, label):
    assert not (result.get("rows") or []), \
        "%s 在不可用时返回了数据行：%r" % (label, result.get("rows"))
    assert result.get("row_count") == 0, \
        "%s 报了 row_count=%r 但一行都没给" % (label, result.get("row_count"))
    assert "error" in result, "%s 没有 error 键" % label
    assert "_warning" not in result, \
        "%s 仍在用 _warning —— 它不匹配 engine._ERROR_KEYS" % label
    state, _ = _classify_result(result)
    assert state == "failed", \
        "%s 被引擎判成 %r —— 不可用却看起来成功了" % (label, state)


def test_没装duckdb时不给任何数据行():
    _assert_honest(duckdb_query.run("data.csv", "SELECT 1"), "duckdb_query")


def test_文件不存在时也不给数据行():
    """⚠ 本文件最要紧的一条。

    路径打错是科研里极常见的操作（目录写错、扩展名漏了）。
    以前它返回三行 `sample_N` 假数据 + `row_count: 3`。
    """
    _assert_honest(duckdb_query.run("/nonexistent/file.csv", "SELECT 1"),
                   "duckdb_query/不存在的文件")


def test_空字符串路径也不给数据行():
    _assert_honest(duckdb_query.run("", "SELECT 1"), "duckdb_query/空路径")


@pytest.mark.parametrize("suffix", [".csv", ".jsonl", ".parquet"])
def test_各种支持的输入文件都不给假数据(tmp_path, suffix):
    p = tmp_path / ("t" + suffix)
    p.write_text("id,name,value\n1,foo,100\n")
    _assert_honest(duckdb_query.run(str(p), "SELECT * FROM data"),
                   "duckdb_query/%s" % suffix)


def test_不支持的文件类型也不给数据行(tmp_path):
    """老判据里有一条 `test_unsupported_file_type_no_duckdb`，
    它断言「不支持的类型也返回 mock 数据 + `_warning`」——
    连类型都不对，路径也是错的，却仍给出一行像样结果。"""
    p = tmp_path / "t.txt"
    p.write_text("hello")
    _assert_honest(duckdb_query.run(str(p), "SELECT 1"),
                   "duckdb_query/不支持的类型")


def test_返回里不含任何编造特征值():
    r = duckdb_query.run("/nonexistent/file.csv", "SELECT 1")
    assert _FABRICATED not in repr(r), \
        "返回值里出现了编造行的特征值 %r" % _FABRICATED


def test_source_rows在不可用时是空的而不是3():
    """以前是 `source_rows: {"data": 3}` —— 直接宣称读到了 3 行。"""
    r = duckdb_query.run("/nonexistent/file.csv", "SELECT 1")
    assert not (r.get("source_rows") or {}), \
        "不可用时 source_rows 不该有内容：%r" % r.get("source_rows")


def test_to_dict():
    d = duckdb_query.to_dict(None)
    assert d["name"] == "duckdb_query"
    assert d["version"] == "1.0.0"


@pytest.fixture
def real_duckdb_csv(monkeypatch, tmp_path):
    pytest.importorskip("duckdb")
    monkeypatch.setattr(duckdb_query, "HAS_DUCKDB", True)
    csv_path = tmp_path / "sample.csv"
    csv_path.write_text("id,name\n1,foo\n2,bar\n", encoding="utf-8")
    return csv_path


def test_real_duckdb_allows_single_select_with_semicolon(real_duckdb_csv):
    result = duckdb_query.run(
        str(real_duckdb_csv),
        "WITH filtered AS (SELECT id, name FROM data WHERE id >= 2) SELECT * FROM filtered;",
    )
    assert result["rows"] == [{"id": 2, "name": "bar"}]
    assert result["row_count"] == 1


def test_real_duckdb_rejects_parenthesis_breakout(real_duckdb_csv, tmp_path):
    evil = tmp_path / "evil_query_breakout.csv"
    with pytest.raises((PermissionError, ValueError)):
        duckdb_query.run(str(real_duckdb_csv), f"SELECT 1) TO '{evil}' --")
    assert not evil.exists()


def test_real_duckdb_rejects_multistatement_copy_injection(real_duckdb_csv, tmp_path):
    evil = tmp_path / "evil_query_multi.csv"
    with pytest.raises(PermissionError):
        duckdb_query.run(str(real_duckdb_csv), f"SELECT 1; COPY (SELECT 1) TO '{evil}'")
    assert not evil.exists()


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
        "INSERT INTO data VALUES (9, 'x')",
        "UPDATE data SET name='x'",
        "DELETE FROM data",
        "EXPLAIN SELECT * FROM data",
        "EXPLAIN ANALYZE COPY (SELECT 1) TO '{evil}'",
    ],
)
def test_real_duckdb_rejects_non_select_statements(real_duckdb_csv, tmp_path, query_template):
    evil = tmp_path / "evil_query_stmt.out"
    with pytest.raises(PermissionError):
        duckdb_query.run(str(real_duckdb_csv), query_template.format(evil=evil))
    assert not evil.exists()


@pytest.mark.parametrize("empty_query", ["", "   ", ";;;", "-- comment only"])
def test_real_duckdb_rejects_empty_or_comment_only_queries(real_duckdb_csv, empty_query):
    with pytest.raises(ValueError):
        duckdb_query.run(str(real_duckdb_csv), empty_query)
