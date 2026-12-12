"""duckdb_export skill — COPY 结果到 parquet/csv/json。"""
from __future__ import annotations

import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, List

SKILL_NAME = "duckdb_export"
SKILL_VERSION = "1.0.0"

try:
    import duckdb
    HAS_DUCKDB = True
except ImportError:
    HAS_DUCKDB = False

from skills.data.duckdb_query import _register_source, _validate_select_query

ALLOWED_ROOTS = (Path.home() / "data", Path.cwd() / "data", Path.cwd() / "out")
_EXPORT_VIEW = "_export_result"
_COPY_OPTS = {"parquet": "(FORMAT PARQUET, COMPRESSION ZSTD)",
              "csv": "(FORMAT CSV, HEADER true)",
              "json": "(FORMAT JSON)"}


def _guard_out_path(out_path: str, overwrite: bool) -> Path:
    """输出路径必须严格落在白名单目录内、不能是目录，且默认不覆盖。"""
    if not isinstance(out_path, str) or not out_path.strip():
        raise ValueError("out_path 必须是非空路径字符串")
    out = Path(out_path).expanduser().resolve()
    if not any(out != root.resolve() and out.is_relative_to(root.resolve()) for root in ALLOWED_ROOTS):
        raise PermissionError(f"输出路径必须严格位于白名单目录内: {out}（允许根目录: {ALLOWED_ROOTS}）")
    if out.is_dir():
        raise IsADirectoryError(f"输出路径是已存在的目录，必须指向文件: {out}")
    if out.exists() and not overwrite:
        raise FileExistsError(f"{out} 已存在；需要覆盖请显式传 overwrite=true")
    return out


def run(query: str, path: str, out_path: str, extra_paths: List[str] | None = None,
        format: str = "parquet", overwrite: bool = False) -> Dict[str, Any]:
    """执行 SELECT 并把结果 COPY 到文件。"""
    if not HAS_DUCKDB:
        return {
            "error": "duckdb 未安装，无法导出文件",
            "hint": "pip install duckdb",
            "unavailable": True,
        }

    if format not in _COPY_OPTS:
        raise ValueError(f"不支持 format={format!r}，可选: {sorted(_COPY_OPTS)}")
    out = _guard_out_path(out_path, overwrite)

    t0 = time.perf_counter()
    con = duckdb.connect(database=":memory:")
    try:
        clean_query = _validate_select_query(con, query)
        for i, src in enumerate([path] + list(extra_paths or [])):
            view = "data" if i == 0 else f"data{i + 1}"
            _register_source(con, view, src)

        con.sql(clean_query).create_view(_EXPORT_VIEW, replace=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=out.parent) as directory:
            staged = Path(directory) / f"staged.{format}"
            # 兼容仅接受字符串字面量的旧版 DuckDB；使用固定视图与安全暂存文件名，避免用户查询/文件名拼入 COPY。
            destination = str(staged).replace("'", "''")
            rows_written = con.execute(
                f"COPY (SELECT * FROM {_EXPORT_VIEW}) TO '{destination}' {_COPY_OPTS[format]}"
            ).fetchone()[0]
            size = staged.stat().st_size
            if overwrite:
                staged.replace(out)
            else:
                # 并发导出时，目标存在即失败，保留先写入的文件。
                out.hardlink_to(staged)
    finally:
        con.close()

    return {
        "out_path": str(out),
        "format": format,
        "bytes": size,
        "rows_written": rows_written,
        "execution_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


def to_dict(self) -> Dict[str, Any]:
    """Serialize skill config to dict for registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
    }


def from_dict(data: Dict[str, Any]) -> "duckdb_export":
    """Deserialize skill config from dict."""
    return duckdb_export()


duckdb_export = type("duckdb_export", (), {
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
    parser.add_argument("--path", required=True, help="Input data file")
    parser.add_argument("--query", required=True, help="SQL query")
    parser.add_argument("--out-path", required=True, help="Output file path")
    parser.add_argument("--extra-paths", nargs="*", help="Extra file paths")
    parser.add_argument("--format", choices=["parquet", "csv", "json"], default="parquet", help="Output format")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing file")
    args = parser.parse_args()

    result = run(args.query, args.path, args.out_path, args.extra_paths, args.format, args.overwrite)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("error"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
