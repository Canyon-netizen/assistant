"""duckdb_query skill — 直接对文件跑 SQL。"""
from __future__ import annotations

import glob
import time
from pathlib import Path
from typing import Any, Dict, List

SKILL_NAME = "duckdb_query"
SKILL_VERSION = "1.0.0"

try:
    import duckdb
    HAS_DUCKDB = True
except ImportError:
    HAS_DUCKDB = False

_SUFFIX_READER = {
    ".csv": "read_csv_auto", ".tsv": "read_csv_auto",
    ".parquet": "read_parquet", ".pq": "read_parquet",
    ".json": "read_json_auto", ".jsonl": "read_json_auto", ".ndjson": "read_json_auto",
}


def _reader(path: str) -> str:
    """按扩展名挑 reader；glob 时看第一个匹配文件。"""
    matches = sorted(glob.glob(path)) if any(ch in path for ch in "*?[") else [path]
    if not matches:
        raise FileNotFoundError(f"没有文件匹配: {path}")
    suffix = Path(matches[0]).suffix.lower()
    if suffix not in _SUFFIX_READER:
        raise ValueError(f"不支持的文件类型 {suffix!r}，支持: {sorted(_SUFFIX_READER)}")
    return _SUFFIX_READER[suffix]


def _register_source(con, view: str, path: str) -> None:
    """把文件路径作为表函数参数绑定，再为关系创建视图。"""
    con.table_function(_reader(path), [path]).create_view(view)


def _validate_select_query(con, query: str, *, allow_explain: bool = False) -> str:
    """校验并返回单条只读 SELECT 语句（fail-closed）。

    默认严格仅放行单条 ``SELECT``；``duckdb_query`` 与 ``duckdb_export`` 均保持
    ``allow_explain=False``，避免 DuckDB ``EXPLAIN ANALYZE COPY ...`` 产生写盘副作用。
    """
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query 必须是非空 SQL 字符串")

    try:
        statements = con.extract_statements(query)
    except duckdb.Error as exc:
        raise ValueError(f"无法解析 SQL 语句: {exc}") from exc

    if not statements:
        raise ValueError("query 不包含可执行的 SQL 语句")
    if len(statements) != 1:
        raise PermissionError(f"只允许执行单条只读语句，收到 {len(statements)} 条语句")

    allowed_types = {duckdb.StatementType.SELECT}
    if allow_explain:
        allowed_types.add(duckdb.StatementType.EXPLAIN)

    stmt_type = statements[0].type
    if stmt_type not in allowed_types:
        raise PermissionError(f"只允许只读 SELECT 语句，拒绝执行 {stmt_type.name} 语句")

    clean_query = query.strip()
    while clean_query.endswith(";"):
        clean_query = clean_query[:-1].rstrip()
    return clean_query


def _unavailable_result(reason: str, hint: str) -> Dict[str, Any]:
    """没有 duckdb 时**如实说不可用**，一个数据行都不给。

    ⚠ 2026-10-03 修：原来这里返回三条**编造**的行
    （`{"id":1,"name":"sample_1","value":100}` …）+ `row_count: 3`
    + `source_rows: {"data": 3}`，错误信号写在 **`_warning`** 里 ——
    下划线开头，不匹配引擎的 `workflows/engine.py::_ERROR_KEYS`
    （`error` / `errors` / `write_error` / `warning` / `warnings`）
    ⇒ 步骤判 **ok**。

    这一条比另外两个 SQL skill 更糟：`duckdb_query` 的入参是**文件路径**，
    而 `tests/b3/test_duckdb_query.py::test_nonexistent_file_no_duckdb`
    调的正是 `run("/nonexistent/file.csv", …)` —— 路径打错也返回三行假数据。
    用户看到 `row_count: 3` 会以为文件读到了。

    ⇒ 保留响应结构，但 `rows` 为空、`row_count` 为 0、`source_rows` 为空，
      并带**引擎认得的** `error` 键。
    """
    return {
        "error": reason,
        "columns": [],
        "rows": [],
        "row_count": 0,
        "truncated": False,
        "source_rows": {},
        "execution_ms": 0.0,
        "unavailable": True,
        "hint": hint,
    }


def run(path: str, query: str, extra_paths: List[str] | None = None,
        max_rows: int = 1000) -> Dict[str, Any]:
    """把文件注册成 data/data2/... 后执行 SQL。"""
    if not HAS_DUCKDB:
        return _unavailable_result(
            "duckdb 未安装，无法执行查询",
            "pip install duckdb（这次**没有返回任何数据行**）")

    max_rows = max(1, min(int(max_rows), 10_000))
    sources = [path] + list(extra_paths or [])

    # 检查所有文件是否存在
    for src in sources:
        matches = sorted(glob.glob(src)) if any(ch in src for ch in "*?[") else [src]
        if not matches:
            raise FileNotFoundError(f"没有文件匹配: {src}")

    t0 = time.perf_counter()

    con = duckdb.connect(database=":memory:")   # 纯内存，不落盘
    try:
        clean_query = _validate_select_query(con, query)
        source_rows: Dict[str, int] = {}
        for i, src in enumerate(sources):
            view = "data" if i == 0 else f"data{i + 1}"
            _register_source(con, view, src)
            source_rows[view] = con.execute(f"SELECT COUNT(*) FROM {view}").fetchone()[0]

        cur = con.execute(clean_query)
        columns = [d[0] for d in (cur.description or [])]
        rows = cur.fetchmany(max_rows + 1)
    finally:
        con.close()

    return {
        "columns": columns,
        "rows": [dict(zip(columns, r)) for r in rows[:max_rows]],
        "row_count": min(len(rows), max_rows),
        "truncated": len(rows) > max_rows,
        "source_rows": source_rows,
        "execution_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


def to_dict(self) -> Dict[str, Any]:
    """Serialize skill config to dict for registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
    }


def from_dict(data: Dict[str, Any]) -> "duckdb_query":
    """Deserialize skill config from dict."""
    return duckdb_query()


duckdb_query = type("duckdb_query", (), {
    "run": staticmethod(run),
    "to_dict": staticmethod(to_dict),
    "from_dict": staticmethod(from_dict),
    "__name__": SKILL_NAME,
    "__version__": SKILL_VERSION,
})


def register():
    """Register this skill with the registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
        "run": run,
    }


# CLI entry point
def main():
    import argparse
    import json

    parser = argparse.ArgumentParser(description=f"{SKILL_NAME} v{SKILL_VERSION}")
    parser.add_argument("--path", required=True, help="Data file or glob path")
    parser.add_argument("--query", required=True, help="SQL query")
    parser.add_argument("--extra-paths", nargs="*", help="Extra file paths")
    parser.add_argument("--max-rows", type=int, default=1000, help="Max rows")
    args = parser.parse_args()

    result = run(args.path, args.query, args.extra_paths, args.max_rows)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
