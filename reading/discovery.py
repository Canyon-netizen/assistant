"""拓文与 Idea 验证共用的方向规范、证据引用和课题落库。"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from core.directions import ARXIV_CATEGORY_WHITELIST, validate_body
from core.paths import data_path
from core.pull_state import current_db_path, same_db
from db import connect
from mcp_server.state import connect_state
from reading import literature_expand as literature
from reading.evidence import _NUMBERS, extract_numbers, number_key, workflow_caller
from reading.matrix import has_model_environment, open_papers_db
from reading.literature_expand import Library, _same_paper, ingest_candidates, refresh_ingested
from skills.research.arxiv_search import _ZH_EN_TERMS, _rewrite_zh_to_en, negation_precedes

_CJK = re.compile(r"[\u3400-\u9fff]")
_QUERY = re.compile(r"[A-Za-z0-9][A-Za-z0-9 +.-]{0,119}")
_STRUCTURE_IDS = re.compile(
    r"(?<![A-Za-z0-9_])(?:[SPLMRHTBCK]\d+|[234][dD]|[vV]\d+(?:\.\d+)?)(?![A-Za-z0-9_]|\.\d)"
)
_METADATA_START = r"(?<![A-Za-z0-9_.+−-])(?<!\d,)"
_UNIT_SUFFIX = (
    r"\s*(?:(?:dB|[kMG]?Hz|[munμµ]?s|[kMGT]?B|fps|samples?|parameters?|tokens?|"
    r"[ckm]?m|px)(?![A-Za-z])|个|次|条|倍|微秒|毫秒|秒|帧)"
)
_MEASUREMENT_SUFFIX = re.compile(_UNIT_SUFFIX, re.I)
_METADATA_END = (
    r"(?![A-Za-z0-9_]|[.,]\d|\s*(?:\\?%|％|percent\b|×)|" + _UNIT_SUFFIX + r")"
)
_YEAR = r"(?:19|20)\d{2}"
_EXPLICIT_YEAR = re.compile(
    rf"[(（]\s*{_YEAR}\s*[)）]"
    rf"|{_METADATA_START}{_YEAR}\s*年"
    rf"|{_METADATA_START}{_YEAR}[-/]\d{{1,2}}(?:[-/]\d{{1,2}})?(?![-/]\d){_METADATA_END}"
    rf"|(?<![A-Za-z0-9_])(?:in|since|from|circa)\s+{_YEAR}\b(?![-/]\d){_METADATA_END}",
    re.I,
)


def clean_text(value, limit, *, required=False):
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        raise ValueError(f"文本须包含 {'1 至' if required else '至多'} {limit} 字符")
    return value.strip()


def english_query(value):
    if not isinstance(value, str):
        raise ValueError("检索式须为英文短语")
    value = " ".join(value.split())
    if (not _QUERY.fullmatch(value) or not re.search(r"[A-Za-z]", value)
            or re.search(r"\b(?:AND|OR|NOT)\b", value)):
        raise ValueError("检索式须为纯英文短语，长度最多 120 字符")
    return value


def english_queries(values, limit):
    result = []
    for value in values:
        try:
            query = english_query(value).lower()
        except ValueError:
            continue
        if query not in result:
            result.append(query)
    return result[:limit]


def translated_queries(text):
    """先走已有完整改写，长句再取命中的术语。遗漏的概念由上层明示。"""
    if not _CJK.search(text):
        return []
    translated, hits = _rewrite_zh_to_en(text)
    if translated:
        return english_queries([translated, *(_ZH_EN_TERMS[key] for key in hits)], 5)
    found = []
    for key in sorted(_ZH_EN_TERMS, key=len, reverse=True):
        for match in re.finditer(re.escape(key), text):
            if not negation_precedes(text, match.start()) and not any(
                other.start() <= match.start() and match.end() <= other.end() for other in found
            ):
                found.append(match)
    phrases = [_ZH_EN_TERMS[match.group()] for match in sorted(found, key=lambda match: match.start())]
    combined = " ".join(dict.fromkeys(phrases[:3]))
    return english_queries([combined, *phrases], 5)


def categories(values):
    return [value for value in ARXIV_CATEGORY_WHITELIST if value in values][:10]


def direction_body(direction, *, note=""):
    """额外检查推送使用的分类及英文 lane，再交给产品契约规整。"""
    if not isinstance(direction, dict):
        raise ValueError("方向须为对象")
    cats, lanes = direction.get("categories", []), direction.get("lanes")
    if not isinstance(cats, list):
        raise ValueError("方向分类须为列表")
    if not isinstance(lanes, list):
        raise ValueError("方向须包含 1 至 4 条检索式")
    normalized = []
    for lane in lanes:
        if isinstance(lane, str):
            lane = {"query_en": lane}
        if not isinstance(lane, dict) or lane.get("kind", "keyword") != "keyword":
            continue
        try:
            normalized.append(dict(query_en=english_query(lane.get("query_en") or lane.get("query")),
                                   requirement=clean_text(lane.get("requirement", ""), 500)))
        except ValueError:
            continue
        if len(normalized) == 4:
            break
    if not normalized:
        raise ValueError("方向须包含至少一条合法英文检索式")
    cats = list(dict.fromkeys(value for value in cats if value in ARXIV_CATEGORY_WHITELIST))[:10]
    return validate_body({"directions": [dict(direction, categories=cats, lanes=normalized)], "note": note})


def make_direction(tag, description, queries, *, requirement, arxiv_categories=()):
    lanes = [{"query_en": query, "requirement": requirement} for query in queries[:4]]
    return direction_body(dict(tag=tag, description=description, lanes=lanes,
                               categories=categories(arxiv_categories)))["directions"][0]


def citation(paper):
    return {key: paper.get(key) for key in ("evidence_id", "paper_id", "arxiv_id", "title", "url")}


def resolve_citations(values, evidence, *, required=True):
    if not isinstance(values, list) or (required and not values) or len(values) > 15:
        raise ValueError("证据须为有效编号列表")
    if any(not isinstance(key, str) or key not in evidence for key in values):
        raise ValueError("出现未提供的证据编号")
    return [citation(evidence[key]) for key in dict.fromkeys(values)]


def evidence_text(paper):
    return "\n".join([paper.get("title") or "", paper.get("abstract") or "",
                      *(chunk["text"] for chunk in paper.get("body_excerpts", [])[:3])])


def find_ungrounded_numbers(value, papers, *, extra_text="") -> list[str]:
    """返回未在证据或用户输入中出现的数值，保留首次出现的写法。"""
    papers = list(papers)
    # 元数据以完整标识符或年份匹配，避免把论文号的一部分当成已知测量值。
    ids = {str(paper[field]) for paper in papers for field in ("paper_id", "arxiv_id") if paper.get(field)}
    plain = value
    if ids:
        alternatives = "|".join(map(re.escape, sorted(ids, key=lambda key: (-len(key), key))))
        plain = re.sub(_METADATA_START + "(?:" + alternatives + ")" + _METADATA_END, " ", plain, flags=re.I)
    plain = _STRUCTURE_IDS.sub(" ", plain)
    sources = [*map(evidence_text, papers), extra_text]
    stated_years = {int(re.search(_YEAR, match[0])[0])
                    for source in sources for match in _EXPLICIT_YEAR.finditer(source)}
    known = {number_key(token) for source in sources
             for token in extract_numbers(_EXPLICIT_YEAR.sub(" ", source))}
    percent_shorthand = {token[:-1] for token in known if token.endswith("%")}
    years = sorted(int(year) for paper in papers if re.fullmatch(_YEAR, year := str(paper.get("year"))))

    def exempt_year(match):
        year = int(re.search(_YEAR, match[0])[0])
        return " " if year in stated_years or (years and years[0] <= year <= years[-1]) else match[0]

    plain = _EXPLICIT_YEAR.sub(exempt_year, plain)
    ungrounded = []
    for match in _NUMBERS.finditer(plain):
        token = match[0].strip()
        key = number_key(token)
        if re.fullmatch(r"[0-9]", token) or key in known:
            continue
        if key in percent_shorthand and not _MEASUREMENT_SUFFIX.match(plain, match.end()):
            continue
        ungrounded.append(token)
    return list(dict.fromkeys(ungrounded))


def grounded_text(value, limit, papers, *, extra_text=""):
    """复核事实数字，兼容结构编号及用户输入本身提供的数值。"""
    value = clean_text(value, limit, required=True)
    if find_ungrounded_numbers(value, papers, extra_text=extra_text):
        raise ValueError("事实叙述使用了引文中无法核对的数值")
    return value


class Snapshots:
    def __init__(self, table, key, summary_fields):
        self.table, self.key, self.summary_fields = table, key, summary_fields

    def _prepare(self, state):
        state.execute(f"""CREATE TABLE IF NOT EXISTS {self.table} (
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL, summary TEXT NOT NULL, report TEXT NOT NULL
        )""")

    def save(self, state, report):
        report["created_at"] = datetime.now(timezone.utc).isoformat()
        summary = {field: report[field] for field in (self.key, "created_at", *self.summary_fields)}
        with state:
            self._prepare(state)
            state.execute(f"INSERT INTO {self.table} VALUES (?,?,?,?)",
                          (report[self.key], report["created_at"], json.dumps(summary, ensure_ascii=False),
                           json.dumps(report, ensure_ascii=False, allow_nan=False)))
        return report

    def get(self, state, key):
        from app.backend.research_projects import identifier

        identifier(key)
        self._prepare(state)
        row = state.execute(f"SELECT report FROM {self.table} WHERE id=?", (key,)).fetchone()
        if row is None:
            raise LookupError("没有找到该科研发现快照")
        return json.loads(row[0])

    def list(self, state, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("历史记录数量须为 1 至 100")
        self._prepare(state)
        return [json.loads(row[0]) for row in state.execute(
            f"SELECT summary FROM {self.table} ORDER BY created_at DESC,id DESC LIMIT ?", (limit,)
        )]


@contextmanager
def databases(papers_path, state_path, *, writable_library=False):
    if same_db(str(state_path), str(papers_path)):
        raise ValueError("论文库与状态库须为不同文件")
    with ExitStack() as stack:
        conn = None
        if Path(papers_path).exists():
            conn = stack.enter_context(closing(open_papers_db(papers_path)))
        elif writable_library:
            conn = stack.enter_context(closing(connect(str(papers_path))))
        state = stack.enter_context(closing(connect_state(state_path)))
        yield conn, state


def discovery_caller(enabled, caller, state, client_factory, run_id, actor):
    if enabled and caller is None and client_factory is None and not has_model_environment():
        from app.backend.paper_matrix_api import _desktop_model

        client_factory = _desktop_model
    return workflow_caller(enabled, caller, state, client_factory, run_id, actor)


class DiscoveryCancelledError(RuntimeError):
    """科研发现任务已取消。"""


def check_cancelled(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise DiscoveryCancelledError()


def cancellable_search(cancel_event, http_get, arxiv_runner):
    """在每个公开检索请求之前检查取消信号。"""
    if cancel_event is None:
        return http_get, arxiv_runner

    def wrap(request):
        def send(*args, **kwargs):
            check_cancelled(cancel_event)
            return request(*args, **kwargs)
        return send

    return (
        wrap(http_get or literature._http_get),
        wrap(arxiv_runner or partial(literature.arxiv_search.run, timeout=8, retries=0,
                                     auto_zh=False, auto_zh_llm=False)),
    )


def add_db_flags(parser):
    parser.add_argument("--papers-db", type=Path, default=Path(current_db_path()))
    parser.add_argument("--state-db", type=Path, default=data_path("assistant_state.db"))


def _request_id(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:32]


def build_project(conn, state, *, snapshot_id, variant, direction, title, objective, candidates,
                  origin, auto_ingest_missing=False, activate_direction=False):
    """协调入库、原子保存课题与方向，并在重试时复用同一课题。"""
    from app.backend.paper_add import read_library
    from app.backend.project_directions import DirectionStore
    from app.backend.project_papers import PaperShelfStore, paper_id, record_feedback
    from app.backend.research_projects import fields

    body = direction_body(direction, note=f"科研发现快照 {snapshot_id}")
    options = fields(dict(title=title, objective=objective, stage="framing", request_id=snapshot_id), creating=True)
    pid = _request_id(snapshot_id, variant, options["title"], options["objective"], activate_direction)
    options["request_id"] = pid
    candidates = [dict(paper) for paper in candidates]
    local = Library(conn)
    ids = [paper_id(paper["paper_id"]) for paper in candidates if paper.get("paper_id")]
    titles = {paper["paper_id"]: paper["title_zh"] or paper["title"] for paper in local.get_many(ids)}
    unlinked = [paper for paper in candidates if paper.get("paper_id") not in titles]
    matches = local.matching(unlinked)
    for paper in unlinked:
        current = next((item for item in matches if _same_paper(item, paper)), None)
        paper["in_library"] = current is not None
        if current:
            key = current["paper_id"]
            paper["paper_id"] = key
            titles[key] = current["title_zh"] or current["title"]

    ingestion = ingest_candidates(conn, candidates) if auto_ingest_missing else {"added": [], "skipped": []}
    refresh_ingested(candidates, ingestion)
    imported_ids = [paper["paper_id"] for paper in ingestion["added"]]
    titles.update({paper["paper_id"]: paper["title_zh"] or paper["title"] for paper in local.get_many(imported_ids)})
    # 新库原先可能不存在。默认路径与 add_arxiv_paper 相同。
    if conn is None and imported_ids:
        with read_library(current_db_path()) as opened:
            titles = {paper["paper_id"]: paper["title_zh"] or paper["title"]
                      for paper in Library(opened).get_many(imported_ids)}
    failures = {item.get("arxiv_id"): item["reason"] for item in ingestion["skipped"]}
    added, skipped = [], []
    shelf = PaperShelfStore()
    projects = shelf.projects
    directions = DirectionStore(projects)
    with shelf.connection() as storage:
        directions._prepare(storage)
        storage.execute("BEGIN IMMEDIATE")
        project = projects.create(options, connection=storage)
        saved = {row[0]: row[1] for row in storage.execute(
            "SELECT paper_id,state FROM project_papers WHERE project_id=?", (pid,)
        )}
        for paper in candidates:
            key = paper.get("paper_id")
            if key in added:
                continue
            if key not in titles or saved.get(key) == "removed":
                reason = ("论文已从课题文献架移出" if saved.get(key) == "removed"
                          else failures.get(paper.get("arxiv_id"), "论文尚未进入当前本机库"))
                skipped.append(dict(citation(paper), reason=reason))
                continue
            if key not in saved:
                receipt = shelf.change(pid, dict(request_id=_request_id(pid, key), revision=project["revision"],
                                                 action="add", paper_id=key), connection=storage,
                                       identity_lookup=lambda keys: titles, feedback_writer=lambda *args: None)
                project["revision"] = receipt["project_revision"]
            added.append(key)
        version = directions.create_draft(pid, body, source=origin, request_id=_request_id(pid, "direction"),
                                          connection=storage)
        if activate_direction and version["status"] == "draft":
            version = directions.confirm(pid, version["version"], project["revision"], connection=storage)
        project = dict(projects.read(storage, pid), replayed=project["replayed"])
    warnings = []
    if added:
        try:
            with state:
                state.execute("BEGIN IMMEDIATE")
                for key in added:
                    if record_feedback(state, key, pid, "project") == "skipped_old_schema":
                        warnings = ["当前反馈表尚未升级，文献架已保存。"]
        except (sqlite3.Error, ValueError, RuntimeError) as exc:
            warnings.append(f"课题和文献架已保存，反馈同步失败：{exc}")
    return dict(project=project, added_papers=added, skipped_papers=skipped,
                direction_status=version["status"], direction_version=version["version"], warnings=warnings)


def enrich_body(conn, papers):
    """只抽取本机现有正文块，保留原章节和主键供核对。"""
    if conn is None:
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(chunks)")}
    if not {"id", "paper_id", "section", "text", "seq"} <= columns:
        return
    for paper in papers:
        if not paper.get("paper_id"):
            continue
        chunks = conn.execute(
            "SELECT id,section,text FROM chunks WHERE paper_id=? "
            "AND length(trim(text)) >= 100 "
            "AND (lower(ltrim(coalesce(section,''), '# ')) NOT LIKE 'abstract%') "
            "AND (lower(ltrim(coalesce(section,''), '# ')) NOT LIKE 'reference%') "
            "ORDER BY CASE WHEN lower(section) LIKE '%method%' OR lower(section) LIKE '%experiment%' "
            "OR lower(section) LIKE '%limitation%' OR lower(section) LIKE '%result%' THEN 0 ELSE 1 END, seq,id LIMIT 4",
            (paper["paper_id"],),
        )
        excerpts = [dict(chunk_id=row[0], section=row[1] or "", text=row[2][:900])
                    for row in chunks if " ".join(row[2][:900].split()) not in " ".join((paper.get("abstract") or "").split())]
        if excerpts:
            paper["body_excerpts"] = excerpts


def evidence_payload(papers, *, body_limit=2):
    return [{**citation(paper), "abstract": (paper.get("abstract") or "")[:1800], "year": paper.get("year"),
             "relation": paper.get("relation"), "body_excerpts": paper.get("body_excerpts", [])[:body_limit]}
            for paper in papers]


def project_papers(conn, project_id, warnings):
    """读取课题在架论文，并保留本机库身份及读取范围。"""
    from app.backend.project_papers import PaperShelfStore

    shelf = PaperShelfStore().list(project_id)
    keys = [item["paper_id"] for item in shelf["items"] if item["state"] == "active"]
    try:
        by_id = {paper["paper_id"]: paper for paper in Library(conn).get_many(keys)}
    except sqlite3.Error:
        warnings.append("课题文献架：无法读取本机论文。")
        return []
    if len(by_id) < len(keys):
        warnings.append(f"课题文献架：{len(keys) - len(by_id)} 篇在架论文未能从本机库读取。")
    return [dict(by_id[key], sources=["project_shelf", *by_id[key]["sources"]]) for key in keys if key in by_id]
