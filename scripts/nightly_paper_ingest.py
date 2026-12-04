#!/usr/bin/env python3
"""按活跃课题拉取 arXiv 新论文，下载全文并登记当日交付。"""
from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sys
import time
import unicodedata
from collections import defaultdict, deque
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import directions, paper_scoring, quota_knowledge
from db import arxiv_source, connect
from scripts.minimax_quota_daemon import (
    atomic_json, atomic_text, daemon_lock, markdown_text, nonnegative_int, readonly_db,
)

LOG = logging.getLogger(__name__)
STATE_FILE = "nightly_ingest_state.json"
FILLER = set(
    "with for from via and or the of in on to using based open-ended incomplete partial visual feedback "
    "evaluation description constraints reranking coarse-to-fine natural language".split()
)
GENERIC = FILLER | set(
    "model models method methods learning neural network networks data dataset benchmark system approach "
    "large vision agent agents image images text generation framework analysis multi towards study".split()
)
ANCHORS = (
    "world model", "Gaussian Splatting", "geo-localization", "inverse dynamics", "game agent",
    "point cloud", "spatial memory", "Factorio", "Blender", "procedural", "CAD", "GUI",
    "building", "urban", "3D",
)
WORDS = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
PHRASES = re.compile(
    "|".join(r"\b" + phrase.replace(" ", r"\s+") + r"\b" for phrase in ANCHORS if " " in phrase)
    + "|" + WORDS.pattern, re.IGNORECASE,
)


def _lanes(profile):
    return dict.fromkeys(lane["query_en"].strip() for lane in profile["lanes"] if lane["query_en"].strip())


def _focused_query(words, *, keep_last=False):
    while len(words) > 1 and len(" ".join(words).split()) > 4:
        words = words[1:] if keep_last else words[:-1]
    return " ".join(words)


def expand_queries_for_profile(profile) -> list[str]:
    queries = {}

    def add(query):
        queries.setdefault(query.casefold(), query)

    lanes = _lanes(profile)
    for query in lanes:
        add(query)
    for query in lanes:
        if len(query.split()) <= 4:
            continue
        core = [" ".join(word.split()) for word in PHRASES.findall(query) if word.casefold() not in FILLER]
        focused = [_focused_query(core[:3]), _focused_query(core[-3:], keep_last=True)]
        used = queries.keys() | {value.casefold() for value in focused}
        for anchor in ANCHORS:
            index = next((i for i, word in enumerate(core) if word.casefold() == anchor.casefold()), None)
            if index is None:
                continue
            for left, right in ((1, 2), (0, 3), (2, 1), (1, 1), (0, 2)):
                option = core[max(0, index - left):index + right]
                text = " ".join(option)
                if len(option) > 1 and len(text.split()) <= 4 and text.casefold() not in used:
                    focused.append(text)
                    break
            if len(focused) == 3:
                break
        for text in focused:
            if 2 <= len(text.split()) <= 4:
                add(text)
    return list(queries.values())[:8]


def score_paper_for_profile(paper, profile) -> tuple[bool, float, list[str]]:
    title = (paper.get("title") or "").casefold()
    abstract = (paper.get("abstract") or "").casefold()
    for term in profile.get("exclude", []):
        term = term.strip()
        if term and (term.casefold() in title or term.casefold() in abstract):
            return False, 0.0, [f"excluded:{term}"]
    vocabulary = {
        word for word in WORDS.findall(" ".join([*_lanes(profile), profile.get("description", "")]).casefold())
        if (len(word) >= 3 or word in {"3d", "2d", "rl"}) and word not in GENERIC
    }
    title_hits = vocabulary.intersection(WORDS.findall(title))
    abstract_only = vocabulary.intersection(WORDS.findall(abstract)) - title_hits
    count = len(title_hits) + len(abstract_only)
    passed = count >= 1 if len(vocabulary) < 3 else count >= 3 or (count >= 2 and bool(title_hits))
    recent = str(paper.get("published") or "")[:4]
    score = 2.0 * len(title_hits) + len(abstract_only)
    if recent.isdecimal() and int(recent) >= date.today().year:
        score += 0.5
    return passed, score, (sorted(title_hits) + sorted(abstract_only))[:8]


