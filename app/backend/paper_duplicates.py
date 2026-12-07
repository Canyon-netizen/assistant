"""跨源重复检测（只读）：同基 arXiv id / 跨源同题。

背景（审计 .runtime/audit-collection.md §2.2，2026-10-17 实测）：
- 13 组同基 arXiv id 重复（如 2305.16291 与 2305.16291v2 各占一行）；
- 717 组 arxiv ↔ official_proceedings 同题两行；
- scripts/papers/dedupe_arxiv.py 默认 dry-run，且全仓没有「让用户看见重复」的入口。

本模块只做**检测与展示**，绝不删除/合并：
数据库以 SQLite read-only URI 打开，查询只有 SELECT，不建表、不写台账。
破坏性动作（删行/并 chunks）必须由用户明确批准后另走脚本。
"""
from __future__ import annotations

from app.backend.config import _safe_client_error

import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.backend.paper_import import _norm_title

DEFAULT_LIMIT = 200
MAX_LIMIT = 500
#: 库里的 arXiv 主键形如 2305.16291v2 / arxiv:2305.16291v2；其它来源的 id 不参与按基号分组。
_ARXIV_ID = re.compile(r"^(?:arxiv:)?(\d{4}\.\d{4,5})(?:v\d+)?$", re.IGNORECASE)


def _papers_db() -> str:
    from app.backend import library
    return library.db_path()


def _base_arxiv(pid: str) -> Optional[str]:
    m = _ARXIV_ID.match(str(pid or "").strip())
    return m.group(1) if m else None


def _paper(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "paper_id": str(row["id"]),
        "title": str(row["title"] or ""),
        "source": str(row["source"] or ""),
        "year": row["year"],
        "url": str(row["url"] or ""),
    }


def _connect_ro(path: str) -> Optional[sqlite3.Connection]:
    if not Path(path).is_file():
        return None
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=3)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        return None


def find_duplicates(db_path: Optional[str] = None, limit: int = DEFAULT_LIMIT) -> Dict[str, Any]:
    """返回重复组；不写库、不删任何行。"""
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    path = db_path or _papers_db()
    conn = _connect_ro(path)
    if conn is None:
        return {"status": "ok", "groups": [], "total_groups": 0,
                "scanned_papers": 0, "truncated": False,
                "note": "论文库还不存在或不可读；没有可检测的记录。"}
    try:
        try:
            rows = conn.execute(
                "SELECT id,title,source,year,url FROM papers").fetchall()
        except sqlite3.Error as exc:
            return {"status": "error",
                    "error": _safe_client_error(exc),
                    "groups": [], "total_groups": 0, "scanned_papers": 0,
                    "truncated": False}
    finally:
        conn.close()

    by_arxiv: Dict[str, List[Dict[str, Any]]] = {}
    by_title: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        paper = _paper(row)
        base = _base_arxiv(paper["paper_id"])
        if base:
            by_arxiv.setdefault(base, []).append(paper)
        key = _norm_title(paper["title"])
        if key:
            by_title.setdefault(key, []).append(paper)

    groups: List[Dict[str, Any]] = []
    seen_sets = set()
    for base, items in by_arxiv.items():
        if len(items) < 2:
            continue
        ids = frozenset(p["paper_id"] for p in items)
        if ids in seen_sets:
            continue
        seen_sets.add(ids)
        groups.append({"kind": "same_arxiv_base", "key": base,
                       "evidence": "同一 arXiv 基号 %s" % base,
                       "papers": sorted(items, key=lambda p: p["paper_id"])})

    for key, items in by_title.items():
        if len(items) < 2:
            continue
        sources = {p["source"] for p in items}
        if len(sources) < 2:
            # 同源同题不在这里报：它更可能是同一来源的版本记录，
            # 而本入口承诺的是**跨源**重复，混进来会让用户误以为都要处理。
            continue
        ids = frozenset(p["paper_id"] for p in items)
        if ids in seen_sets:
            continue
        seen_sets.add(ids)
        groups.append({"kind": "cross_source_title", "key": key,
                       "evidence": "跨来源同题（%s）" % " / ".join(sorted(sources)),
                       "papers": sorted(items, key=lambda p: p["paper_id"])})

    kind_order = {"same_arxiv_base": 0, "cross_source_title": 1}
    groups.sort(key=lambda g: (kind_order.get(g["kind"], 9), -len(g["papers"]),
                               g["key"]))
    total = len(groups)
    out = groups[:limit]
    return {"status": "ok", "groups": out, "total_groups": total,
            "scanned_papers": len(rows), "truncated": total > len(out),
            "note": "仅提示，不自动删除；合并/删除需人工确认后另走脚本。"}


def register_duplicate_routes(app) -> None:
    """注册跨源重复检测端点。

    必须早于 library 的贪婪详情路由：/api/papers/duplicates 晚注册会被
    /api/papers/{paper_id:path} 吞成 paper_id="duplicates"。
    """
    from fastapi import Query

    @app.get("/api/papers/duplicates")
    async def paper_duplicates(limit: int = Query(DEFAULT_LIMIT)):
        try:
            return find_duplicates(limit=limit)
        except Exception as exc:  # noqa: BLE001 —— 检测失败不 500
            return {"status": "error",
                    "error": _safe_client_error(exc),
                    "groups": [], "total_groups": 0, "scanned_papers": 0,
                    "truncated": False}
