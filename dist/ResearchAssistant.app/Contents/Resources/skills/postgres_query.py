"""postgres_query skill — 只读查询 PostgreSQL。"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List

SKILL_NAME = "postgres_query"
SKILL_VERSION = "1.0.0"

try:
    import psycopg2
    import psycopg2.extras
    HAS_PSYCOPG2 = True
except ImportError:
    psycopg2 = None
    HAS_PSYCOPG2 = False

READ_ONLY_PREFIXES = ("select", "with", "explain", "show")
_SENSITIVE = ("password", "passwd", "pwd")


def _mask_dsn(dsn: str) -> str:
    """日志里不出现密码。"""
    out = dsn
    for key in _SENSITIVE:
        if key in out:
            out = out.split(key)[0] + key + "=***"
    return out


def _unavailable_result(reason: str, hint: str) -> Dict[str, Any]:
    """没有驱动 / 没有连接串时**如实说不可用**，一个数据行都不给。

    ## ⚠ 2026-10-03 修：这里原来返回三条**编造**的行

        rows = [{"id": 1, "name": "sample_1", "value": 100}, …]
        row_count = 3
        server_version = "mock"
        _warning = "psycopg2-binary not installed, returning mock data"

    两个问题叠在一起，第二个更隐蔽：

    ① **编造数据**。对一个科研工具来说，「查不到」时返回**长得像查询结果的
       假行**，比抛异常坏得多 —— 那三行会顺着报告流进结论里，
       变成「实验数据」。项目约定一直是「显式标注降级绝不显示假数据」。

    ② **错误信号绕过了引擎的检测**。信号写在 `_warning` 里，而引擎的
       `workflows/engine.py::_ERROR_KEYS` 是
       `("error", "errors", "write_error", "warning", "warnings")`
       —— **`_warning` 的下划线开头不匹配任何一个** ⇒ 步骤判 **ok**。
       （同族的 `postgres_inspect.py:78,85` 做对了：返回 `{"error": …}`。
       三个 query skill 与自己的兄弟不一致。）

    ⇒ 保留响应结构（`columns` / `rows` / `row_count` 键都在），
      但 `rows` 为空、`row_count` 为 0，并带**引擎认得的** `error` 键。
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
        max_rows: int = 1000, statement_timeout_ms: int = 15000) -> Dict[str, Any]:
    """执行只读查询。dsn 缺省读 PG_DSN 环境变量。"""
    if not HAS_PSYCOPG2:
        return _unavailable_result(
            "psycopg2-binary 未安装，无法执行查询",
            "pip install psycopg2-binary（这次**没有返回任何数据行**，"
            "不会用假数据糊弄过去）")

    dsn = dsn or os.environ.get("PG_DSN", "")
    if not dsn:
        return _unavailable_result(
            "没有提供 DSN，且环境变量 PG_DSN 未设置",
            "传 dsn= 参数或设置 PG_DSN（这次**没有返回任何数据行**）")

    head = query.lstrip().split(None, 1)[0].lower() if query.strip() else ""
    if head not in READ_ONLY_PREFIXES:
        raise PermissionError(f"postgres_query 只允许只读语句，收到 {head!r}")
    max_rows = max(1, min(int(max_rows), 10_000))

    t0 = time.perf_counter()
    conn = psycopg2.connect(dsn, connect_timeout=10)
    try:
        conn.set_session(readonly=True, autocommit=True)   # 服务端强制只读
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(f"SET statement_timeout = {int(statement_timeout_ms)}")
            cur.execute(query, params or None)
            columns = [d.name for d in (cur.description or [])]
            rows = [dict(r) for r in cur.fetchmany(max_rows + 1)]
            cur.execute("SHOW server_version")
            server_version = cur.fetchone()["server_version"]
    finally:
        conn.close()

    return {
        "columns": columns,
        "rows": rows[:max_rows],
        "row_count": min(len(rows), max_rows),
        "truncated": len(rows) > max_rows,
        "execution_ms": round((time.perf_counter() - t0) * 1000, 2),
        "server_version": server_version,
    }


def to_dict(self) -> Dict[str, Any]:
    """Serialize skill config to dict for registry."""
    return {
        "name": SKILL_NAME,
        "version": SKILL_VERSION,
    }


def from_dict(data: Dict[str, Any]) -> "postgres_query":
    """Deserialize skill config from dict."""
    return postgres_query()


postgres_query = type("postgres_query", (), {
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
    parser.add_argument("--dsn", help="PostgreSQL DSN")
    parser.add_argument("--params", nargs="*", help="Query parameters")
    parser.add_argument("--max-rows", type=int, default=1000, help="Max rows")
    parser.add_argument("--timeout", type=int, default=15000, help="Statement timeout (ms)")
    args = parser.parse_args()

    result = run(args.query, args.dsn, args.params, args.max_rows, args.timeout)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
