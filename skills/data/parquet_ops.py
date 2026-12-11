"""parquet_ops skill — pyarrow 读写 Parquet。"""
from __future__ import annotations

import json
from contextlib import closing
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


def run(action: str = "read", path: str = "", columns: List[str] | None = None,
        max_rows: int = 100, source_path: str | None = None,
        compression: str = "zstd") -> Dict[str, Any]:
    """读/写 parquet。"""
    if action not in ("read", "write"):
        raise ValueError(f"未知 action: {action!r}（可选 read / write）")
    if not HAS_PYARROW:
        raise RuntimeError("无法读写 Parquet：需要安装 pyarrow")

    p = Path(path).expanduser().resolve()

    if action == "read":
        if not p.exists():
            raise FileNotFoundError(f"parquet 不存在: {p}")
        with closing(pq.ParquetFile(p)) as parquet:
            schema = parquet.schema_arrow
            projection = schema.names if columns is None else columns
            missing = set(projection) - set(schema.names)
            if missing:
                raise ValueError(f"列不存在: {sorted(missing)}，可用: {schema.names}")
            batches = parquet.iter_batches(batch_size=min(max_rows, 10_000), columns=columns)
            batch = next(batches, None)
            rows = [] if batch is None else [
                {key: _json_safe(value) for key, value in row.items()} for row in batch.to_pylist()
            ]
            return {
                "columns": list(projection) if batch is None else list(batch.schema.names),
                "rows": rows,
                "row_count": len(rows),
                "total_rows": parquet.metadata.num_rows,
                "bytes": p.stat().st_size,
                "schema": str(schema),
            }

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
