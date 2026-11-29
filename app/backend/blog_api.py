"""博客订阅状态与主动扫描 API。"""
from __future__ import annotations

import http.client
import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, closing, contextmanager
from datetime import date
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException, Query
from pydantic import BaseModel, Field

from core.blog_sources import (
    DEFAULT_BLOG_SOURCES,
    canonical_blog_url,
    fetch_blog_entries,
    ingest_blog_article,
)
from core.paths import data_path
from core.pull_state import current_db_path
from mcp_server.state import connect_state

_STATE_INIT_LOCK = Lock()
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS blog_sources (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL, category TEXT NOT NULL,
        link_pattern TEXT NOT NULL DEFAULT '', exclude_pattern TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1, is_preset INTEGER NOT NULL DEFAULT 0,
        last_scanned_at REAL, last_status TEXT NOT NULL DEFAULT '',
        last_error TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS blog_posts (
        url TEXT PRIMARY KEY, source_id TEXT NOT NULL, source_name TEXT NOT NULL,
        title TEXT NOT NULL, published TEXT NOT NULL DEFAULT '',
        summary TEXT NOT NULL DEFAULT '', authors_json TEXT NOT NULL DEFAULT '[]',
        fetched_at REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_blog_posts_recent ON blog_posts(published DESC, fetched_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_blog_posts_source ON blog_posts(source_id)",
)
_POSTS_QUERY = ("SELECT url,source_id,source_name,title,published,summary,fetched_at "
                "FROM blog_posts ORDER BY published DESC,fetched_at DESC,url LIMIT 120")
_TOKEN_RUNS = re.compile(r"(?<![a-z0-9])[a-z][a-z0-9]{2,}|[\u3400-\u4dbf\u4e00-\u9fff]+")
_STOPWORDS = frozenset("""
    about all also and any are been being but can could did does doing each for from had
    has have how into its may more most new not now one only other our out over research
    results should some than that the their them then there these they this those through
    under use using very was were what when where which who will with would you your
    以及 一个 一种 如何 我们 他们 可以 进行 通过 基于 关于 用于 相关 研究 方法 结果
""".split())

Kind = Literal["auto", "rss", "html"]


class SourceCreate(BaseModel):
    name: str
    url: str
    category: str = "ai_research"
    kind: Kind = "auto"
    enabled: bool = True
    link_pattern: str = ""
    exclude_pattern: str = ""


class SourceUpdate(BaseModel):
    name: str | None = None
    url: str | None = None
    category: str | None = None
    kind: Kind | None = None
    enabled: bool | None = None
    link_pattern: str | None = None
    exclude_pattern: str | None = None


class ScanRequest(BaseModel):
    source_id: str | None = None
    limit_per_source: int = Field(default=8, ge=1, le=20)


class IngestRequest(BaseModel):
    url: str
    source_name: str = ""
    project_id: str | None = None
    embed: bool = True


def _insert_presets(conn) -> int:
    now = time.time()
    return conn.executemany(
        "INSERT OR IGNORE INTO blog_sources "
        "(id,name,url,kind,category,link_pattern,exclude_pattern,enabled,is_preset,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,1,?)",
        [(s["id"], s["name"], canonical_blog_url(s["url"]), s["kind"], s["category"],
          s.get("link_pattern", ""), s.get("exclude_pattern", ""), int(s["enabled"]), now)
         for s in DEFAULT_BLOG_SOURCES]).rowcount


@contextmanager
def _state():
    with ExitStack() as stack:
        with _STATE_INIT_LOCK:
            conn = stack.enter_context(closing(connect_state()))
            conn.row_factory = sqlite3.Row
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='blog_posts'"
            ).fetchone():
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    for statement in _SCHEMA:
                        conn.execute(statement)
                    if not conn.execute("SELECT 1 FROM blog_sources LIMIT 1").fetchone():
                        _insert_presets(conn)
        yield conn


def _source(row) -> dict:
    result = dict(row)
    result.update(enabled=bool(row["enabled"]), is_preset=bool(row["is_preset"]))
    return result


def _sources(conn) -> list[dict]:
    return [_source(row) for row in conn.execute(
        "SELECT * FROM blog_sources ORDER BY created_at, rowid")]


def _lookup_source(conn, source_id: str) -> dict:
    row = conn.execute("SELECT * FROM blog_sources WHERE id=?", (source_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "博客源不存在")
    return _source(row)


def _library_ids(urls: list[str]) -> dict[str, str]:
    path = Path(current_db_path()).expanduser().resolve()
    if not urls or not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(papers)")}
        if not {"url", "id"} <= columns:
            return {}
        placeholders = ",".join("?" for _ in urls)
        rows = conn.execute(
            f"SELECT url,id FROM papers WHERE url IN ({placeholders}) ORDER BY id DESC", urls)
        return dict(rows)


@contextmanager
def _read_state_table(table: str):
    path = data_path("assistant_state.db")
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                              (table,)).fetchone()
        yield conn if exists else None


def _terms(*texts: str) -> set[str]:
    terms = set()
    for value in texts:
        if not isinstance(value, str):
            continue
        for run in _TOKEN_RUNS.findall(value.lower()):
            if run.isascii():
                terms.add(run)
            else:
                terms.update(run[i:i + 2] for i in range(len(run) - 1))
    return terms - _STOPWORDS


def _active_blog_topics() -> list[tuple[str, str, str, set[str]]]:
    path = data_path("research_projects.db")
    try:
        if not path.is_file():
            return []
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute("""SELECT p.id, p.title, p.objective, d.body
                FROM research_projects p LEFT JOIN project_directions d
                    ON d.project_id=p.id AND d.status='active'
                WHERE p.status='active' ORDER BY p.id""").fetchall()
    except (OSError, sqlite3.Error):
        return []

    topics = []
    for project_id, title, objective, body in rows:
        topics.append((project_id, title, "", _terms(title, objective)))
        try:
            parsed = json.loads(body) if body is not None else {}
        except (ValueError, TypeError):
            continue
        directions = parsed.get("directions") if isinstance(parsed, dict) else None
        if not isinstance(directions, list):
            continue
        for direction in directions:
            if not isinstance(direction, dict) or not isinstance(direction.get("tag"), str):
                continue
            tag = direction["tag"]
            lanes = direction.get("lanes")
            lane_text = [lane.get(key, "") for lane in lanes if isinstance(lane, dict)
                         for key in ("query", "query_en", "note")] if isinstance(lanes, list) else []
            topics.append((project_id, title, tag,
                           _terms(tag, direction.get("description", ""), *lane_text)))
    return topics


def _blog_match(post: dict, topics: list[tuple[str, str, str, set[str]]]) -> tuple[float, dict]:
    title, summary, source = (_terms(post[field]) for field in ("title", "summary", "source_name"))
    best = (0.0, False)
    match = dict(matched_project="", matched_project_id="", matched_direction="",
                 match_reason="最新科研博客动态")
    for project_id, project_title, tag, terms in topics:
        title_hits, summary_hits, source_hits = title & terms, summary & terms, source & terms
        content_hits = title_hits | summary_hits
        hits = content_hits | source_hits
        if not content_hits or (len(hits) < 2 and not any(len(term) >= 5 for term in title_hits)):
            continue
        score = 3 * len(title_hits) + 1.5 * len(summary_hits) + 0.25 * len(source_hits)
        if (score, bool(tag)) <= best:
            continue
        best = (score, bool(tag))
        top_hits = sorted(hits, key=lambda term: (term not in title_hits, term not in summary_hits, term))
        reason = f"命中课题「{project_title}」"
        if tag:
            reason += f"方向「{tag}」"
        match = dict(matched_project=project_title, matched_project_id=project_id,
                     matched_direction=tag, match_reason=f"{reason}· {', '.join(top_hits[:3])}")
    return best[0], match


def _recency_bonus(published: str, today: date) -> float:
    try:
        age = (today - date.fromisoformat(published[:10])).days
    except ValueError:
        return 0.0
    return 0.75 if age <= 30 else 0.5 if age <= 90 else 0.25


def recommend_blog_posts(limit: int = 6, *, read_only: bool = True) -> dict:
    limit = max(1, min(limit, 20))
    state = _read_state_table("blog_posts") if read_only else _state()
    with state as conn:
        posts = [dict(row) for row in conn.execute(_POSTS_QUERY)] if conn is not None else []
    if not posts:
        return dict(status="ok", items=[], reason="尚未扫描科研博客")

    topics = _active_blog_topics()
    today = date.today()
    ranked = []
    for post in posts:
        score, match = _blog_match(post, topics)
        score += _recency_bonus(post["published"], today)
        key = (bool(match["matched_direction"]), score, post["published"], post.pop("fetched_at"))
        ranked.append((key, dict(post, score=round(score, 2), **match)))
    ranked.sort(key=lambda entry: entry[0], reverse=True)
    items = [post for _, post in ranked[:limit]]
    library_ids = _library_ids([post["url"] for post in items])
    for post in items:
        paper_id = library_ids.get(post["url"])
        post.update(in_library=paper_id is not None, paper_id=str(paper_id) if paper_id is not None else None)
    return dict(status="ok", reason="", items=items)


def _blog_recommendations(limit: int = Query(default=6, ge=1, le=20)) -> dict:
    return recommend_blog_posts(limit=limit, read_only=True)


def _snapshot(conn) -> dict:
    sources = _sources(conn)
    posts = [dict(row) for row in conn.execute(
        "SELECT * FROM blog_posts ORDER BY published DESC,fetched_at DESC,url LIMIT 80")]
    library_ids = _library_ids([post["url"] for post in posts])
    for post in posts:
        paper_id = library_ids.get(post["url"])
        post.update(authors=json.loads(post.pop("authors_json")),
                    in_library=paper_id is not None, paper_id=paper_id)
    return dict(sources=sources, posts=posts)


def _validate_source(values: dict) -> dict:
    if any(value is None for value in values.values()):
        raise HTTPException(422, "博客源字段不能为 null")
    if "name" in values:
        values["name"] = values["name"].strip()
        if not values["name"]:
            raise HTTPException(422, "请输入博客源名称")
    try:
        if "url" in values:
            values["url"] = canonical_blog_url(values["url"])
        for key in ("link_pattern", "exclude_pattern"):
            if key in values:
                re.compile(values[key])
    except (ValueError, re.error, OverflowError, RecursionError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return values


def list_blog_sources():
    with _state() as conn:
        snapshot = _snapshot(conn)
    sources = snapshot["sources"]
    return dict(status="ok", **snapshot, total_sources=len(sources),
                enabled_sources=sum(source["enabled"] for source in sources))


def create_blog_source(body: SourceCreate):
    values = _validate_source(body.model_dump())
    sid = f"custom-{uuid4().hex}"
    try:
        with _state() as conn, conn:
            conn.execute("INSERT INTO blog_sources "
                         "(id,name,url,kind,category,link_pattern,exclude_pattern,enabled,created_at) "
                         "VALUES (:id,:name,:url,:kind,:category,:link_pattern,:exclude_pattern,"
                         ":enabled,:created_at)", dict(values, id=sid, created_at=time.time()))
            return dict(status="ok", source=_lookup_source(conn, sid))
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "该博客源 URL 已存在") from exc


def update_blog_source(source_id: str, body: SourceUpdate):
    values = _validate_source(body.model_dump(exclude_unset=True))
    try:
        with _state() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            _lookup_source(conn, source_id)
            if values:
                assignments = ", ".join(f"{key}=?" for key in values)
                conn.execute(f"UPDATE blog_sources SET {assignments} WHERE id=?",
                             (*values.values(), source_id))
            return dict(status="ok", source=_lookup_source(conn, source_id))
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "该博客源 URL 已存在") from exc


