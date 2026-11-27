"""postgres_inspect skill — 执行计划 + 表结构。"""
from __future__ import annotations

import os
from typing import Any, Dict, List

SKILL_NAME = "postgres_inspect"
SKILL_VERSION = "1.0.0"

try:
    import psycopg2
    import psycopg2.extras
    HAS_PSYCOPG2 = True
except ImportError:
    psycopg2 = None
    HAS_PSYCOPG2 = False

TABLES_SQL = """
SELECT c.relname AS name,
       pg_size_pretty(pg_total_relation_size(c.oid)) AS size_pretty,
       (SELECT json_agg(json_build_object(
                   'name', a.attname, 'type', format_type(a.atttypid, a.atttypmod))
                ORDER BY a.attnum)
          FROM pg_attribute a
         WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped) AS columns
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.relkind = 'r' AND n.nspname = %s
 ORDER BY pg_total_relation_size(c.oid) DESC
 LIMIT 200
"""


def _collect_seq_scans(node: Dict[str, Any], found: List[str]) -> None:
    """递归找出计划树里的 Seq Scan 节点。"""
    if node.get("Node Type") == "Seq Scan":
        found.append(node.get("Relation Name", "?"))
    for child in node.get("Plans", []) or []:
        _collect_seq_scans(child, found)


def _mock_tables_result() -> Dict[str, Any]:
    """当没有 psycopg2 时返回 mock 数据。"""
    return {
        "schema": "public",
        "table_count": 2,
        "tables": [
            {
                "name": "users",
                "size_pretty": "128 kB",
                "columns": [
                    {"name": "id", "type": "integer"},
                    {"name": "name", "type": "character varying(255)"},
                    {"name": "created_at", "type": "timestamp without time zone"},
                ]
            },
            {
                "name": "orders",
                "size_pretty": "256 kB",
                "columns": [
                    {"name": "id", "type": "integer"},
                    {"name": "user_id", "type": "integer"},
                    {"name": "amount", "type": "numeric(10,2)"},
                ]
            },
        ],
        "_warning": "psycopg2-binary not installed, returning mock data",
    }


def run(action: str = "tables", query: str | None = None,
        schema: str = "public", dsn: str | None = None) -> Dict[str, Any]:
    """执行计划 / 表清单。"""
    if not HAS_PSYCOPG2:
        # 优雅降级
        if action == "tables":
            return _mock_tables_result()
        return {"error": "psycopg2-binary not installed", "plan": None}

    dsn = dsn or os.environ.get("PG_DSN", "")
    if not dsn:
        # 没有 DSN，返回 mock 数据
        if action == "tables":
            return _mock_tables_result()
        return {"error": "No DSN provided and PG_DSN not set", "plan": None}

    conn = psycopg2.connect(dsn, connect_timeout=10)
    try:
        conn.set_session(readonly=True, autocommit=True)
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            if action == "tables":
                cur.execute(TABLES_SQL, (schema,))
                rows = [dict(r) for r in cur.fetchall()]
                return {"schema": schema, "table_count": len(rows), "tables": rows}

            if action == "explain":
                if not query:
                    raise ValueError("action=explain 需要 query 参数")
                # 只看计划不真跑（ANALYZE=false），避免 EXPLAIN ANALYZE 真执行写副作用
                cur.execute(f"EXPLAIN (FORMAT JSON) {query}")
                plan_json = cur.fetchone()["QUERY PLAN"]
                root = plan_json[0]["Plan"] if isinstance(plan_json, list) else plan_json["Plan"]
                seq: List[str] = []
                _collect_seq_scans(root, seq)
                return {"plan": {
                    "node_type": root.get("Node Type"),
                    "total_cost": root.get("Total Cost"),
                    "plan_rows": root.get("Plan Rows"),
                    "seq_scans": sorted(set(seq)),
                    "raw": plan_json,
                }}
            raise ValueError(f"未知 action: {action!r}（可选 explain / tables）")
    finally:
        conn.close()


def to_dict(self) -> Dict[str, Any]:
    """Serialize skill config to dict for registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
    }


def from_dict(data: Dict[str, Any]) -> "postgres_inspect":
    """Deserialize skill config from dict."""
    return postgres_inspect()


postgres_inspect = type("postgres_inspect", (), {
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
    parser.add_argument("--action", choices=["explain", "tables"], default="tables", help="Action")
    parser.add_argument("--query", help="SQL query for explain")
    parser.add_argument("--schema", default="public", help="Schema name")
    parser.add_argument("--dsn", help="PostgreSQL DSN")
    args = parser.parse_args()

    result = run(args.action, args.query, args.schema, args.dsn)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
