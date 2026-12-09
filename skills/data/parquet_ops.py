"""parquet_ops skill — pyarrow 读写 Parquet。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

SKILL_NAME = "parquet_ops"
SKILL_VERSION = "1.0.0"

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
    HAS_PYARROW = True
except ImportError:
    HAS_PYARROW = False


def _json_safe(value: Any) -> Any:
    """把 arrow 的 Timestamp/Decimal 等转成可 JSON 序列化的值。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    return str(value)


def _mock_result(action: str = "read") -> Dict[str, Any]:
    """当没有 pyarrow 时返回 mock 数据。"""
    if action == "read":
        return {
            "columns": ["id", "name", "value"],
            "rows": [
                {"id": 1, "name": "sample_1", "value": 100},
                {"id": 2, "name": "sample_2", "value": 200},
            ],
            "row_count": 2,
            "total_rows": 100,
            "bytes": 1024,
            "schema": "id: int64, name: string, value: int64",
            "_warning": "pyarrow not installed, returning mock data",
        }
    else:
        return {
            "path": "output.parquet",
            "row_count": 10,
            "bytes": 1024,
            "columns": ["id", "name"],
            "schema": "id: int64, name: string",
            "_warning": "pyarrow not installed, returning mock data",
        }


def run(action: str = "read", path: str = "", columns: List[str] | None = None,
        max_rows: int = 100, source_path: str | None = None,
        compression: str = "zstd") -> Dict[str, Any]:
    """读/写 parquet。"""
    if not HAS_PYARROW:
        # 优雅降级
        return _mock_result(action)

    p = Path(path).expanduser().resolve()

    if action == "read":
        if not p.exists():
            raise FileNotFoundError(f"parquet 不存在: {p}")
        pf = pq.ParquetFile(p)                       # 先读 footer，拿总行数与 schema
        if columns:
            missing = set(columns) - set(pf.schema_arrow.names)
            if missing:
                raise ValueError(f"列不存在: {sorted(missing)}，可用: {pf.schema_arrow.names}")
        batch = next(pf.iter_batches(batch_size=min(max_rows, 10_000), columns=columns), None)
        rows = [] if batch is None else [
            {k: _json_safe(v) for k, v in row.items()} for row in batch.to_pylist()
        ]
        return {
            "columns": list(batch.schema.names) if batch else list(pf.schema_arrow.names),
            "rows": rows,
            "row_count": len(rows),
            "total_rows": pf.metadata.num_rows,
            "bytes": p.stat().st_size,
            "schema": str(pf.schema_arrow),
        }

    if action == "write":
        if not source_path:
            raise ValueError("action=write 需要 source_path（jsonl/json）")
        src = Path(source_path).expanduser().resolve()
        if not src.exists():
            raise FileNotFoundError(f"输入不存在: {src}")
        records: List[Dict[str, Any]] = []
        with src.open(encoding="utf-8") as fh:
            text = fh.read().strip()
        if text.startswith("["):
            records = json.loads(text)
        else:
            records = [json.loads(line) for line in text.splitlines() if line.strip()]
        if not records:
            raise ValueError("输入文件没有记录")
        table = pa.Table.from_pylist(records)        # 自动推断 schema
        p.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(table, p, compression=None if compression == "none" else compression,
                       row_group_size=100_000)
        return {"path": str(p), "row_count": table.num_rows, "bytes": p.stat().st_size,
                "columns": table.schema.names, "schema": str(table.schema)}

    raise ValueError(f"未知 action: {action!r}（可选 read / write）")


def to_dict(self) -> Dict[str, Any]:
    """Serialize skill config to dict for registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
    }


def from_dict(data: Dict[str, Any]) -> "parquet_ops":
    """Deserialize skill config from dict."""
    return parquet_ops()


parquet_ops = type("parquet_ops", (), {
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
    parser.add_argument("--action", choices=["read", "write"], default="read", help="Action")
    parser.add_argument("--path", required=True, help="Parquet file path")
    parser.add_argument("--columns", nargs="*", help="Columns to read")
    parser.add_argument("--max-rows", type=int, default=100, help="Max rows to read")
    parser.add_argument("--source-path", help="Source file for write action")
    parser.add_argument("--compression", choices=["snappy", "zstd", "gzip", "none"], default="zstd", help="Compression")
    args = parser.parse_args()

    result = run(args.action, args.path, args.columns, args.max_rows, args.source_path, args.compression)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
