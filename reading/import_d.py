"""导入 D 的历史笔记，并核对文件、论文和四段笔记的数量。"""
from __future__ import annotations

import argparse
import io
import json
import re
from contextlib import closing, redirect_stdout
from pathlib import Path

import yaml

from db import connect
from db.dpr_source import (
    CARD_MIN_CHARS, PAPERS_SUBDIR, chunk_source, ingest_dpr, iter_papers,
    iter_unique_papers, paper_id_of,
)
# 直接复用 A 的私有头部边界，避免和论文入库使用两套切头规则。
from db.dpr_source import _FRONTMATTER_RE
from mcp_server.state import connect_state
from reading.notes import write


_REQUIRED = ("tldr", "motivation", "method", "result", "conclusion")
_SUMMARY_HEADING = re.compile(r"^##[ \t]+论文详细总结（自动生成）[ \t]*$", re.MULTILINE)


def _note_metadata(header, fallback_meta):
    try:
        meta = yaml.safe_load(header) if header is not None else None
    except yaml.YAMLError:
        meta = None
    if isinstance(meta, dict):
        return meta, "yaml"
    # 遍历器提供的 meta 已是该副本 parse_frontmatter 的结果；折行会丢续行。
    return fallback_meta, "fallback"


def _four_part(meta):
    fields = {}
    for key in (*_REQUIRED, "context", "title_zh"):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            fields[key] = value.strip()
    return fields, [key for key in _REQUIRED if key not in fields]


def _deep_dive(body):
    heading = _SUMMARY_HEADING.search(body)
    if heading is None:
        return ""
    markdown = body[heading.end():].strip()
    # 只删除末尾独占一行的结束标记，保留正文中提及的“（完）”。
    return re.sub(r"^[ \t]*（完）[ \t]*\Z", "", markdown, flags=re.MULTILINE).strip()


def _copy_order(copy):
    path, _ = copy
    return path.parent.parts[-3:], path.as_posix()


def _select_notes(copies, dpr_root):
    """两类笔记分别取第一份有效内容，并保留各自的实际路径与解析器。"""
    selected = {}
    kept_missing = []
    for index, (md_path, fallback_meta) in enumerate(copies):
        text = md_path.read_text(encoding="utf-8", errors="replace")
        header = _FRONTMATTER_RE.match(text)
        meta, parser = _note_metadata(header.group(1) if header else None, fallback_meta)
        path = md_path.relative_to(dpr_root).as_posix()
        overview, missing = _four_part(meta)
        if index == 0:
            kept_missing = missing
        if "four-part" not in selected and not missing:
            selected["four-part"] = (json.dumps(overview, ensure_ascii=False), path, parser)
        if "deep-dive" not in selected:
            body = text[header.end():] if header else text
            summary = _deep_dive(body)
            if summary:
                selected["deep-dive"] = (summary, path, parser)
        if len(selected) == 2:
            break
    return selected, kept_missing


def _missing_paper_reason(md_path, meta):
    if chunk_source(md_path, meta) is None:
        return (f"chunk_source 返回 None：标题、中文结构化字段和英文摘要组成的卡片"
                f"清理后少于 {CARD_MIN_CHARS} 字符，ingest_dpr 会跳过")
    return "卡片有效，但当前 papers 表中没有此 id；尚未入库或未完成 ingest_dpr"


def _consistency_problems(report):
    checks = (
        ("md_total = not_paper + unreadable + duplicates + unique", report["md_total"],
         report["not_paper"] + report["unreadable"] + report["duplicates"] + report["unique"]),
        ("unique = papers_present + paper_missing", report["unique"],
         report["papers_present"] + len(report["paper_missing"])),
        ("four_part_written + four_part_already + four_part_missing = papers_present",
         report["four_part_written"] + report["four_part_already"] + len(report["four_part_missing"]),
         report["papers_present"]),
    )
    return [f"{name} 不成立：左侧 {left}，右侧 {right}，差额 {left - right:+d}"
            for name, left, right in checks if left != right]


