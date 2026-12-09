"""mysql_schema skill — 浏览 MySQL 库结构。"""
from __future__ import annotations

import os
from typing import Any, Dict, List

SKILL_NAME = "mysql_schema"
SKILL_VERSION = "1.0.0"

try:
    import pymysql
    import pymysql.cursors
    HAS_PYMysql = True
except ImportError:
    pymysql = None
    HAS_PYMysql = False

from skills.data.mysql_query import _parse_dsn

COLUMNS_SQL = """
SELECT TABLE_NAME AS tbl, COLUMN_NAME AS col, COLUMN_TYPE AS ctype,
       IS_NULLABLE AS nullable, COLUMN_KEY AS ckey, COLUMN_DEFAULT AS cdefault
  FROM information_schema.COLUMNS
 WHERE TABLE_SCHEMA = %s {extra}
 ORDER BY TABLE_NAME, ORDINAL_POSITION
"""


def _mock_result() -> Dict[str, Any]:
    """当没有 PyMySQL 时返回 mock 数据。"""
    return {
        "database": "sample_db",
        "table_count": 2,
        "tables": [
            {
                "name": "users",
                "engine": "InnoDB",
                "row_count": 1000,
                "data_mb": 0.5,
                "columns": [
                    {"name": "id", "type": "int", "nullable": False, "key": "PRI", "default": None},
                    {"name": "name", "type": "varchar(255)", "nullable": True, "key": "", "default": None},
                    {"name": "email", "type": "varchar(255)", "nullable": False, "key": "UNI", "default": None},
                ]
            },
            {
                "name": "orders",
                "engine": "InnoDB",
                "row_count": 5000,
                "data_mb": 2.0,
                "columns": [
                    {"name": "id", "type": "int", "nullable": False, "key": "PRI", "default": None},
                    {"name": "user_id", "type": "int", "nullable": False, "key": "MUL", "default": None},
                    {"name": "amount", "type": "decimal(10,2)", "nullable": True, "key": "", "default": None},
                ]
            },
        ],
        "_warning": "PyMySQL not installed, returning mock data",
    }


def run(dsn: str | None = None, table: str | None = None,
        include_row_count: bool = False) -> Dict[str, Any]:
    """列出表结构。"""
    if not HAS_PYMysql:
        # 优雅降级
        return _mock_result()

    dsn = dsn or os.environ.get("MYSQL_DSN", "")
    if not dsn:
        # 没有 DSN，返回 mock 数据
        return _mock_result()

    kwargs = _parse_dsn(dsn)
    database = kwargs.get("database")
    if not database:
        raise ValueError("DSN 必须包含库名，例如 mysql://user:pass@host:3306/mydb")

    conn = pymysql.connect(cursorclass=pymysql.cursors.DictCursor,
                           connect_timeout=10, autocommit=True, **kwargs)
    try:
        with conn.cursor() as cur:
            extra, args = "", [database]
            if table:
                extra, args = "AND TABLE_NAME = %s", [database, table]
            cur.execute(COLUMNS_SQL.format(extra=extra), args)
            cols = cur.fetchall()
            if table and not cols:
                cur.execute("SHOW TABLES")
                raise ValueError(
                    f"表 {table!r} 不存在，可用: {[list(r.values())[0] for r in cur.fetchall()][:50]}")

            grouped: Dict[str, Dict[str, Any]] = {}
            for c in cols:
                entry = grouped.setdefault(c["tbl"], {
                    "name": c["tbl"], "engine": "", "columns": [],
                    "row_count": None, "data_mb": None,
                })
                entry["columns"].append({
                    "name": c["col"], "type": c["ctype"],
                    "nullable": c["nullable"] == "YES",
                    "key": c["ckey"] or "", "default": c["cdefault"],
                })

            if include_row_count:
                cur.execute(
                    "SELECT TABLE_NAME AS tbl, ENGINE AS eng, TABLE_ROWS AS rrows, "
                    "       ROUND(DATA_LENGTH/1048576, 2) AS mb "
                    "  FROM information_schema.TABLES "
                    " WHERE TABLE_SCHEMA = %s", (database,))
                for r in cur.fetchall():
                    if r["tbl"] in grouped:
                        grouped[r["tbl"]]["engine"] = r["eng"] or ""
                        grouped[r["tbl"]]["row_count"] = r["rrows"]
                        grouped[r["tbl"]]["data_mb"] = float(r["mb"] or 0)
    finally:
        conn.close()

    tables: List[Dict[str, Any]] = list(grouped.values())[:200]
    return {"database": database, "table_count": len(tables), "tables": tables}


def to_dict(self) -> Dict[str, Any]:
    """Serialize skill config to dict for registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
    }


def from_dict(data: Dict[str, Any]) -> "mysql_schema":
    """Deserialize skill config from dict."""
    return mysql_schema()


mysql_schema = type("mysql_schema", (), {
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
    parser.add_argument("--dsn", help="MySQL DSN")
    parser.add_argument("--table", help="Specific table to inspect")
    parser.add_argument("--include-row-count", action="store_true", help="Include row counts")
    args = parser.parse_args()

    result = run(args.dsn, args.table, args.include_row_count)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