def read_ingest_state(out_dir: Path) -> dict:
    try:
        state = json.loads((out_dir / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return state if isinstance(state, dict) else {}


def _title_key(title):
    return " ".join(unicodedata.normalize("NFKC", title or "").casefold().split())


def _existing_papers(conn):
    ids, titles = set(), set()
    for paper_id, title in conn.execute("SELECT id,title FROM papers"):
        ids.add(arxiv_source.base_arxiv_id(paper_id))
        titles.add(_title_key(title))
    return ids, titles


def _rank(paper):
    return paper["score"], paper.get("published") or "", paper["arxiv_id"]


def _select(profiles, ids, titles, max_new_papers, arxiv_runner):
    projects, errors, fetched = _collect_candidates(profiles, ids, titles, max_new_papers, arxiv_runner)
    return _pick(projects, ids, titles, max_new_papers, _rank), projects, errors, fetched


def _collect_candidates(profiles, ids, titles, max_new_papers, arxiv_runner):
    if arxiv_runner is None:
        from skills.arxiv_search import run

        def runner(query, **kwargs):
            return run(query, sort_by="submittedDate", auto_zh=False, auto_zh_llm=False, **kwargs)
    else:
        runner = arxiv_runner

    projects = defaultdict(dict)
    fetched = 0
    errors = []
    queried = False
    consecutive_rate_limits = 0

    # 按课题轮询交错执行短焦点检索式，避免单个课题耗尽 arXiv 频次额度。
    per_project_queries: dict[str, deque] = defaultdict(deque)
    for profile in profiles if max_new_papers else ():
        expanded = expand_queries_for_profile(profile)
        focused = [q for q in expanded if len(q.split()) <= 4]
        long_queries = [q for q in expanded if len(q.split()) > 4]
        ordered = (focused[:3] + long_queries[:1]) if arxiv_runner is None and focused else expanded
        for query in ordered:
            per_project_queries[profile["project_id"]].append((profile, query))

    query_ring = deque(q for q in per_project_queries.values() if q)
    while query_ring:
        bucket = query_ring.popleft()
        profile, query = bucket.popleft()
        if bucket:
            query_ring.append(bucket)
        project = projects[profile["project_id"]]
        if queried and arxiv_runner is None:
            time.sleep(3.2)
        queried = True
        results = None
        for attempt in range(2 if arxiv_runner is None else 1):
            try:
                results = runner(query, categories=profile["categories"], max_results=8)
                if not isinstance(results, list):
                    raise ValueError("检索未返回论文列表")
                consecutive_rate_limits = 0
                break
            except Exception as exc:
                name = type(exc).__name__
                if arxiv_runner is None and "RateLimit" in name and attempt == 0:
                    time.sleep(12.0)
                    continue
                errors.append({"query": query, "error": name})
                if "RateLimit" in name:
                    consecutive_rate_limits += 1
                results = None
                break
        if consecutive_rate_limits >= 3 and arxiv_runner is None:
            break
        if not results:
            continue
        fetched += len(results)
        for paper in results:
            if not isinstance(paper, dict):
                continue
            base = arxiv_source.base_arxiv_id(paper.get("arxiv_id"))
            if not base or base in ids or _title_key(paper.get("title")) in titles:
                continue
            passed, score, terms = score_paper_for_profile(paper, profile)
            if not passed:
                continue
            candidate = dict(paper, score=score, terms=terms, tag=profile["tag"], matched_query=query)
            if base not in project or _rank(candidate) > _rank(project[base]):
                project[base] = candidate
    return projects, errors, fetched


def _pick(projects, ids, titles, max_new_papers, rank):
    queues = deque(deque(sorted(papers.values(), key=rank, reverse=True))
                   for papers in projects.values() if papers)
    selected = []
    while queues and len(selected) < max_new_papers:
        candidates = queues.popleft()
        while candidates:
            paper = candidates.popleft()
            base = arxiv_source.base_arxiv_id(paper["arxiv_id"])
            title = _title_key(paper.get("title"))
            if base not in ids and title not in titles:
                selected.append(paper)
                ids.add(base)
                titles.add(title)
                break
        if candidates:
            queues.append(candidates)
    return selected


def _scored_rank(paper):
    total = paper["ai_score"]["total_score"]
    return total is not None, total or 0.0, *_rank(paper)


def _scoring_profiles(profiles):
    grouped = defaultdict(list)
    for profile in profiles:
        grouped[profile["project_id"]].append(profile)
    return {
        project_id: dict(
            tag="、".join(row["tag"] for row in rows),
            description="\n".join(row["description"] for row in rows),
            lanes=[lane for row in rows for lane in row["lanes"]],
            exclude=list(dict.fromkeys(term for row in rows for term in row.get("exclude", []))),
        )
        for project_id, rows in grouped.items()
    }


def _score_and_filter(projects, profiles, rubric, threshold, max_new_papers, runner, judge_runner):
    cap = max(max_new_papers * 2, 24)
    pool = {
        project_id: dict(sorted(candidates.items(), key=lambda item: _rank(item[1]), reverse=True)[:cap])
        for project_id, candidates in projects.items()
    }
    scores, errors = paper_scoring.score_candidates_with_llm(
        pool, _scoring_profiles(profiles), rubric, runner=runner, judge_runner=judge_runner,
    )
    eligible, rejected = defaultdict(dict), []
    scored_at = datetime.now().astimezone().isoformat()
    for project_id, candidates in pool.items():
        for base, candidate in candidates.items():
            score = scores.get((project_id, base))
            if score is not None:
                ai_score = dict(score, heuristic_score=candidate["score"])
                reason = f"AI 评分低于入库门槛 {threshold:g}"
                passed = score["total_score"] >= threshold
            else:
                passed = rubric["fallback_on_llm_error"]
                reason = "LLM 评分未返回，严格门槛拦截"
                ai_score = None
                if passed:
                    ai_score = dict(
                        total_score=None, grade=None, score_source="heuristic_fallback",
                        rubric_preset=rubric["preset_id"], rubric_version=rubric["version"],
                        heuristic_score=candidate["score"], dimensions={},
                        reason="LLM 评分暂不可用，按关键词初筛降级入库", scored_at=scored_at,
                    )
            if passed:
                eligible[project_id][base] = dict(candidate, ai_score=ai_score)
            else:
                rejected.append(dict(
                    arxiv_id=candidate["arxiv_id"], title=candidate.get("title") or "",
                    project_id=project_id, ai_score=ai_score, reason=reason,
                ))
    return eligible, rejected, len(scores), errors


def _merge_ai_score(paper):
    raw = paper.get("meta_json")
    try:
        meta = raw if isinstance(raw, dict) else json.loads(raw or "{}")
    except (TypeError, ValueError, RecursionError):
        meta = {}
    paper["meta_json"] = json.dumps(
        {**(meta if isinstance(meta, dict) else {}), "ai_score": paper["ai_score"]}, ensure_ascii=False,
    )


def _attach(projects_db, papers, today):
    from app.backend.project_papers import PaperShelfStore

    now = time.time()
    with PaperShelfStore(projects_db).connection() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        changed = set()
        for paper in papers:
            terms = "、".join(paper["terms"])
            note = f"【自动拉取 {today}】方向：{paper['tag']}｜命中：{terms}"
            ai = paper.get("ai_score") or {}
            if ai.get("total_score") is not None:
                prefix = f"【自动拉取 {today}】[{ai['grade']} {ai['total_score']:.1f}分]"
                if ai.get("high_disagreement"):
                    prefix += f" ⚠️分歧Δ{ai['score_spread']:.1f}"
                note = f"{prefix} {ai.get('reason', '')}".rstrip() + f"｜方向：{paper['tag']}"
            cursor = conn.execute(
                "INSERT OR IGNORE INTO project_papers"
                "(project_id,paper_id,title_at_add,note,reading_status,state,created_at,updated_at) "
                "SELECT id,?,?,?,'unread','active',?,? FROM research_projects WHERE id=? AND status='active'",
                (paper["paper_id"], paper["title"], note, now, now, paper["project_id"]),
            )
            if cursor.rowcount:
                changed.add(paper["project_id"])
        conn.executemany("UPDATE research_projects SET revision=revision+1,updated_at=? WHERE id=?",
                         [(now, project_id) for project_id in sorted(changed)])


def _report_score(paper):
    ai = paper.get("ai_score") or {}
    total = ai.get("total_score")
    return [f"{total:.2f}" if total is not None else "—", ai.get("grade") or "—"]


def _finish_ingest(data_dir, out_dir, batch, papers):
    today = batch["last_ingest_date"]
    if papers:
        _attach(data_dir / "research_projects.db", papers, today)
    threshold = batch.get("min_ingest_score")
    rejected = batch.get("rejected_papers", [])
    scored_count = batch.get("llm_scored_count", 0)
    judges_enabled = batch.get("judges_enabled", [])
    aggregation = batch.get("aggregation")
    high_disagreement_count = len({
        paper["paper_id"] for paper in papers if (paper.get("ai_score") or {}).get("high_disagreement")
    })
    threshold_label = f"{threshold:g}" if threshold is not None else "未启用"
    report = [
        f"# 夜间 arXiv 入库 · {today}", "",
        f"- 检索方向数：{batch['profiles']}",
        f"- 候选返回数：{batch['fetched']}",
        f"- 已筛除或去重：{batch['fetched'] - batch['passing']}",
        f"- 新增论文：{len({paper['paper_id'] for paper in papers})}",
        f"- 新下载全文：{batch['downloaded']}",
        f"- AI 评分门槛：{threshold_label}",
        f"- LLM 已评分：{scored_count}",
        f"- 启用评委：{markdown_text('、'.join(judges_enabled)) or '未启用'}",
        f"- 聚合方式：{aggregation or '未启用'}",
        f"- 高分歧入库论文：{high_disagreement_count}",
        f"- 低分拦截：{sum(row.get('ai_score') is not None for row in rejected)}",
        f"- 拦截合计：{len(rejected)}", "",
    ]
    by_project = defaultdict(list)
    for paper in papers:
        by_project[paper["project_id"]].append(paper)
    for project_id, rows in by_project.items():
        report.extend([f"## {markdown_text(project_id)}", "",
                       "| arXiv ID | 日期 | 标题 | 关键词分 | AI评分 | 等级 | 评语 | 评委 | 命中 | 全文 |",
                       "|---|---|---|---:|---:|---|---|---|---|---|"])
        for paper in rows:
            ai = paper.get("ai_score") or {}
            reason = ai.get("reason", "")
            judges = f"{ai['judges_used']}/{ai['judges_requested']}" if "judges_used" in ai else "—"
            if ai.get("high_disagreement"):
                judges += f" ⚠️Δ{ai['score_spread']:.1f}"
                breakdown = " / ".join(f"{judge['label']} {judge['total_score']:g}" for judge in ai["judge_scores"])
                reason = f"{reason}（{breakdown}）" if reason else breakdown
            values = [paper["paper_id"], paper["published"], paper["title"], f"{paper['score']:.1f}",
                      *_report_score(paper), reason, judges,
                      "、".join(paper["terms"]), "有" if paper["has_fulltext"] else "无"]
            report.append("| " + " | ".join(markdown_text(value) for value in values) + " |")
        report.append("")
    if rejected:
        report.extend(["## 低分拦截清单（未写入论文库）", "",
                       "按课题记录拦截，同一篇论文仍可通过其他课题的评分门槛。", "",
                       "| arXiv ID | 标题 | AI评分 | 等级 | 拦截理由 |",
                       "|---|---|---:|---|---|"])
        for paper in rejected:
            values = [paper["arxiv_id"], paper["title"], *_report_score(paper),
                      f"{paper['project_id']} · {paper['reason']}"]
            report.append("| " + " | ".join(markdown_text(value) for value in values) + " |")
        report.append("")
    if batch["errors"]:
        report.extend(["## 检索与下载错误", ""])
        report.extend(f"- {markdown_text(json.dumps(error, ensure_ascii=False))}" for error in batch["errors"])
    report_path = f"nightly_ingests/{today}_ingest_report.md"
    atomic_text(out_dir / report_path, "\n".join(report) + "\n")
    state = dict(
        status="ok", last_ingest_date=today, window_id=batch["window_id"],
        at=datetime.now().astimezone().isoformat(), report_path=report_path, errors=batch["errors"],
        ingested_count=len({paper["paper_id"] for paper in papers}),
        fulltext_count=len({paper["paper_id"] for paper in papers if paper["has_fulltext"]}),
        ingested_papers=papers,
        rubric_preset=batch.get("rubric_preset"), min_ingest_score=batch.get("min_ingest_score"),
        judges_enabled=judges_enabled, aggregation=aggregation, high_disagreement_count=high_disagreement_count,
        llm_scored_count=scored_count, rejected_count=len(rejected), rejected_papers=rejected,
    )
    atomic_json(out_dir / STATE_FILE, state)
    sync_nightly_knowledge(data_dir, out_dir)
    return dict(state, date=today, ingested_ids=list(dict.fromkeys(paper["paper_id"] for paper in papers)))


def sync_nightly_knowledge(data_dir, out_dir):
    try:
        quota_knowledge.sync_knowledge_index(out_dir, data_dir / "quota_knowledge.db")
    except Exception:
        LOG.warning("夜间交付物的知识索引暂不可用")


def run_nightly_ingest(
    data_dir: Path, out_dir: Path, *, max_new_papers: int = 24, download_fulltext: bool = True,
    fulltext_min_interval: float = 3.0, force: bool = False, today: str | None = None,
    window_id: int | None = None, arxiv_runner=None, http_get=None,
    enable_llm_scoring: bool | None = None, llm_runner=None, min_ingest_score: float | None = None,
    judge_runner=None,
) -> dict:
    today = date.fromisoformat(today).isoformat() if today else datetime.now().astimezone().date().isoformat()
    if max_new_papers < 0:
        raise ValueError("max_new_papers 须为非负整数")
    if min_ingest_score is not None and (not 0 <= min_ingest_score <= 10 or not math.isfinite(min_ingest_score)):
        raise ValueError("min_ingest_score 须为 0 到 10 之间的有限数值")
    papers_db = data_dir / "papers.db"
    # 同一论文库的夜间任务共用锁，独立于守护进程的运行锁。
    lock_dir = data_dir / "nightly_ingest"
    pending = lock_dir / "pending.json"
    with daemon_lock(lock_dir):
        if pending.exists():
            batch = json.loads(pending.read_text(encoding="utf-8"))
            with readonly_db(papers_db) as conn:
                rows = [paper for paper in batch["papers"] if conn.execute(
                    "SELECT 1 FROM papers WHERE id=?", (paper["paper_id"],),
                ).fetchone()]
            if rows:
                _finish_ingest(data_dir, Path(batch["out_dir"]), batch, batch["previous"] + rows)
            pending.unlink()
        state = read_ingest_state(out_dir)
        same_day = state.get("last_ingest_date") == today and state.get("status") == "ok"
        if same_day and not force:
            return dict(state, status="skipped_already_done_today", date=today, ingested_ids=list(
                dict.fromkeys(p["paper_id"] for p in state.get("ingested_papers", [])),
            ))
        profiles = directions.active_profiles(data_dir / "research_projects.db")
        if not profiles:
            return dict(status="no_active_profiles", date=today, ingested_count=0, ingested_ids=[])
        ids, titles = set(), set()
        if papers_db.is_file() and max_new_papers:
            with readonly_db(papers_db) as conn:
                ids, titles = _existing_papers(conn)
        rubric = paper_scoring.load_rubric(data_dir)
        if enable_llm_scoring is None:
            enable_llm_scoring = rubric["enabled"] and arxiv_runner is None
        threshold = rubric["min_ingest_score"] if min_ingest_score is None else min_ingest_score
        rejected, scored_count = [], 0
        if enable_llm_scoring:
            projects, errors, fetched = _collect_candidates(profiles, ids, titles, max_new_papers, arxiv_runner)
            eligible, rejected, scored_count, scoring_errors = _score_and_filter(
                projects, profiles, rubric, threshold, max_new_papers, llm_runner, judge_runner,
            )
            errors.extend(scoring_errors)
            selected = _pick(eligible, ids, titles, max_new_papers, _scored_rank)
        else:
            selected, projects, errors, fetched = _select(profiles, ids, titles, max_new_papers, arxiv_runner)
            eligible = projects
        fulltexts, download = {}, {}
        if selected and download_fulltext:
            fulltexts, download = arxiv_source.fetch_fulltexts(
                selected, dest_root=data_dir / "papers", limit=len(selected),
                min_interval=fulltext_min_interval, http_get=http_get,
            )
            errors.extend(download["errors"])

        batch = dict(last_ingest_date=today, window_id=window_id, profiles=len(profiles) if max_new_papers else 0,
                     fetched=fetched, passing=len(set().union(*projects.values())),
                     errors=errors, downloaded=download.get("downloaded", 0), out_dir=str(out_dir.resolve()),
                     rubric_preset=rubric["preset_id"] if enable_llm_scoring else None,
                     min_ingest_score=threshold if enable_llm_scoring else None,
                     judges_enabled=[judge["label"] for judge in rubric["judges"] if judge["enabled"]]
                     if enable_llm_scoring else [],
                     aggregation=rubric["aggregation"] if enable_llm_scoring else None,
                     llm_scored_count=scored_count, rejected_papers=rejected)
        previous = state.get("ingested_papers", []) if same_day else []
        records = []
        if selected:
            with closing(connect(str(papers_db))) as conn, conn:
                conn.execute("PRAGMA busy_timeout=30000")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("BEGIN IMMEDIATE")
                ids, titles = _existing_papers(conn)
                selected = [paper for paper in selected
                            if arxiv_source.base_arxiv_id(paper["arxiv_id"]) not in ids
                            and _title_key(paper.get("title")) not in titles]
                for paper in selected:
                    if "ai_score" in paper:
                        _merge_ai_score(paper)
                    base = arxiv_source.base_arxiv_id(paper["arxiv_id"])
                    for project_id, matches in eligible.items():
                        if (match := matches.get(base)) and _title_key(match.get("title")) == _title_key(paper.get("title")):
                            records.append(dict(
                                paper_id=paper["arxiv_id"].strip(), project_id=project_id,
                                title=paper.get("title") or "", published=paper.get("published") or "",
                                tag=match["tag"], score=match["score"], terms=match["terms"],
                                matched_query=match["matched_query"], has_fulltext=base in fulltexts,
                                **({"ai_score": match["ai_score"]} if "ai_score" in match else {}),
                            ))
                if selected:
                    atomic_json(pending, dict(batch, papers=records, previous=previous))
                    result = arxiv_source.ingest_arxiv(conn, selected, embed=False, fulltexts=fulltexts)
                    confirmed = set(result["ids"])
                    records = [paper for paper in records if paper["paper_id"] in confirmed]
        state = _finish_ingest(data_dir, out_dir, batch, previous + records)
        pending.unlink(missing_ok=True)
        return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--max-new-papers", default=24, type=nonnegative_int)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-fulltext", action="store_true")
    parser.add_argument("--disable-llm-score", action="store_true")
    parser.add_argument("--min-score", type=float)
    args = parser.parse_args(argv)
    result = run_nightly_ingest(args.data_dir, args.out_dir, max_new_papers=args.max_new_papers,
                                force=args.force, download_fulltext=not args.no_fulltext,
                                enable_llm_scoring=False if args.disable_llm_score else None,
                                min_ingest_score=args.min_score)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