def import_notes(dpr_root, papers_conn, state_conn) -> dict:
    dpr_root = Path(dpr_root)
    paper_root = dpr_root / PAPERS_SUBDIR
    if not paper_root.is_dir():
        raise FileNotFoundError(f"D 论文目录不存在：{paper_root}")
    all_md = sorted(path for path in paper_root.rglob("*.md") if path.is_file())
    # 与 iter_papers 的 */*/*/*.md 一致：按目录深度分类，不另加日期校验。
    dated = {path for path in all_md if len(path.relative_to(paper_root).parts) == 4}
    parsed = list(iter_papers(dpr_root))
    unique = list(iter_unique_papers(dpr_root))
    parsed_paths = {path for path, _ in parsed}
    kept_paths = {path for path, _ in unique}
    duplicate_files = {}
    copies_by_id = {}
    for path, meta in parsed:
        pid = paper_id_of(path, meta)
        copies_by_id.setdefault(pid, []).append((path, meta))
        if path not in kept_paths:
            duplicate_files.setdefault(pid, []).append(path.relative_to(dpr_root).as_posix())
    fulltext_complete = sum(path.with_suffix(".txt").is_file()
                            and path.with_suffix(".txt").stat().st_size >= 1000 for path, _ in unique)
    not_paper = len(all_md) - len(dated)
    report = {
        "md_total": len(all_md), "not_paper": not_paper,
        "not_paper_files": [path.relative_to(dpr_root).as_posix() for path in all_md if path not in dated],
        "parsed": len(parsed), "unreadable": len(all_md) - not_paper - len(parsed),
        "unreadable_files": [path.relative_to(dpr_root).as_posix() for path in sorted(dated - parsed_paths)],
        "unique": len(unique), "duplicates": len(parsed) - len(unique), "duplicate_files": duplicate_files,
        "papers_present": 0, "paper_missing": [],
        "four_part_written": 0, "four_part_already": 0, "four_part_missing": [],
        "deep_dive_written": 0, "deep_dive_already": 0, "deep_dive_missing": 0,
        "four_part_from_other_copy": [], "deep_dive_from_other_copy": [],
        "deep_dive_missing_files": [], "parsers": {"yaml": 0, "fallback": 0}, "fallback_files": [],
        "fulltext_complete": fulltext_complete,
        "deduplication": "复用 iter_unique_papers：优先同名 .txt ≥1000 字节的副本，再取最新日目录；未下载全文。"
                         + ("本次未发现完整 .txt，仅按日目录择新。" if fulltext_complete == 0 else ""),
    }
    for md_path, meta in unique:
        pid = paper_id_of(md_path, meta)
        path = md_path.relative_to(dpr_root).as_posix()
        if papers_conn.execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone() is None:
            report["paper_missing"].append({"paper_id": pid, "path": path,
                                            "reason": _missing_paper_reason(md_path, meta)})
            continue
        report["papers_present"] += 1
        # 主副本始终排第一；其余按日目录、同日路径从新到旧查找。
        others = sorted((copy for copy in copies_by_id[pid] if copy[0] != md_path),
                        key=_copy_order, reverse=True)
        selected, missing = _select_notes([(md_path, meta), *others], dpr_root)
        if "four-part" not in selected:
            report["four_part_missing"].append({"paper_id": pid, "path": path, "fields": missing})
        else:
            _, used_path, parser = selected["four-part"]
            report["parsers"][parser] += 1
            if parser == "fallback":
                report["fallback_files"].append(used_path)
        if "deep-dive" not in selected:
            report["deep_dive_missing"] += 1
            report["deep_dive_missing_files"].append({"paper_id": pid, "path": path,
                                                     "reason": "所有副本均无论文详细总结标题或标题后正文为空"})
        for kind, (content, used_path, parser) in selected.items():
            prefix = "four_part" if kind == "four-part" else "deep_dive"
            if used_path != path:
                report[prefix + "_from_other_copy"].append({"paper_id": pid, "kept": path, "used": used_path})
            note_id = write(state_conn, papers_conn, pid, kind, content,
                            model="daily-paper-reader", prompt_version="d-a240db4-backend",
                            run_id="import-d-a240db4", source=f"{used_path}; parser={parser}")
            report[prefix + ("_already" if note_id is None else "_written")] += 1
    report["written"] = report["four_part_written"] + report["deep_dive_written"]
    report["already_present"] = report["four_part_already"] + report["deep_dive_already"]
    report["problems"] = _consistency_problems(report)
    report["consistent"] = not report["problems"]
    return report


def cli(argv=None) -> int:
    parser = argparse.ArgumentParser(description="将 D 历史速览和精读导入 A 的笔记表")
    parser.add_argument("--dpr-root", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--ingest", action="store_true", help="先复用 ingest_dpr 入库，不计算向量")
    args = parser.parse_args(argv)
    if not (args.dpr_root / PAPERS_SUBDIR).is_dir():
        parser.error(f"D 论文目录不存在：{args.dpr_root / PAPERS_SUBDIR}")
    args.data_dir.mkdir(parents=True, exist_ok=True)
    with closing(connect(str(args.data_dir / "papers.db"), ensure_schema=True)) as papers_conn:
        before = papers_conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        ingest = None
        if args.ingest:
            # CLI 只打印最终一行摘要；完整入库统计写入报告。
            with redirect_stdout(io.StringIO()):
                ingest = ingest_dpr(papers_conn, dpr_root=args.dpr_root, embed=False,
                                    localize=True, local_root=args.data_dir / "papers")
        after = papers_conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        with closing(connect_state(args.data_dir / "assistant_state.db")) as state_conn:
            report = import_notes(args.dpr_root, papers_conn, state_conn)
    report.update(papers_before=before, papers_after=after, ingest=ingest)
    report_path = args.data_dir / "import_d_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8", newline="\n")
    result = "一致" if report["consistent"] else "不一致"
    print(f"D 笔记导入：{report['md_total']} 个 Markdown，去重后 {report['unique']} 篇，"
          f"论文已入库 {report['papers_present']} 篇，新增笔记 {report['written']} 条，"
          f"已存在 {report['already_present']} 条，核对{result}；报告：{report_path}")
    return 0 if report["consistent"] else 1


if __name__ == "__main__":
    raise SystemExit(cli())
