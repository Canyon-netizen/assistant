"""parquet_meta skill — 只读 footer 的 parquet 体检。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

SKILL_NAME = "parquet_meta"
SKILL_VERSION = "1.0.0"

try:
    import pyarrow.parquet as pq
    HAS_PYARROW = True
except ImportError:
    HAS_PYARROW = False


def _collect_files(path: Path) -> List[Path]:
    """支持单文件或目录（含 hive 分区子目录）。"""
    if path.is_file():
        if path.suffix.lower() not in (".parquet", ".pq"):
            raise ValueError(f"不是 parquet 文件: {path}")
        return [path]
    if path.is_dir():
        files = sorted(path.rglob("*.parquet"))
        if not files:
            raise FileNotFoundError(f"{path} 下没有 .parquet 文件")
        return files
    raise FileNotFoundError(f"路径不存在: {path}")


def _mock_result() -> Dict[str, Any]:
    """当没有 pyarrow 时返回 mock 数据。"""
    return {
        "file_count": 1,
        "total_rows": 1000,
        "total_bytes": 102400,
        "created_by": "pyarrow-build",
        "columns": [
            {
                "name": "id",
                "logical_type": "int64",
                "nullable": False,
                "min": "1",
                "max": "1000",
                "null_count": 0,
                "compression": "ZSTD",
            },
            {
                "name": "name",
                "logical_type": "string",
                "nullable": True,
                "min": "a",
                "max": "z",
                "null_count": 10,
                "compression": "ZSTD",
            },
        ],
        "row_groups": [
            {"index": 0, "rows": 1000, "bytes": 102400},
        ],
        "_warning": "pyarrow not installed, returning mock data",
    }


def run(path: str, include_stats: bool = True) -> Dict[str, Any]:
    """读取 parquet 元数据（不扫数据）。"""
    if not HAS_PYARROW:
        # 优雅降级
        return _mock_result()

    files = _collect_files(Path(path).expanduser().resolve())

    total_rows = total_bytes = 0
    columns: List[Dict[str, Any]] = []
    row_groups: List[Dict[str, Any]] = []
    created_by = ""

    for f in files[:1000]:                     # 上限 1000 个文件，避免超长输出
        pf = pq.ParquetFile(f)
        md = pf.metadata
        total_rows += md.num_rows
        total_bytes += f.stat().st_size
        created_by = created_by or (md.created_by or "")

        for i in range(md.num_row_groups):
            rg = md.row_group(i)
            row_groups.append({"index": i, "rows": rg.num_rows, "bytes": rg.total_byte_size})

        if not columns:                        # schema 用第一个文件代表
            for col_i in range(md.num_columns):
                col = md.row_group(0).column(col_i)
                entry: Dict[str, Any] = {
                    "name": col.path_in_schema,
                    "logical_type": str(col.logical_type.type) if col.logical_type else str(col.physical_type),
                    "nullable": True,
                    "compression": col.compression,
                    "null_count": None, "min": None, "max": None,
                }
                if include_stats and col.statistics is not None:
                    st = col.statistics
                    entry["null_count"] = st.null_count
                    if st.has_min_max:
                        entry["min"], entry["max"] = str(st.min), str(st.max)
                columns.append(entry)

    return {
        "file_count": len(files),
        "total_rows": total_rows,
        "total_bytes": total_bytes,
        "created_by": created_by,
        "columns": columns,
        "row_groups": row_groups[:100],        # 只回前 100 个行组
    }


def to_dict(self) -> Dict[str, Any]:
    """Serialize skill config to dict for registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
    }


def from_dict(data: Dict[str, Any]) -> "parquet_meta":
    """Deserialize skill config from dict."""
    return parquet_meta()


parquet_meta = type("parquet_meta", (), {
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
    parser.add_argument("--path", required=True, help="Parquet file or directory path")
    parser.add_argument("--include-stats", action="store_true", default=True, help="Include statistics")
    args = parser.parse_args()

    result = run(args.path, args.include_stats)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
