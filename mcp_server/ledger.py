"""运行台账的纯文本汇总命令。"""
from __future__ import annotations

import argparse
from contextlib import closing

from core.paths import data_path
from mcp_server.state import connect_state, summarize_events


def main(argv=None):
    """按调用数降序显示工具、状态或运行，耗时单位为毫秒。"""
    parser = argparse.ArgumentParser(description="查看科研助手 MCP 运行台账")
    parser.add_argument("--state-db", default=str(data_path("assistant_state.db")))
    parser.add_argument("--by", choices=("tool", "status", "run"), default="tool")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("limit 必须是正整数：请给出需要显示的汇总行数")
    with closing(connect_state(args.state_db)) as conn:
        rows = summarize_events(conn, args.by)[:args.limit]
    print(f"{args.by:<32}  {'count':>8}  {'latency_ms':>12}")
    for row in rows:
        print(f"{row[args.by]:<32}  {row['count']:>8}  {row['latency_ms']:>12}")


if __name__ == "__main__":
    main()
