"""只读汇总人工闸门与任务中在等用户决定的事。

不改库文件本身，其他文件一概不写；唯一例外是 SQLite 可能自行建出
<库>-wal、<库>-shm 两个辅助文件，不属于这里的只读承诺。
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from core.paths import data_path
from router import state
from router.cli import _Parser
from router.config import load_config
from router.records import message_id_for


def _gates(db) -> list[dict]:
    path = Path(db)
    if not path.exists():
        return []
    try:
        # 不初始化、不创建或修改库文件，其他文件一概不写；SQLite 可能自行
        # 建出 <库>-wal、<库>-shm。活库保留 mode=ro，不能用 immutable=1。
        # URI 转义路径中的问号等字符。
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("PRAGMA busy_timeout=30000")
            items = []
            with state.read_snapshot(conn):
                for gate in state.pending_gates(conn):
                    ticket = state.get_ticket(conn, gate.ticket_id)
                    if ticket is None or ticket.state == "ended":
                        continue
                    message = state.get_message(conn, message_id_for(ticket.ticket_id, "ask", gate.decision_id))
                    question = message.text if message is not None else (
                        f"工单 {ticket.ticket_id[:8]}（{ticket.title}）在等你批第二步："
                        f"python -m router approve {gate.decision_id[:8]}")
                    items.append({"kind": "gate", "ticket_id": ticket.ticket_id,
                                  "decision_id": gate.decision_id, "title": ticket.title,
                                  "question": question, "since": gate.created_at})
            return items
    except sqlite3.OperationalError as exc:
        if str(exc).startswith("no such table:"):
            return []
        raise


def _section(lines, number) -> list[str] | None:
    """只认指定前缀的二级标题，正文在下一个二级标题前结束。"""
    for index, line in enumerate(lines):
        if line.startswith(f"## {number}"):
            end = index + 1
            while end < len(lines) and not lines[end].startswith("## "):
                end += 1
            return lines[index + 1:end]
    return None


def _status(task_dir) -> dict | None:
    path = Path(task_dir) / "STATUS.md"
    item = {"kind": "status", "task_dir": str(task_dir), "status_path": str(path),
            "lines": [], "status_updated_at": None, "guessed": True, "error": None}
    # 读不到必须显式列出，不能把检查失败当成没有待决定的事。
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        updated = next((match.group(1) for line in lines
                        if (match := re.match(r"^更新[:：]\s*(.+?)\s*$", line))), None)
        item["status_updated_at"] = updated if updated is not None else datetime.fromtimestamp(
            path.stat().st_mtime, timezone.utc).isoformat(timespec="milliseconds")
    except FileNotFoundError:
        item["error"] = "没有 STATUS.md"
        return item
    except UnicodeError:
        item["error"] = "STATUS.md 不是合法 UTF-8，请修正编码"
        return item
    except OSError as exc:
        item["error"] = f"读 STATUS.md 失败：{exc}"
        return item
    section = _section(lines, 4)
    if section is None:
        item["error"] = "找不到第 4 节"
        return item
    fixed = [match.group(1) for line in section
             if (match := re.match(r"^\s*[-*]\s*在等我决定[:：]\s*(.+?)\s*$", line))]
    if fixed:
        item["lines"] = [value for value in fixed if value != "无"]
        item["guessed"] = False
    else:
        first = "\n".join(_section(lines, 1) or [])
        if "已完成" in first or "已收尾" in first:
            return None
        keywords = ("等你决定", "等我决定", "等用户决定", "要你决定", "等你说", "要不要")
        negatives = ("没有", "无需", "不需要")
        item["lines"] = [re.sub(r"^[\s*-]+", "", line) for line in section
                         if any(word in line for word in keywords)
                         and not any(word in line for word in negatives)]
    return item if item["lines"] else None


def collect(config) -> dict:
    """先列未结束工单的待批闸门，再按配置顺序检查任务。"""
    items = _gates(config["db"])
    for task_dir in config["task_status"]["task_dirs"]:
        item = _status(task_dir)
        if item is not None:
            items.append(item)
    return {"items": items}


def render(result) -> str:
    """一切正常时返回空串；检查失败和猜测均在正文中标明。"""
    lines = []
    gates = [item for item in result["items"] if item["kind"] == "gate"]
    statuses = [item for item in result["items"] if item["kind"] == "status"]
    if gates:
        lines.append("待批闸门：")
        for item in gates:
            lines.append(f"- 工单 {item['ticket_id'][:8]}（{item['title']}），"
                         f"自 {item['since']}：{item['question']}")
    if statuses:
        lines.append("在等你决定的事：")
        for item in statuses:
            if item["error"] is not None:
                lines.append(f"- {item['task_dir']}：读不到——{item['error']}")
                continue
            guessed = "按关键词猜的；" if item["guessed"] else ""
            lines.append(f"- {item['task_dir']}（{guessed}STATUS 更新："
                         f"{item['status_updated_at']}）：" + "；".join(item["lines"]))
    return "\n".join(lines)


def panel_cli(argv=None) -> int:
    """提供静默文本面板或 JSON；输入与数据库错误返回 2。"""
    try:
        parser = _Parser(description="只列在等你决定的事")
        parser.add_argument("--config", default=data_path("router", "config.json"), help="JSON 配置路径")
        parser.add_argument("--json", action="store_true", help="输出 JSON")
        args = parser.parse_args(argv)
        result = collect(load_config(args.config))
        output = json.dumps(result, ensure_ascii=False) if args.json else render(result)
        if output:
            print(output)
        return 0
    except (ValueError, OSError, UnicodeError, sqlite3.Error) as exc:
        print(f"面板出错：{exc}；请检查命令参数、配置和文件权限后重试", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(panel_cli())
