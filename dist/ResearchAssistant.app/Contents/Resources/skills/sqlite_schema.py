"""sqlite_schema skill — 浏览 SQLite 库结构。"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List

SKILL_NAME = "sqlite_schema"
SKILL_VERSION = "1.0.0"


def _ro_connect(db_path: str) -> sqlite3.Connection:
    """创建只读连接。"""
    path = Path(db_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"数据库不存在: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def run(db_path: str, table: str | None = None,
        include_row_count: bool = False) -> Dict[str, Any]:
    """列出表结构。

    Args:
        db_path: SQLite 文件路径
        table: 只查询这一张表；不传则列出全部
        include_row_count: 是否对每张表跑 COUNT(*)（大库会慢）
    """
    conn = _ro_connect(db_path)
    try:
        meta = conn.execute(
            "SELECT name, type FROM sqlite_master "
            "WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        known = {r["name"]: r["type"] for r in meta}
        if table is not None:
            if table not in known:                      # 白名单校验，防止表名拼接注入
                raise ValueError(f"表 {table!r} 不存在，可用: {sorted(known)}")
            names = [(table, known[table])]
        else:
            names = list(known.items())

        tables: List[Dict[str, Any]] = []
        for name, kind in names:
            cols = conn.execute(f'PRAGMA table_info("{name}")').fetchall()
            idx = conn.execute(f'PRAGMA index_list("{name}")').fetchall()
            entry = {
                "table": name,
                "kind": kind,
                "columns": [
                    {"name": c["name"], "type": c["type"] or "ANY",
                     "notnull": bool(c["notnull"]), "pk": bool(c["pk"])}
                    for c in cols
                ],
                "indexes": [i["name"] for i in idx],
            }
            if include_row_count:
                entry["row_count"] = conn.execute(
                    f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            tables.append(entry)
    finally:
        conn.close()
    return {"table_count": len(tables), "tables": tables}


def to_dict(self) -> Dict[str, Any]:
    """Serialize skill config to dict for registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
    }


def from_dict(data: Dict[str, Any]) -> "sqlite_schema":
    """Deserialize skill config from dict."""
    return sqlite_schema()


sqlite_schema = type("sqlite_schema", (), {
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
    parser.add_argument("--db-path", required=True, help="SQLite database path")
    parser.add_argument("--table", help="Specific table to inspect")
    parser.add_argument("--include-row-count", action="store_true", help="Include row counts")
    args = parser.parse_args()

    result = run(args.db_path, args.table, args.include_row_count)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