def delete_blog_source(source_id: str):
    with _state() as conn, conn:
        cur = conn.execute("DELETE FROM blog_sources WHERE id=?", (source_id,))
        if not cur.rowcount:
            raise HTTPException(404, "博客源不存在")
        conn.execute("DELETE FROM blog_posts WHERE source_id=?", (source_id,))
    return dict(status="ok", source_id=source_id)


def reset_blog_presets():
    with _state() as conn, conn:
        added = _insert_presets(conn)
        return dict(status="ok", added=added, sources=_sources(conn))


def _scan_one(source, limit):
    try:
        return fetch_blog_entries(source, limit=limit), True, ""
    except Exception as exc:
        error = (str(exc) or type(exc).__name__)[:500]
        return [], False, error


def _persist_scan(conn, source, entries, ok, error, started):
    now = time.time()
    fields = ("name", "url", "kind", "link_pattern", "exclude_pattern", "created_at")
    conditions = " AND ".join(f"{key}=?" for key in fields)
    # 扫描期间源可能被编辑或删除，旧请求也可能晚于新请求完成。
    cur = conn.execute(
        f"UPDATE blog_sources SET last_scanned_at=?,last_status=?,last_error=? WHERE id=? "
        f"AND {conditions} AND (last_scanned_at IS NULL OR last_scanned_at <= ?)",
        (now, "ok" if ok else "error", error, source["id"],
         *(source[key] for key in fields), started))
    if not cur.rowcount:
        return 0
    new_posts = 0
    for entry in entries:
        url = entry["url"]
        values = (source["id"], source["name"], entry["title"], entry["published"],
                  entry["summary"], json.dumps(entry["authors"], ensure_ascii=False), now, url)
        new_posts += conn.execute(
            "INSERT OR IGNORE INTO blog_posts "
            "(source_id,source_name,title,published,summary,authors_json,fetched_at,url) "
            "VALUES (?,?,?,?,?,?,?,?)", values).rowcount
        conn.execute(
            "UPDATE blog_posts SET source_id=?,source_name=?,title=?,published=?,summary=?,"
            "authors_json=?,fetched_at=? WHERE url=? AND fetched_at < ?", (*values, now))
    return new_posts


