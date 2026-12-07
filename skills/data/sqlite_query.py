"""sqlite_query skill — 只读执行 SQLite 查询。"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List

SKILL_NAME = "sqlite_query"
SKILL_VERSION = "1.0.0"

READ_ONLY_PREFIXES = ("select", "with", "pragma", "explain")


def run(
    db_path: str,
    query: str,
    params: List[Any] | None = None,
    max_rows: int = 1000,
) -> Dict[str, Any]:
    """执行只读 SQL 查询。

    Args:
        db_path: SQLite 文件路径
        query: SQL 语句（SELECT / WITH / PRAGMA / EXPLAIN）
        params: 绑定参数，防注入
        max_rows: 最多返回行数（1-10000）
    """
    path = Path(db_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"数据库不存在: {path}")

    head = query.lstrip().split(None, 1)[0].lower() if query.strip() else ""
    if head not in READ_ONLY_PREFIXES:
        raise PermissionError(f"sqlite_query 只允许只读语句，收到 {head!r}")

    max_rows = max(1, min(int(max_rows), 10_000))
    t0 = time.perf_counter()
    # URI 只读模式：即使 query 里藏了写操作，SQLite 也会直接拒绝
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(query, tuple(params or ()))
        columns = [d[0] for d in (cur.description or [])]
        rows = [dict(r) for r in cur.fetchmany(max_rows + 1)]
    finally:
        conn.close()

    return {
        "columns": columns,
        "rows": rows[:max_rows],
        "row_count": min(len(rows), max_rows),
        "truncated": len(rows) > max_rows,
        "execution_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


def to_dict(self) -> Dict[str, Any]:
    """Serialize skill config to dict for registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
    }


def from_dict(data: Dict[str, Any]) -> "sqlite_query":
    """Deserialize skill config from dict."""
    return sqlite_query()


# Skill metadata for registry
sqlite_query = type("sqlite_query", (), {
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
    parser.add_argument("--query", required=True, help="SQL query")
    parser.add_argument("--params", nargs="*", help="Query parameters")
    parser.add_argument("--max-rows", type=int, default=1000, help="Max rows to return")
    args = parser.parse_args()

    params = args.params
    # Try to convert params to appropriate types
    if params:
        converted = []
        for p in params:
            if p.lower() == "null":
                converted.append(None)
            elif p.lower() == "true":
                converted.append(True)
            elif p.lower() == "false":
                converted.append(False)
            elif "." in p:
                try:
                    converted.append(float(p))
                except ValueError:
                    converted.append(p)
            else:
                try:
                    converted.append(int(p))
                except ValueError:
                    converted.append(p)
        params = converted

    result = run(args.db_path, args.query, params, args.max_rows)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
