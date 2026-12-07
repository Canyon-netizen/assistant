"""mysql_query skill — 只读查询 MySQL/MariaDB。"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List
from urllib.parse import urlparse, unquote

SKILL_NAME = "mysql_query"
SKILL_VERSION = "1.0.0"

try:
    import pymysql
    import pymysql.cursors
    HAS_PYMysql = True
except ImportError:
    pymysql = None
    HAS_PYMysql = False

READ_ONLY_PREFIXES = ("select", "with", "show", "describe", "desc", "explain")


def _parse_dsn(dsn: str) -> Dict[str, Any]:
    """mysql://user:pass@host:3306/db → connect kwargs（元组变量在调用处再传）。"""
    u = urlparse(dsn)
    if u.scheme not in ("mysql", "mysql+pymysql"):
        raise ValueError(f"不支持的 DSN scheme: {u.scheme!r}")
    if not u.hostname:
        raise ValueError("DSN 缺少 host")
    return {
        "host": u.hostname,
        "port": u.port or 3306,
        "user": unquote(u.username or "root"),
        "password": unquote(u.password or ""),
        "database": (u.path or "/").lstrip("/") or None,
        "charset": "utf8mb4",
    }


def _unavailable_result(reason: str, hint: str) -> Dict[str, Any]:
    """没有 PyMySQL / 没有 DSN 时**如实说不可用**，一个数据行都不给。

    ⚠ 2026-10-03 修：原来这里返回三条**编造**的行
    （`{"id":1,"name":"sample_1","value":100}` …）+ `row_count: 3`，
    错误信号写在 **`_warning`** 里 —— 下划线开头，不匹配引擎的
    `workflows/engine.py::_ERROR_KEYS`
    （`error` / `errors` / `write_error` / `warning` / `warnings`）
    ⇒ 步骤判 **ok**。

    对科研工具来说，「查不到」时返回**长得像查询结果的假行**，
    比抛异常坏得多：那三行会顺着报告流进结论里变成「实验数据」。
    ⇒ 保留响应结构，但 `rows` 为空、`row_count` 为 0，
      并带**引擎认得的** `error` 键。
    """
    return {
        "error": reason,
        "columns": [],
        "rows": [],
        "row_count": 0,
        "truncated": False,
        "execution_ms": 0.0,
        "unavailable": True,
        "hint": hint,
    }


def run(query: str, dsn: str | None = None, params: List[Any] | None = None,
        max_rows: int = 1000, timeout_ms: int = 15000) -> Dict[str, Any]:
    """执行只读查询。"""
    if not HAS_PYMysql:
        return _unavailable_result(
            "PyMySQL 未安装，无法执行查询",
            "pip install pymysql（这次**没有返回任何数据行**）")

    dsn = dsn or os.environ.get("MYSQL_DSN", "")
    if not dsn:
        return _unavailable_result(
            "没有提供 DSN，且环境变量 MYSQL_DSN 未设置",
            "传 dsn= 参数或设置 MYSQL_DSN（这次**没有返回任何数据行**）")

    head = query.lstrip().split(None, 1)[0].lower() if query.strip() else ""
    if head not in READ_ONLY_PREFIXES:
        raise PermissionError(f"mysql_query 只允许只读语句，收到 {head!r}")
    max_rows = max(1, min(int(max_rows), 10_000))

    kwargs = _parse_dsn(dsn)
    t0 = time.perf_counter()
    conn = pymysql.connect(cursorclass=pymysql.cursors.DictCursor,
                           connect_timeout=10, read_timeout=30,
                           autocommit=True, **kwargs)
    try:
        with conn.cursor() as cur:
            # MySQL 5.7.8+ / MariaDB 10.1.1+：服务端强制超时，慢查询不会拖死后端
            try:
                cur.execute("SET SESSION max_execution_time = %s", (int(timeout_ms),))
            except pymysql.err.MySQLError:
                pass                                   # 老版本不支持则跳过
            cur.execute(query, params or None)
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


def from_dict(data: Dict[str, Any]) -> "mysql_query":
    """Deserialize skill config from dict."""
    return mysql_query()


mysql_query = type("mysql_query", (), {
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
    parser.add_argument("--query", required=True, help="SQL query")
    parser.add_argument("--dsn", help="MySQL DSN")
    parser.add_argument("--params", nargs="*", help="Query parameters")
    parser.add_argument("--max-rows", type=int, default=1000, help="Max rows")
    parser.add_argument("--timeout", type=int, default=15000, help="Timeout (ms)")
    args = parser.parse_args()

    result = run(args.query, args.dsn, args.params, args.max_rows, args.timeout)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
