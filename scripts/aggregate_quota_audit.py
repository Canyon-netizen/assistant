#!/usr/bin/env python3
"""汇总配额代码审计卡片并原子写入 Markdown 与 JSON 报告。"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.quota_knowledge import (
    index_db_path, knowledge_summary, list_audit_findings,
    resolve_quota_work_dir, sync_knowledge_index,
)

_REPORT = "ACTIONABLE_CODE_AUDIT_REPORT"
_DETAILS = (
    ("symbol", "符号"), ("issue", "问题"), ("impact", "影响"),
    ("fix", "修复"), ("regression_test", "回归测试"),
)


def _markdown_text(value: str) -> str:
    value = " ".join(value.splitlines())
    return re.sub(r"([\\`*_{}\[\]()<>|&])", r"\\\1", value)


def _render_markdown(report: dict, root: Path, out_dir: Path) -> str:
    lines = [
        "# 可行动代码审计报告", "",
        f'去重后共 {report["total"]} 条发现，以下列出 {len(report["findings"])} 条。', "",
        "| 严重级别 | 类别 | 数量 |", "| --- | --- | ---: |",
    ]
    for severity, categories in report["by_severity_category"].items():
        if not categories:
            lines.append(f"| {severity} | — | 0 |")
        for category, count in categories.items():
            lines.append(f"| {severity} | {_markdown_text(category) or '—'} | {count} |")
    for severity in report["by_severity_category"]:
        lines.extend(["", f"## {severity}", ""])
        selected = [item for item in report["findings"] if item["severity"] == severity]
        if not selected:
            lines.append("本节无条目。")
        for item in selected:
            location = item["file_path"]
            if item["lines"]:
                location += f':{item["lines"]}'
            lines.extend([f"### {_markdown_text(location)}", ""])
            for field, label in _DETAILS:
                lines.append(f'- **{label}** {_markdown_text(item[field]) or "—"}')
            sources = []
            for source in dict.fromkeys([item["doc_rel_path"], *item["source_docs"]]):
                relative = os.path.relpath(root / source, out_dir)
                href = quote(Path(relative).as_posix())
                sources.append(f"[{_markdown_text(source)}]({href})")
            lines.extend([f'- **来源（{item["occurrences"]} 条记录）** ' + "、".join(sources), ""])
    return "\n".join(lines).rstrip() + "\n"


def _atomic_write(path: Path, content: str) -> None:
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quota-dir")
    parser.add_argument("--db-path")
    parser.add_argument("--out-dir")
    parser.add_argument("--top", type=int, default=100)
    parser.add_argument("--skip-sync", action="store_true")
    args = parser.parse_args(argv)
    if args.top < 1:
        parser.error("--top 须为正整数。")
    try:
        db = index_db_path(args.db_path)
        root = resolve_quota_work_dir(args.quota_dir)
        if args.skip_sync:
            summary = knowledge_summary(db_path=db, quota_dir=args.quota_dir)
            if not summary["indexed"] or not summary["work_dir"]:
                parser.error("--skip-sync 需要已有的配额知识索引。")
            root = Path(summary["work_dir"])
            sync = None
        else:
            if root is None:
                parser.error("未找到配额产物目录。")
            sync = sync_knowledge_index(root, db)
            if sync["status"] != "ok":
                parser.error("未能同步配额产物目录。")
            root = Path(sync["work_dir"])

        out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else root
        report = {"work_dir": str(root), "sync": sync,
                  **list_audit_findings(limit=args.top, db_path=db)}
        markdown = _render_markdown(report, root, out_dir)
        structured = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        out_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write(out_dir / f"{_REPORT}.md", markdown)
        _atomic_write(out_dir / f"{_REPORT}.json", structured)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    print(f'已写入 {len(report["findings"])} 条去重发现至 {out_dir}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