def scan_blogs(body: ScanRequest | None = None):
    body = body or ScanRequest()
    started = time.time()
    with _state() as conn:
        sources = ([_lookup_source(conn, body.source_id)] if body.source_id is not None
                   else [source for source in _sources(conn) if source["enabled"]])
    results, new_posts = [], 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_scan_one, source, body.limit_per_source): source for source in sources}
        for future in as_completed(futures):
            source = futures[future]
            entries, ok, error = future.result()
            with _state() as conn, conn:
                new_posts += _persist_scan(conn, source, entries, ok, error, started)
            results.append(dict(source_id=source["id"], name=source["name"],
                                ok=ok, count=len(entries), error=error))
    with _state() as conn:
        snapshot = _snapshot(conn)
    order = {source["id"]: i for i, source in enumerate(sources)}
    results.sort(key=lambda item: order[item["source_id"]])
    succeeded = sum(item["ok"] for item in results)
    return dict(status="ok", scanned=len(results), succeeded=succeeded,
                failed=len(results) - succeeded, new_posts=new_posts, results=results, **snapshot)


def scan_blogs_if_stale(min_interval_hours: float = 12.0, limit_per_source: int = 8) -> dict:
    with _read_state_table("blog_sources") as conn:
        if conn is None:
            return dict(status="skipped", reason="no_enabled_sources")
        scans = conn.execute("SELECT last_scanned_at FROM blog_sources WHERE enabled=1").fetchall()
    if not scans:
        return dict(status="skipped", reason="no_enabled_sources")
    cutoff = time.time() - min_interval_hours * 3600
    if all(scanned_at is not None and scanned_at >= cutoff for (scanned_at,) in scans):
        return dict(status="skipped", reason="recent")
    return scan_blogs(ScanRequest(limit_per_source=limit_per_source))


