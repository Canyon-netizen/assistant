"""工具的业务函数；依赖显式传入，不依赖 MCP 服务实例。"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from operator import itemgetter
from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError

from core.records import MemoryItem, Paper, paper_from_row
from core import directions
from core.paper_ids import parse_arxiv_id
from indexer.search import TOP_K_MAX
from mcp_server import state as state_store
from reading import group_meeting, latex_citation_audit as audit, matrix, meeting_pptx


def directions_get(project_id: str | None = None) -> dict[str, Any]:
    """沿用 active_rows 的只读、坏记录处理与方向正文校验。"""
    if project_id is not None:
        from app.backend.research_projects import identifier
        try:
            identifier(project_id)
        except ValueError as exc:
            raise ToolError(f"{exc}：请提供有效的 project_id 或省略此参数") from exc
    rows = directions.active_rows()
    return {"directions": [{key: row[key] for key in
                            ("project_id", "title", "version", "confirmed_at", "body")}
                           for row in rows if project_id is None or row["project_id"] == project_id]}


def _title_add_candidate(conn, title):
    """保留同题不同编号的歧义；不能用界面的标题合并结果自动挑一篇。"""
    from app.backend import paper_add
    candidates = paper_add.library_candidates(conn, title)
    try:
        found = paper_add.search_title(title)
        candidates.extend(paper_add.make_candidate(paper, "arxiv", conn) for paper in found["papers"])
    except LookupError:
        # 没有可靠的唯一匹配时只给候选，不尝试 Semantic Scholar 自动入库。
        pass
    exact, seen = [], set()
    for candidate in candidates:
        if paper_add._norm_title(candidate["title"]) != paper_add._norm_title(title):
            continue
        parsed = parse_arxiv_id(candidate["arxiv_id"])
        key = parsed["base"] if parsed else candidate["paper_id"]
        if key not in seen:
            exact.append(candidate)
            seen.add(key)
    return (exact[0] if len(exact) == 1 else None), candidates[:8]


def papers_add(papers_db, added_at, arxiv_id: str | None = None,
               title: str | None = None) -> dict[str, Any]:
    """先查重与配额，实际写入交给共用入库函数；时间戳由会话持有。"""
    from app.backend import paper_add
    if (arxiv_id is None) == (title is None):
        raise ToolError("arxiv_id 和 title 必须二选一：请只提供其中一个")
    if title is not None:
        title = _text(title, "title")
        if len(title) > 500:
            raise ToolError("title 最多 500 字符：请缩短标题或改用 arxiv_id")
    else:
        parsed = parse_arxiv_id(arxiv_id)
        if parsed is None:
            raise ToolError("arxiv_id 无效：请提供一个 arXiv 编号或 arXiv 网址")
        arxiv_id = parsed["normalized"]
    with paper_add.read_library(papers_db, require_existing=True) as conn:
        if title is not None:
            candidate, candidates = _title_add_candidate(conn, title)
            if candidate is None:
                return {"status": "ambiguous", "candidates": candidates,
                        "next": "请带 arXiv 号再调用一次", "untrusted_text": True}
            if candidate["in_library"]:
                duplicate = paper_add.find_existing(conn, arxiv_id=candidate["arxiv_id"], title=title)
                return dict(status="duplicate", untrusted_text=True, **duplicate)
            arxiv_id = candidate["arxiv_id"]
        else:
            duplicate = paper_add.find_existing(conn, arxiv_id=arxiv_id)
            if duplicate:
                return dict(status="duplicate", untrusted_text=True, **duplicate)
    now = time.monotonic()
    added_at[:] = [stamp for stamp in added_at if now - stamp < 3600]
    if len(added_at) >= 20:
        raise ToolError("本会话每小时最多添加 20 篇，请稍后再试")
    try:
        result = paper_add.add_arxiv_paper(arxiv_id, db_path=papers_db, require_existing=True)
    except LookupError as exc:
        raise ToolError(str(exc)) from exc
    result = dict(result)
    result["status"] = result.pop("result")
    result["untrusted_text"] = True
    if result["status"] == "added":
        added_at.append(time.monotonic())
        result["next"] = "在应用里打开该论文，确认速览和归类建议"
    return result


def _text(value, name):
    """入口字符串要有实际内容。"""
    if not isinstance(value, str) or not value.strip():
        raise ToolError(f"{name} 不能为空：请提供非空字符串")
    return value.strip()


def _page(k, cursor=0):
    """限制返回条数与偏移，拒绝把布尔值当整数。"""
    if type(k) is not int or not 1 <= k <= 50:
        raise ToolError("k 必须是 1–50 的整数：请缩小或调整返回条数")
    if type(cursor) is not int or cursor < 0:
        raise ToolError("cursor 必须是非负整数：请从 0 开始或使用 next_cursor")


def _paper(conn, paper_id) -> Paper:
    """读取论文与有序作者，复用统一记录转换。"""
    _text(paper_id, "paper_id")
    cursor = conn.execute("SELECT * FROM papers WHERE id=?", (paper_id,))
    row = cursor.fetchone()
    if row is None:
        raise ToolError(f"找不到 paper_id={paper_id}：先用 papers_search 找到 id")
    authors = [row[0] for row in conn.execute(
        "SELECT a.name FROM paper_authors pa JOIN authors a ON a.id=pa.author_id "
        "WHERE pa.paper_id=? ORDER BY pa.position,a.id", (paper_id,))]
    return paper_from_row(dict(zip([column[0] for column in cursor.description], row)), authors)


def _hit(conn, state_conn, hit, detail="concise") -> dict:
    """命中块转换为对外论文条目，保留原文且在外层标注不可信。"""
    paper_id = hit["paper_id"]
    row = conn.execute("SELECT year FROM papers WHERE id=?", (paper_id,)).fetchone()
    text = hit["text"]
    return {"paper_id": paper_id, "title": hit["title"], "year": row[0] if row else None,
            "section": hit["section"], "why": text[:200] if detail == "concise" else text,
            "score": hit["score"], "user_state": state_store.user_state_of(state_conn, [paper_id])[paper_id]}


def _scoped_search(conn, retriever, query, paper_ids, use_vector):
    if not isinstance(paper_ids, list) or not 1 <= len(paper_ids) <= 50:
        raise ToolError("paper_ids 必须包含 1–50 个论文 ID")
    requested = list(dict.fromkeys(_text(paper_id, "paper_ids") for paper_id in paper_ids))
    if any(len(paper_id) > 300 for paper_id in requested):
        raise ToolError("paper_ids 中的论文 ID 最多 300 字符")
    marks = ", ".join("?" for _ in requested)
    available = {row[0] for row in conn.execute(
        f"SELECT id FROM papers WHERE id IN ({marks})", requested)}
    eligible = [paper_id for paper_id in requested if paper_id in available]

    matches = {}
    if eligible:
        hits = retriever.retrieve(query, top_k=len(eligible), use_vector=use_vector,
                                  max_per_paper=1, paper_scope=eligible, include_bridge=True)
        for hit in hits:
            if hit["paper_id"] in available:
                matches.setdefault(hit["paper_id"], hit)
    opening = {}
    for paper_id in eligible:
        if paper_id not in matches:
            fallback = retriever.paper_overview(paper_id, top_k=1)
            if fallback and fallback[0]["paper_id"] == paper_id:
                opening[paper_id] = fallback[0]

    papers = []
    for paper_id in requested:
        if paper_id not in available:
            status = "missing"
        elif paper_id in matches:
            status = "matched"
        elif paper_id in opening:
            status = "opening_excerpt"
        else:
            status = "no_excerpt"
        papers.append({"paper_id": paper_id, "status": status})

    ranked = [dict(hit, evidence_kind="query_match") for hit in matches.values()]
    ranked.extend(dict(hit, evidence_kind="opening_excerpt") for hit in opening.values())
    return ranked, {"papers": papers}


def _paper_search_notice(conn, retriever, *, search_metadata: bool) -> dict[str, str] | None:
    """Use stable index states to explain why a search may be incomplete."""
    index = retriever.index_status()
    state = index["state"]
    if state == "ok":
        if search_metadata and index.get("meta_fts", {}).get("state") in ("missing", "stale"):
            return {
                "state": "metadata_unavailable",
                "message": "题名和摘要索引不完整。仅依靠当前结果无法确认是否有题名或摘要命中。",
            }
        return None
    if state == "empty" and conn.execute("SELECT 1 FROM papers LIMIT 1").fetchone() is None:
        return {"state": "empty_library", "message": "本机论文库还没有论文。请先导入论文再检索。"}
    if state in ("empty", "no_fts", "stale"):
        return {
            "state": "no_index",
            "message": "正文索引缺失或为空。请检查论文导入和正文索引状态，当前无法确认是否有正文命中。",
        }
    return {
        "state": "search_unavailable",
        "message": "本机论文检索暂不可用。请检查论文库和索引状态后重试。",
    }


def papers_search(conn, state_conn, retriever, query: str, k: int = 10,
                  cursor: int = 0, detail: str = "concise", *, run_id: str,
                  use_vector: bool = False, paper_ids: list[str] | None = None) -> dict[str, Any]:
    """找论文，同时记下本页检索交互日志。"""
    query = _text(query, "query")
    _page(k, cursor)
    if cursor + k > TOP_K_MAX:
        raise ToolError(f"最多只能翻到第 {TOP_K_MAX} 条：请缩小 cursor 或 k")
    if detail not in ("concise", "full"):
        raise ToolError("detail 必须是 concise 或 full：请选择摘要片段或完整命中块")
    scope = None
    if paper_ids is None:
        hits = retriever.retrieve(query, top_k=cursor + k, use_vector=use_vector,
                                  max_per_paper=1, include_bridge=True)
    else:
        hits, scope = _scoped_search(conn, retriever, query, paper_ids, use_vector)
    page_hits = hits[cursor:cursor + k]
    items = []
    for hit in page_hits:
        item = _hit(conn, state_conn, hit, detail)
        if scope is not None:
            item["evidence_kind"] = hit["evidence_kind"]
        items.append(item)
    needs_index_status = not hits if scope is None else any(
        paper["status"] in ("opening_excerpt", "no_excerpt") for paper in scope["papers"]
    )
    notice = _paper_search_notice(conn, retriever, search_metadata=scope is None) if needs_index_status else None
    with conn:
        row = conn.execute(
            "INSERT INTO retrieval_log (query,result_ids,session_id) VALUES (?,?,?)",
            (query, json.dumps([item["paper_id"] for item in items]), run_id))
    # Unscoped search only fetches through this page. Scoped search knows the complete result set.
    has_more = len(items) == k if scope is None else cursor + k < len(hits)
    result = {"items": items, "search_id": row.lastrowid,
              "next_cursor": cursor + k if has_more else None, "untrusted_text": True}
    if scope is not None:
        result["scope"] = scope
    bridge_note = next((hit["zh_bridge"] for hit in page_hits if hit.get("zh_bridge")), None)
    if bridge_note:
        result["zh_bridge"] = bridge_note
    if notice:
        result["search_status"] = notice
    # The retriever attaches the same query-level counts to every hit.
    first_hit = hits[0] if hits else {}
    dropped_refs = first_hit.get("dropped_refs", 0)
    dropped_cites = first_hit.get("dropped_cites", 0)
    if dropped_refs or dropped_cites:
        result["filtered_chunks"] = {"dropped_refs": dropped_refs, "dropped_cites": dropped_cites}
    return result


def papers_get(conn, state_conn, paper_id: str, part: str = "meta",
               cursor: int = 0, k: int = 5, section: str | None = None,
               exact_section: bool = False) -> dict[str, Any]:
    """读取论文元数据、摘要、正文块、索引全文或最新笔记。"""
    if part not in ("meta", "abstract", "chunks", "fulltext", "notes"):
        raise ToolError("part 不合法：请使用 meta、abstract、chunks、fulltext 或 notes")
    if section is not None and (part != "fulltext" or len(section) > 300):
        raise ToolError("section 仅用于 fulltext，最多 300 字符")
    if exact_section and (part != "fulltext" or not (section or "").strip()):
        raise ToolError("exact_section 需要指定 fulltext 和章节名称")
    _page(k, cursor)
    paper = _paper(conn, paper_id)
    if part == "fulltext":
        from app.backend.library import public_fulltext, read_fulltext

        full = public_fulltext(read_fulltext(conn, paper_id, section, exact_section=exact_section), paper_id)
        if not full["text"]:
            full["abstract"] = paper.abstract or ""
        return dict(full, untrusted_text=True)
    if part == "notes":
        return notes_get(conn, state_conn, paper_id)
    if part == "chunks":
        rows = conn.execute(
            "SELECT seq,section,text FROM chunks WHERE paper_id=? ORDER BY seq,id LIMIT ? OFFSET ?",
            (paper_id, k + 1, cursor)).fetchall()
        return {"paper_id": paper_id,
                "chunks": [dict(zip(("seq", "section", "text"), row)) for row in rows[:k]],
                "next_cursor": cursor + k if len(rows) > k else None, "untrusted_text": True}
    result = paper.to_dict()
    result.pop("meta")
    result.pop("abstract")
    result["user_state"] = state_store.user_state_of(state_conn, [paper_id])[paper_id]
    # 标题、作者和笔记也可能来自外部；元数据同样明确标记信任边界。
    result["untrusted_text"] = True
    if part == "abstract":
        result["abstract"] = paper.abstract
    return result


def papers_compare_matrix(
    conn: sqlite3.Connection, state_conn: sqlite3.Connection, paper_ids: list[str],
    dimensions: list[str] | None = None, title: str = "", use_llm: bool = True,
    export_format: Literal["json", "md", "latex", "csv"] = "json",
) -> dict[str, Any]:
    """比较 2 至 10 篇库内论文，保存带单元格证据的矩阵。"""
    if export_format not in ("json", "md", "latex", "csv"):
        raise ToolError("export_format 须为 json、md、latex 或 csv")
    state_path = state_conn.execute("PRAGMA database_list").fetchone()[2]
    if use_llm is True and not state_path:
        raise ToolError("模型对比须使用文件型状态库，以保存调用记录")
    try:
        result = matrix.build_matrix(
            conn, paper_ids, dimensions, title, use_llm, state_path=state_path or None,
        )
    except LookupError as exc:
        raise ToolError(str(exc)) from exc
    output = (dict(result) if export_format == "json" else {
        "matrix_id": result["matrix_id"], "format": export_format,
        "content": matrix.EXPORTERS[export_format](result),
    })
    matrix.save_matrix(state_conn, result)
    return dict(output, untrusted_text=True)



def group_meeting_packet(
    conn: sqlite3.Connection, state_conn: sqlite3.Connection,
    paper_ids: list[str] | None = None, project_id: str | None = None,
    title: str = "", limit: int = 5, use_llm: bool = True,
    export_format: Literal["json", "md", "slides"] = "json",
) -> dict[str, Any]:
    """从论文列表或当前组会候选生成并保存汇报包。"""
    if export_format not in ("json", "md", "slides"):
        raise ValueError("export_format 须为 json、md 或 slides")
    if project_id is not None:
        from app.backend.research_projects import identifier
        identifier(project_id)
    packet = group_meeting.build_packet(
        conn, state_conn, paper_ids, project_id=project_id, title=title, limit=limit, use_llm=use_llm,
    )
    if export_format == "json":
        output = packet
    else:
        render = group_meeting.render_slides_outline if export_format == "slides" else group_meeting.render_markdown
        output = dict(packet_id=packet["packet_id"], format=export_format, content=render(packet))
    group_meeting.save_packet(state_conn, packet)
    return dict(output, untrusted_text=True)


def meeting_pptx_generate(
    conn: sqlite3.Connection, state_conn: sqlite3.Connection, *,
    progress: str | dict[str, Any] | None = None, progress_path: str | None = None, **options,
) -> dict:
    """从本机组会论文生成新文件并保存可修订的计划。"""
    return dict(meeting_pptx.generate_meeting_pptx(
        conn, state_conn, progress=progress, progress_path=progress_path, **options,
    ), untrusted_text=True)


def meeting_pptx_revise(state_conn: sqlite3.Connection, **options) -> dict:
    """从已保存版本或指定本机 PPTX 生成新文件。"""
    return dict(meeting_pptx.revise_meeting_pptx(state_conn, **options), untrusted_text=True)


def latex_citation_audit(
    conn: sqlite3.Connection, state_conn: sqlite3.Connection, tex_content: str,
    bib_content: str = "", title: str = "", use_llm: bool = True,
    export_format: Literal["json", "md"] = "json",
) -> dict[str, Any]:
    """核查传入的草稿文本和 BibTeX，并保存带原文证据的报告。"""
    if export_format not in ("json", "md"):
        raise ValueError("export_format 须为 json 或 md")
    report = audit.build_audit(conn, state_conn, tex_content, bib_content, title=title, use_llm=use_llm)
    output = report if export_format == "json" else dict(
        audit_id=report["audit_id"], format="md", content=audit.render_markdown(report),
    )
    audit.save_audit(state_conn, report)
    return dict(output, untrusted_text=True)


def seed_paper_expand(conn, state_conn, **options) -> dict[str, Any]:
    from reading.seed_to_project import analyze_seed_paper

    return dict(analyze_seed_paper(conn, state_conn, **options), untrusted_text=True)


def idea_feasibility_validate(conn, state_conn, **options) -> dict[str, Any]:
    from reading.idea_validator import validate_idea

    return dict(validate_idea(conn, state_conn, **options), untrusted_text=True)


def _added_at(value) -> datetime | None:
    """兼容 SQLite 时间与 ISO 时间；无时区的库内时间按 UTC 比较。"""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def papers_recommend(conn, state_conn, retriever, topics: list[str], k: int = 10,
                     since_days: int | None = 30, *, use_vector: bool = False) -> dict[str, Any]:
    """合并多个主题的候选，过滤隐藏论文与过旧论文。"""
    if not isinstance(topics, list) or not topics:
        raise ToolError("topics 不能为空：请提供至少一个主题字符串")
    topics = list(dict.fromkeys(_text(topic, "topics 中的主题") for topic in topics))
    _page(k)
    if since_days is not None and (type(since_days) is not int or since_days < 0):
        raise ToolError("since_days 必须是非负整数或 None：请给出天数或取消日期过滤")
    cutoff = None if since_days is None else datetime.now(timezone.utc) - timedelta(days=since_days)
    merged = {}
    for topic in topics:
        hits = retriever.retrieve(topic, top_k=k, use_vector=use_vector, max_per_paper=1)
        for hit in hits:
            paper_id = hit["paper_id"]
            if paper_id in merged:
                merged[paper_id]["topics"].append(topic)
                if hit["score"] > merged[paper_id]["hit"]["score"]:
                    merged[paper_id]["hit"] = hit
            else:
                merged[paper_id] = {"hit": hit, "topics": [topic]}
    ranked = []
    for paper_id, candidate in merged.items():
        item = _hit(conn, state_conn, candidate["hit"])
        if item["user_state"]["hidden"] is not None:
            continue
        row = conn.execute("SELECT added_at FROM papers WHERE id=?", (paper_id,)).fetchone()
        added = _added_at(row[0]) if row else None
        if cutoff is not None and (added is None or added < cutoff):
            continue
        item["topics"] = candidate["topics"]
        ranked.append((item["score"], added or datetime.min.replace(tzinfo=timezone.utc), item))
    ranked.sort(key=itemgetter(0, 1), reverse=True)
    return {"items": [row[2] for row in ranked[:k]], "untrusted_text": True}


def papers_mark(conn, state_conn, paper_id: str, state: str, on: bool = True,
                rating: int | None = None, search_id: int | None = None,
                reason: str | None = None, project_id: str | None = None) -> dict[str, Any]:
    """追加论文反馈；关联检索时对 clicked 去重。"""
    _paper(conn, paper_id)
    try:
        state_store.validate_feedback(state, on, rating, reason, project_id)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if state_store.feedback_schema_version(state_conn) == 1 and (
            state not in state_store.FEEDBACK_STATES[:4] or reason is not None or project_id is not None):
        raise ToolError(state_store.FEEDBACK_MIGRATION)
    if search_id is not None:
        if type(search_id) is not int:
            raise ToolError("search_id 必须是整数：请使用 papers_search 返回的 search_id")
        # 先确认日志存在，再追加反馈，避免参数错误留下半条业务记录。
        with conn:
            row = conn.execute("SELECT clicked FROM retrieval_log WHERE id=?", (search_id,)).fetchone()
            if row is None:
                raise ToolError(f"找不到 search_id={search_id}：请使用 papers_search 返回的 search_id")
            clicked = json.loads(row[0] or "[]")
            if paper_id not in clicked:
                clicked.append(paper_id)
            conn.execute("UPDATE retrieval_log SET clicked=? WHERE id=?", (json.dumps(clicked), search_id))
    # 两个 SQLite 文件各自提交，不承诺跨库原子性。
    state_store.add_feedback(state_conn, paper_id, state, on=on, rating=rating, search_id=search_id,
                             reason=reason, project_id=project_id)
    return {"paper_id": paper_id, "user_state": state_store.user_state_of(state_conn, [paper_id])[paper_id]}


def notes_get(conn, state_conn, paper_id: str, project_id: str | None = None) -> dict[str, Any]:
    """返回每种笔记的最新版本，支持课题范围。"""
    if project_id is not None:
        from app.backend.project_paper_notes import get_notes
        from app.backend.research_projects import ProjectStorageError

        try:
            return dict(get_notes(project_id, paper_id), untrusted_text=True)
        except KeyError as exc:
            raise ToolError(str(exc.args[0])) from exc
        except (sqlite3.Error, ProjectStorageError) as exc:
            raise ToolError('课题精读笔记暂时无法读取') from exc
    _paper(conn, paper_id)
    return {"paper_id": paper_id, "notes": state_store.latest_notes(state_conn, paper_id), "untrusted_text": True}


def notes_write(conn, state_conn, paper_id: str, kind: str, content: str,
                provenance: dict | None = None) -> dict[str, Any]:
    """追加笔记，溯源键和值直接按 MemoryItem 契约校验。"""
    _paper(conn, paper_id)
    kind = _text(kind, "kind")
    if len(kind) > 40:
        raise ToolError("kind 不能超过 40 字：请缩短笔记类型名称")
    _text(content, "content")
    try:
        item = MemoryItem(id="note", scope="user", kind="fact", content=content,
                          trust="derived", created_at="", provenance={} if provenance is None else provenance)
    except ValueError as exc:
        raise ToolError(f"{exc}：请修正 provenance 后重试") from exc
    note_id = state_store.add_note(state_conn, paper_id, kind, content, item.provenance)
    return {"note_id": note_id, "paper_id": paper_id, "kind": kind}


def memory_search(state_conn, query: str, scope: str | None = None,
                  include_inactive: bool = False, k: int = 10) -> dict[str, Any]:
    """默认只查生效记忆；查询词全部命中正文才返回。"""
    query = _text(query, "query")
    _page(k)
    if scope is not None:
        try:
            MemoryItem(id="query", scope=scope, kind="fact", content=query, trust="derived", created_at="")
        except ValueError as exc:
            raise ToolError(f"{exc}：请修正 scope 后重试") from exc
    if type(include_inactive) is not bool:
        raise ToolError("include_inactive 必须是布尔值：请使用 true 或 false")
    return {"items": [item.to_dict() for item in state_store.search_memory(
        state_conn, query, scope, include_inactive, k)], "untrusted_text": True}


def memory_write(state_conn, content: str, kind: str, scope: str, trust: str = "derived",
                 provenance: dict | None = None, supersedes: str | None = None) -> dict[str, Any]:
    """新建记忆；外部来源先隔离，后续确认应创建新记录。"""
    try:
        item = MemoryItem(id=uuid.uuid4().hex, scope=scope, kind=kind, content=content, trust=trust,
                          created_at=datetime.now(timezone.utc).isoformat(),
                          provenance={} if provenance is None else provenance,
                          supersedes=supersedes, status="quarantined" if trust == "external" else "active")
    except ValueError as exc:
        raise ToolError(f"{exc}：请修正记忆字段后重试") from exc
    state_store.write_memory(state_conn, item)
    result = {"id": item.id, "status": item.status}
    if item.status == "quarantined":
        result["message"] = "外部来源的记忆先隔离，等用户确认后才生效"
    return result
