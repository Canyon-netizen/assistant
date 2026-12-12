"""找到候选、按编号添加论文；查找只读，写入只信服务端元数据。"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from fastapi import Body, HTTPException

import db
from app.backend import arxiv_pull_api
from app.backend.paper_import import _norm_title
from core.paper_ids import parse_arxiv_id
from core.pull_state import current_db_path
from db.arxiv_source import _year_of, fetch_fulltext, ingest_arxiv
from core.arxiv_lookup import fetch_by_id, search_title, semantic_candidates


@contextmanager
def read_library(path, *, require_existing=False):
    """允许初次使用时读取空库，已经绑定库文件的调用可要求其存在。"""
    path = Path(path)
    if not require_existing and not path.exists():
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        yield conn


def _existing(paper_id, title, via):
    parsed = parse_arxiv_id(paper_id)
    version = parsed["version"] if parsed else None
    return {"paper_id": paper_id, "title": title, "via": via,
            "library_version": f"v{version}" if version is not None else None}


def find_existing(conn, arxiv_id=None, title=None) -> dict | None:
    if conn is None:
        return None
    parsed = parse_arxiv_id(arxiv_id)
    rows = conn.execute("SELECT id,title FROM papers ORDER BY id").fetchall()
    if parsed:
        for paper_id, library_title in rows:
            stored = parse_arxiv_id(paper_id)
            if stored and stored["base"] == parsed["base"]:
                return _existing(paper_id, library_title, "arxiv_id")
    key = _norm_title(title)
    if key:
        # _title_index 固定读取应用默认库且会吞掉存储错误；这里按同口径
        # 在传入连接中比较，确保 MCP --papers-db 与临时库不会查错库。
        for paper_id, library_title in rows:
            if _norm_title(library_title) == key:
                return _existing(paper_id, library_title, "title")
    return None


def make_candidate(paper, source, conn) -> dict:
    parsed = parse_arxiv_id(paper.get("arxiv_id"))
    arxiv_id = parsed["normalized"] if parsed else None
    duplicate = find_existing(conn, arxiv_id=arxiv_id, title=paper.get("title"))
    published = paper.get("published")
    return {"source": source, "arxiv_id": arxiv_id, "title": paper.get("title") or "",
            "authors": (paper.get("authors") or [])[:4],
            "published": published[:10] if published else None,
            "year": paper.get("year") or _year_of(published),
            "url": paper.get("arxiv_url") or paper.get("url"),
            "in_library": duplicate is not None,
            "paper_id": duplicate["paper_id"] if duplicate else None,
            "addable": arxiv_id is not None and duplicate is None}


def library_candidates(conn, title) -> list[dict]:
    if conn is None:
        return []
    key = _norm_title(title)
    candidates = []
    for paper_id, stored_title, year, url in conn.execute(
            "SELECT id,title,year,url FROM papers ORDER BY id"):
        if not key or _norm_title(stored_title) != key:
            continue
        authors = [row[0] for row in conn.execute(
            "SELECT a.name FROM paper_authors pa JOIN authors a ON a.id=pa.author_id "
            "WHERE pa.paper_id=? ORDER BY pa.position,a.id LIMIT 4", (paper_id,))]
        parsed = parse_arxiv_id(paper_id)
        candidates.append({"source": "library", "arxiv_id": parsed["normalized"] if parsed else None,
                           "title": stored_title, "authors": authors, "published": None,
                           "year": year, "url": url, "in_library": True,
                           "paper_id": paper_id, "addable": False})
    return candidates


def resolve_candidates(conn, text) -> dict:
    notes, candidates = [], []
    parsed = parse_arxiv_id(text)
    result = {"status": "ok", "kind": "arxiv" if parsed else "title",
              "candidates": candidates, "notes": notes}
    if parsed:
        try:
            paper = fetch_by_id(parsed["normalized"])
            if paper is None:
                notes.append("arXiv 上没有这个编号")
            else:
                candidates.append(make_candidate(paper, "arxiv", conn))
        except LookupError as exc:
            notes.append(str(exc))
        return result
    candidates.extend(library_candidates(conn, text))
    try:
        found = search_title(text)
        result["query_used"] = found["query_used"]
        if found.get("query_rewritten_from") is not None:
            result["query_rewritten_from"] = found["query_rewritten_from"]
        candidates.extend(make_candidate(paper, "arxiv", conn) for paper in found["papers"])
    except LookupError as exc:
        notes.append(str(exc))
    try:
        candidates.extend(make_candidate(paper, "semantic_scholar", conn)
                          for paper in semantic_candidates(text))
    except LookupError:
        notes.append("Semantic Scholar 不可用")
    merged = {}
    for candidate in candidates:
        key = _norm_title(candidate["title"])
        if key:
            merged.setdefault(key, candidate)
    result["candidates"] = list(merged.values())[:12]
    return result


def _download_fulltext(conn, paper, paper_id, path, embed):
    """下载后沿用 ingest 切块；失败保留已经提交的摘要与论文行。"""
    try:
        downloaded = fetch_fulltext(paper["arxiv_id"], dest_root=Path(path).parent / "papers")
        if not downloaded.get("ok"):
            return "unavailable"
        text = Path(downloaded["path"]).read_text(encoding="utf-8")
        if not text.strip():
            return "unavailable"
        # 主键沿用第一次入库的实际 id；旧式编号的版本也不能另建一行。
        ingest_arxiv(conn, [dict(paper, arxiv_id=paper_id)], embed=embed, skip_existing=True,
                     fulltexts={paper_id: text})
        return "ok"
    except Exception:
        conn.rollback()
        return "unavailable"


def add_arxiv_paper(arxiv_id, *, db_path=None, fetch_fulltext=True, http_get=None,
                    require_existing=False) -> dict:
    """路由与 MCP 共用一次性写连接；显式路径用于 MCP 的 --papers-db。"""
    parsed = parse_arxiv_id(arxiv_id)
    if parsed is None:
        raise ValueError("请提供一个有效的 arXiv 编号")
    path = current_db_path() if db_path is None else db_path
    with closing(db.connect(str(path), ensure_schema=True, require_existing=require_existing)) as conn:
        duplicate = find_existing(conn, arxiv_id=parsed["normalized"])
        if duplicate:
            return dict(status="ok", result="duplicate", **duplicate)
        paper = (fetch_by_id(parsed["normalized"]) if http_get is None
                 else fetch_by_id(parsed["normalized"], http_get=http_get))
        if paper is None:
            raise LookupError("arXiv 上没有这个编号")
        embed, _, _ = arxiv_pull_api._embed_decision(None)
        # 抓取不持写锁；最终查重与 ingest 在同一写事务，避免并发请求撞库。
        conn.execute("BEGIN IMMEDIATE")
        duplicate = find_existing(conn, arxiv_id=paper["arxiv_id"], title=paper["title"])
        if duplicate:
            conn.rollback()
            return dict(status="ok", result="duplicate", **duplicate)
        report = ingest_arxiv(conn, [paper], embed=embed, skip_existing=True)
        if not report.get("ids"):
            raise sqlite3.DatabaseError("入库没有返回论文主键")
        paper_id = report["ids"][0]
        fulltext = _download_fulltext(conn, paper, paper_id, path, embed) if fetch_fulltext else "skipped"
        try:
            tags = arxiv_pull_api._auto_tag_after_ingest(conn, [paper_id]).get("state")
            if tags not in ("ok", "error", "unavailable"):
                tags = "unavailable"
        except Exception:
            conn.rollback()
            tags = "error"
        return {"status": "ok", "result": "added", "paper_id": paper_id,
                "title": paper["title"], "fulltext": fulltext, "tags": tags}


def _input_text(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 500:
        raise ValueError("input 须为 1–500 字符的文本")
    return value.strip()


def resolve(body: dict = Body(...)):
    try:
        text = _input_text(body.get("input"))
        with read_library(current_db_path()) as conn:
            return resolve_candidates(conn, text)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(503, f"论文库存储不可用：{exc}") from exc


def commit(body: dict = Body(...)):
    try:
        request_id = body.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", request_id):
            raise ValueError("request_id 须为 32 位十六进制文本")
        if body.get("source") != "arxiv":
            raise ValueError("source 须为 arxiv")
        from app.backend.paper_add_jobs import start_jobs
        result = add_arxiv_paper(body.get("arxiv_id"))
        start_jobs(result["paper_id"])
        return result
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(502, str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(503, f"论文库存储不可用：{exc}") from exc


def register_paper_add_routes(app):
    from fastapi import Depends
    from app.backend.paper_add_jobs import register_paper_add_job_routes
    from app.backend.security import require_local_origin

    guard = [Depends(require_local_origin)]
    app.add_api_route("/api/paper-add/resolve", resolve, methods=["POST"], dependencies=guard)
    app.add_api_route("/api/paper-add/commit", commit, methods=["POST"], dependencies=guard)
    register_paper_add_job_routes(app)
