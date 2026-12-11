"""parquet_meta skill — 只读 footer 的 parquet 体检。"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

SKILL_NAME = "parquet_meta"
SKILL_VERSION = "1.0.0"

_MAX_FILES = 1000
_MAX_REPORTED_ROW_GROUPS = 100
_PARQUET_SUFFIXES = {".parquet", ".pq"}

try:
    import pyarrow.parquet as pq
    HAS_PYARROW = True
except ImportError:
    HAS_PYARROW = False


def _collect_files(path: Path) -> List[Path]:
    """支持单文件或分区目录。"""
    if path.is_file():
        if path.suffix.lower() not in _PARQUET_SUFFIXES:
            raise ValueError(f"不是 parquet 文件: {path}")
        return [path]
    if path.is_dir():
        files = sorted(
            file for file in path.rglob("*")
            if file.suffix.lower() in _PARQUET_SUFFIXES and file.is_file()
        )
        if not files:
            raise FileNotFoundError(f"{path} 下没有 .parquet 或 .pq 文件")
        return files
    raise FileNotFoundError(f"路径不存在: {path}")


@dataclass
class _ColumnMetadata:
    name: str
    logical_type: str
    nullable: bool
    compressions: set[str] = field(default_factory=set)
    null_count: int | None = 0
    minimum: Any = None
    maximum: Any = None
    bounds_available: bool = True

    @classmethod
    def from_schema(cls, column: pq.ColumnSchema) -> _ColumnMetadata:
        logical = column.logical_type
        return cls(
            name=column.path,
            logical_type=column.physical_type if logical.type == "NONE" else str(logical),
            nullable=column.max_definition_level > 0,
        )

    def add_chunk(self, chunk: pq.ColumnChunkMetaData, include_stats: bool) -> None:
        self.compressions.add(chunk.compression)
        if not include_stats or chunk.num_values == 0:
            return
        stats = chunk.statistics
        if stats is None:
            self.null_count = None
            self.bounds_available = False
            return

        if self.null_count is not None:
            count = stats.null_count
            self.null_count = None if count is None else self.null_count + count

        if not self.bounds_available or stats.num_values == 0:
            return
        if not stats.has_min_max:
            self.bounds_available = False
            return
        minimum, maximum = stats.min, stats.max
        if self.minimum is None or minimum < self.minimum:
            self.minimum = minimum
        if self.maximum is None or maximum > self.maximum:
            self.maximum = maximum

    def as_dict(self, include_stats: bool) -> Dict[str, Any]:
        compression = "mixed" if len(self.compressions) > 1 else next(iter(self.compressions), None)
        return {
            "name": self.name,
            "logical_type": self.logical_type,
            "nullable": self.nullable,
            "compression": compression,
            "null_count": self.null_count if include_stats else None,
            "min": str(self.minimum) if self.bounds_available and self.minimum is not None else None,
            "max": str(self.maximum) if self.bounds_available and self.maximum is not None else None,
        }


def run(path: str, include_stats: bool = True) -> Dict[str, Any]:
    """从 Parquet footer 汇总已检查文件的模式、行组和统计。"""
    if not HAS_PYARROW:
        raise RuntimeError("无法读取 Parquet 元数据：需要安装 pyarrow")

    files = _collect_files(Path(path).expanduser().resolve())
    inspected = files[:_MAX_FILES]
    total_rows = total_bytes = row_group_count = 0
    schema = None
    columns: List[_ColumnMetadata] = []
    row_groups: List[Dict[str, Any]] = []
    created_by = ""

    for file in inspected:
        with closing(pq.ParquetFile(file)) as parquet:
            metadata = parquet.metadata
            if schema is None:
                schema = parquet.schema
                columns = [_ColumnMetadata.from_schema(schema.column(i)) for i in range(metadata.num_columns)]
            elif not schema.equals(parquet.schema):
                raise ValueError(f"Parquet 文件列模式不一致：{file}")

            total_rows += metadata.num_rows
            total_bytes += file.stat().st_size
            created_by = created_by or (metadata.created_by or "")
            for index in range(metadata.num_row_groups):
                group = metadata.row_group(index)
                if len(row_groups) < _MAX_REPORTED_ROW_GROUPS:
                    row_groups.append({"index": row_group_count, "rows": group.num_rows, "bytes": group.total_byte_size})
                row_group_count += 1
                for column_index, column in enumerate(columns):
                    column.add_chunk(group.column(column_index), include_stats)

    result = {
        "file_count": len(files),
        "files_inspected": len(inspected),
        "total_rows": total_rows,
        "total_bytes": total_bytes,
        "created_by": created_by,
        "columns": [column.as_dict(include_stats) for column in columns],
        "row_group_count": row_group_count,
        "row_groups": row_groups,
    }
    if len(inspected) < len(files):
        result["_warning"] = f"已检查 {len(inspected)}/{len(files)} 个文件，统计仅覆盖已检查的文件"
    return result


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
    parser.add_argument("--include-stats", action=argparse.BooleanOptionalAction, default=True, help="Include statistics")
    args = parser.parse_args()

    result = run(args.path, args.include_stats)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