def _add_to_shelf(project_id: str, paper_id: str) -> dict:
    from app.backend.project_papers import PaperShelfStore
    from app.backend.research_projects import identifier

    store = PaperShelfStore()
    try:
        identifier(project_id)
        with store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project = store.projects.read(conn, project_id)
            receipt = store.change(project_id, dict(request_id=uuid4().hex,
                                                   revision=project["revision"],
                                                   action="add", paper_id=paper_id),
                                   connection=conn)
        return dict(status="ok", **receipt)
    except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
        return dict(status="unavailable", error=str(exc))


def ingest_blog(body: IngestRequest):
    try:
        result = ingest_blog_article(body.url, source_name=body.source_name.strip(), embed=body.embed)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (OSError, http.client.HTTPException, EOFError) as exc:
        raise HTTPException(502, f"博客抓取或保存失败：{exc}") from exc
    if body.project_id:
        result["shelf"] = _add_to_shelf(body.project_id, result["paper_id"])
    return result


def register_blog_routes(app):
    routes = (
        ("GET", "/blog-sources", list_blog_sources),
        ("GET", "/blog-recommendations", _blog_recommendations),
        ("POST", "/blog-sources", create_blog_source),
        ("PUT", "/blog-sources/{source_id}", update_blog_source),
        ("DELETE", "/blog-sources/{source_id}", delete_blog_source),
        ("POST", "/blog-sources/reset-presets", reset_blog_presets),
        ("POST", "/blog-scans", scan_blogs),
        ("POST", "/blog-ingest", ingest_blog),
    )
    for method, path, handler in routes:
        app.add_api_route("/api/proactive" + path, handler, methods=[method])
