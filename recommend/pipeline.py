"""单日推荐与补笔记；显式传数据路径，阶段结果逐步落入同一次运行。"""
from __future__ import annotations

import json
import os
import re
import time
from contextlib import closing
from datetime import date, datetime, timezone
from functools import partial
from hashlib import sha256
from pathlib import Path

from db import connect
from db.arxiv_source import base_arxiv_id
from indexer.search import PaperRetriever
from reading import deep_dive, four_part, fulltext, notes as reading_notes
from reading.llm import BudgetExceeded, Caller
from reading.prompts import PROMPT_VERSIONS

from . import rank
from .pool import get_or_build_pool
from .profiles import load_profiles
from .recall import recall
from .select import build_scored, next_carryover, select
from .state import get_run, open_state, previous_runs, start_run, update_run


TOKEN_NAMES = ("rank", "four-part", "deep-dive", "merge")


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _tick(progress, phase, current, completed=0, total=0):
    if progress is not None:
        progress(phase, current, completed, total)


def _stopped(stop_event):
    return stop_event is not None and stop_event.is_set()


def _error_text(client, error):
    text = f"{type(error).__name__}: {error}"
    key = getattr(client, "api_key", None)
    return text.replace(key, "[已隐藏]") if key else text


def token_summary(conn, run_id) -> dict:
    totals = {name: {"calls": 0, "tokens_in": 0, "tokens_out": 0, "tokens_reasoning": 0,
                     "failures": 0, "usage_estimated": 0} for name in TOKEN_NAMES}
    rows = conn.execute("SELECT name,tokens_in,tokens_out,tokens_reasoning,status,tags "
                        "FROM run_events WHERE run_id=? AND kind='llm_call'", (run_id,))
    for name, tokens_in, tokens_out, reasoning, status, tags in rows:
        if name not in totals:
            continue
        total = totals[name]
        total["calls"] += 1
        total["tokens_in"] += tokens_in or 0
        total["tokens_out"] += tokens_out or 0
        total["tokens_reasoning"] += reasoning or 0
        total["failures"] += status != "ok"
        total["usage_estimated"] += "usage_estimated" in json.loads(tags)
    return totals


def _load_papers(conn, paper_ids) -> list[dict]:
    papers = []
    for paper_id in paper_ids:
        row = conn.execute("SELECT id,title,abstract,url,meta_json FROM papers WHERE id=?",
                           (paper_id,)).fetchone()
        if row is None:
            raise ValueError(f"池内论文不存在：{paper_id}")
        meta = json.loads(row[4] or "{}")
        authors = [author[0] for author in conn.execute(
            "SELECT a.name FROM paper_authors pa JOIN authors a ON a.id=pa.author_id "
            "WHERE pa.paper_id=? ORDER BY pa.position", (paper_id,))]
        papers.append({"id": row[0], "title": row[1], "abstract": row[2] or "", "url": row[3],
                       "authors": authors, "categories": meta.get("categories", []),
                       "published": meta.get("published")})
    return papers


def _history(conn, day):
    records = previous_runs(conn, day)
    seen_ids = set()
    for record in records:
        selected = record["selection_json"]
        seen_ids.update(paper["id"] for paper in selected.get("deep_dive", []) + selected.get("quick_skim", []))
    carryover = []
    if records:
        previous = records[-1]
        carryover = next_carryover(previous["selection_json"].get("carryover_out", []),
                                  (day - date.fromisoformat(previous["day"])).days)
    return seen_ids, carryover


def _checkpoint(conn, run_id, config, caller, baseline=0, **fields):
    config["budget_used_tokens"] = baseline + caller.used_tokens
    update_run(conn, run_id, config_json=config, tokens_json=token_summary(conn, run_id), **fields)


def _rank_checkpoint(conn, run_id, config, caller, progress, result, completed, total):
    _checkpoint(conn, run_id, config, caller, scores_json=result)
    _tick(progress, "analyzing", "论文精排", completed, total)


def _existing_note(conn, run_id, paper_id, kind):
    return conn.execute("SELECT id,content FROM paper_notes WHERE paper_id=? AND kind=? "
                        "AND json_extract(provenance_json,'$.run_id')=? ORDER BY id DESC LIMIT 1",
                        (paper_id, kind, run_id)).fetchone()


def _write_notes(papers_conn, state_conn, run_id, selection, caller, config, *, data_dir,
                 deep_dive_limit, stop_event=None, progress=None, baseline=0) -> tuple[dict, str]:
    if deep_dive_limit is not None and deep_dive_limit < 0:
        raise ValueError("deep_dive_limit 不能为负数")
    deep = selection.get("deep_dive", [])
    deep_ids = {paper["id"] for paper in (deep if deep_dive_limit is None else deep[:deep_dive_limit])}
    selected = deep + selection.get("quick_skim", [])
    report = get_run(state_conn, run_id)["notes_json"]
    report.setdefault("papers", {})
    status = "ok"
    for index, paper in enumerate(selected):
        if _stopped(stop_event):
            status = "stopped"
            break
        paper_id = paper["id"]
        entry = report["papers"].setdefault(paper_id, {})
        _tick(progress, "analyzing", "生成论文笔记：" + paper["title"], index, len(selected))
        stage = "fulltext"
        try:
            brief = _existing_note(state_conn, run_id, paper_id, "four-part")
            detailed = _existing_note(state_conn, run_id, paper_id, "deep-dive")
            if brief is not None:
                entry["four-part"] = {"status": "ok", "note_id": brief[0]}
            if detailed is not None:
                entry.setdefault("deep-dive", {}).update(status="ok", note_id=detailed[0])
            needs_deep = paper_id in deep_ids and detailed is None
            if brief is None or needs_deep:
                text, source = fulltext.get_text(paper_id, dest_root=Path(data_dir) / "papers")
                entry["source"] = source
                entry["fulltext"] = {"status": "ok"}
                if brief is None:
                    stage = "four-part"
                    four = four_part.make(caller, paper, text)
                    note_id = reading_notes.write(
                        state_conn, papers_conn, paper_id, "four-part", json.dumps(four, ensure_ascii=False),
                        model=caller.client.model, prompt_version=PROMPT_VERSIONS["four-part"],
                        run_id=run_id, source=source, input=four_part.input_info(text))
                    entry["four-part"] = {"status": "ok", "note_id": note_id}
                    _checkpoint(state_conn, run_id, config, caller, baseline, notes_json=report)
                else:
                    four = json.loads(brief[1])
                if needs_deep and not _stopped(stop_event):
                    stage = "deep-dive"
                    detail = deep_dive.make(caller, paper, text, four)
                    note_id = reading_notes.write(
                        state_conn, papers_conn, paper_id, "deep-dive", detail["markdown"],
                        model=caller.client.model, prompt_version=PROMPT_VERSIONS["deep-dive"],
                        run_id=run_id, source=source,
                        input={"input_chars": detail["chars"], "input_used": detail["chars"],
                               "chunks": detail["chunks"], "merged": int(detail["merged"]),
                               "truncated": int(detail["truncated"])})
                    entry["deep-dive"] = {"status": "ok", "note_id": note_id,
                                          "truncated": detail["truncated"], "chunks": detail["chunks"]}
        except BudgetExceeded:
            entry[stage] = {"status": "budget_stopped"}
            status = "budget_stopped"
            break
        except Exception as exc:
            entry[stage] = {"status": "error", "error": _error_text(caller.client, exc)}
            status = "partial"
        finally:
            _checkpoint(state_conn, run_id, config, caller, baseline, notes_json=report)
        _tick(progress, "analyzing", "论文笔记已处理", index + 1, len(selected))
    if status != "budget_stopped" and _stopped(stop_event):
        status = "stopped"
    report["status"] = status
    _checkpoint(state_conn, run_id, config, caller, baseline, notes_json=report)
    return report, status


def _display_paper(paper, tier, profiles):
    score = paper["llm_score"]
    # 实际主键可能已有 arxiv: 前缀；展示只加一次，保留版本号。
    paper_id = paper["id"].removeprefix("arxiv:")
    version = re.search(r"v(\d+)$", paper_id)
    published = paper.get("published")
    return {"id": "arxiv:" + paper_id, "title": paper["title"],
            "url": paper.get("url") or f"https://arxiv.org/abs/{base_arxiv_id(paper_id)}",
            "authors": paper.get("authors", []), "categories": paper.get("categories", []),
            "summary": paper.get("abstract", ""), "sub": rank.direction_of(paper.get("matched_query_tag"), profiles),
            "analysis": {"note": paper.get("llm_tldr_cn", ""),
                         "relevance": "高度相关" if score >= 8 else "部分相关" if score >= 6 else "基本无关",
                         "why": paper.get("llm_evidence_cn", "")}, "score": score, "tier": tier,
            "published": published[:10] if isinstance(published, str) and published else None,
            "version": int(version.group(1)) if version else None, "reading_depth": "abstract_only"}


def _finish(conn, run_id, run_status, *, no_subscription=False):
    record = get_run(conn, run_id)
    profiles = record["config_json"].get("profiles", [])
    selection = record["selection_json"]
    papers = [_display_paper(paper, tier, profiles) for key, tier in (("deep_dive", "deep"), ("quick_skim", "quick"))
              for paper in selection.get(key, [])]
    vector = record["recall_json"].get("vector_leg", {"state": "not_run", "lanes_used": 0, "reason": "未执行召回"})
    reasons = []
    if vector["state"] != "used":
        reasons.append(f"向量腿没跑：{vector.get('reason') or '未知原因'}，只用关键词检索")
    if record.get("error"):
        reasons.append(record["error"])
    if record["scores_json"].get("failed_batches"):
        reasons.append(f"有 {len(record['scores_json']['failed_batches'])} 个精排子批失败，详情见运行记录")
    if run_status == "budget_stopped":
        reasons.append("模型预算已用完，保留已完成结果")
    elif run_status == "stopped":
        reasons.append("已停止，保留已完成结果")
    elif run_status == "partial":
        reasons.append("部分精排或笔记失败，保留已完成结果")
    status = ("no_subscription" if no_subscription else "stopped" if run_status in ("stopped", "budget_stopped")
              else "error" if run_status == "error" else "ok" if papers else "no_new")
    if no_subscription:
        reasons = ["还没有启用且带方向画像的论文订阅。"]
    elif status == "no_new":
        reasons.append("今天没有可推荐的新论文")
    partial_result = run_status in ("partial", "budget_stopped", "stopped", "error")
    result = {"status": status, "reason": "；".join(reasons),
              "how_to": "新增或恢复带方向画像的论文订阅，也可先运行画像迁移命令。" if no_subscription else "",
              "date": record["day"], "checked_at": time.time(), "scan_id": None,
              "subs": [{"name": profile["tag"], "keywords": [lane["query_en"] for lane in profile["lanes"]],
                        "categories": profile["categories"], "status": status,
                        "new_count": sum(paper["sub"] == profile["tag"] for paper in papers)} for profile in profiles],
              "papers": papers, "analysis_status": "degraded" if partial_result else "ok" if papers else "not_run",
              "partial": partial_result, "source": "arxiv", "pipeline": "recommend",
              "recommend_run_id": run_id, "vector_leg": vector}
    if record['config_json'].get('direction_versions'):
        result['direction_versions'] = record['config_json']['direction_versions']
    selection["result"] = result
    update_run(conn, run_id, status=run_status, finished_at=_utc_now(), selection_json=selection,
               tokens_json=token_summary(conn, run_id))
    return result


def run_day(day, *, data_dir, client, budget_tokens, notes=True, deep_dive_limit=None,
            pool_pages=None, refresh_pool=False, stop_event=None, progress=None, config_path=None) -> dict:
    day = date.fromisoformat(day) if isinstance(day, str) else day
    data_dir = Path(data_dir).expanduser().resolve()
    state_path = data_dir / "assistant_state.db"
    config = {"profiles": [], "model": client.model, "budget_tokens": budget_tokens,
              "notes": notes, "deep_dive_limit": deep_dive_limit, "budget_used_tokens": 0,
              "pool_pages": []}
    with closing(open_state(state_path)) as state_conn:
        run_id = start_run(state_conn, day, config)
        try:
            if deep_dive_limit is not None and deep_dive_limit < 0:
                raise ValueError("deep_dive_limit 不能为负数")
            profile_path = data_dir / "arxiv_daily.json" if config_path is None else Path(config_path).expanduser()
            from core.directions import active_profiles
            # 显式配置仍只读该文件；默认调用无方向时仍读原 data_dir。
            direction_profiles = active_profiles() if config_path is None and not os.environ.get('ARXIV_DAILY_CONFIG') else []
            profiles = ([{key: p[key] for key in ('tag','description','categories','lanes')} for p in direction_profiles]
                        if direction_profiles else load_profiles(profile_path))
            if direction_profiles:
                config['direction_versions'] = {p['project_id']: p['version'] for p in direction_profiles}
            config["profiles"] = profiles
            if not profiles:
                update_run(state_conn, run_id, config_json=config)
                return _finish(state_conn, run_id, "ok", no_subscription=True)
            if _stopped(stop_event):
                update_run(state_conn, run_id, config_json=config)
                return _finish(state_conn, run_id, "stopped")
            if pool_pages is not None:
                pool_pages = list(pool_pages)
                config["pool_pages"] = [{"path": str(path), "sha256": sha256(Path(path).read_bytes()).hexdigest()}
                                         for path in pool_pages]
            update_run(state_conn, run_id, config_json=config)
            with closing(connect(str(data_dir / "papers.db"), ensure_schema=True)) as papers_conn:
                _tick(progress, "scanning", "获取当天候选池")
                categories = sorted({category for profile in profiles for category in profile["categories"]})
                pool = get_or_build_pool(papers_conn, state_conn, day, categories,
                                         pages=pool_pages, refresh=refresh_pool)
                update_run(state_conn, run_id, pool_json=pool)
                if _stopped(stop_event):
                    return _finish(state_conn, run_id, "stopped")
                _tick(progress, "scanning", "在候选池内召回论文")
                retrieved = recall(PaperRetriever(str(data_dir / "papers.db")), profiles, pool["paper_ids"])
                update_run(state_conn, run_id, recall_json=retrieved)
                papers = _load_papers(papers_conn, retrieved["candidates"])
                caller = Caller(client, state_path, run_id, budget_tokens=budget_tokens)
                run_status = "ok"
                _tick(progress, "analyzing", "模型精排候选论文", 0, (len(papers) + 9) // 10)
                try:
                    scored = rank.score(caller, profiles, papers, stop_event=stop_event,
                                        on_batch=partial(_rank_checkpoint, state_conn, run_id, config, caller, progress))
                except BudgetExceeded as exc:
                    scored = exc.score_result
                    run_status = "budget_stopped"
                _checkpoint(state_conn, run_id, config, caller, scores_json=scored)
                if run_status != "budget_stopped" and (scored.get("stopped") or _stopped(stop_event)):
                    run_status = "stopped"
                elif run_status == "ok" and scored["failed_batches"]:
                    run_status = "partial" if scored["scores"] else "error"
                _tick(progress, "analyzing", "按方向选篇与推进结转")
                seen_ids, carryover = _history(state_conn, day)
                selection = select(build_scored(papers, scored["scores"]), carryover=carryover,
                                   seen_ids=seen_ids, tag_count=len(profiles))
                update_run(state_conn, run_id, selection_json=selection)
                if notes and run_status not in ("budget_stopped", "stopped", "error"):
                    _, note_status = _write_notes(papers_conn, state_conn, run_id, selection, caller, config,
                                                  data_dir=data_dir, deep_dive_limit=deep_dive_limit,
                                                  stop_event=stop_event, progress=progress)
                    if note_status != "ok":
                        run_status = note_status
                _tick(progress, "persisting", "保存推荐运行记录", 1, 1)
                return _finish(state_conn, run_id, run_status)
        except Exception as exc:
            update_run(state_conn, run_id, error=_error_text(client, exc))
            return _finish(state_conn, run_id, "error")


def supplement_notes(run_id, *, data_dir, client, budget_tokens, deep_dive_limit=None,
                     stop_event=None, progress=None) -> dict:
    """沿用原运行编号补缺失笔记；扣除已有用量，最终状态保留两次中更差的。"""
    data_dir = Path(data_dir).expanduser().resolve()
    state_path = data_dir / "assistant_state.db"
    with closing(open_state(state_path)) as state_conn, \
            closing(connect(str(data_dir / "papers.db"), ensure_schema=True)) as papers_conn:
        record = get_run(state_conn, run_id)
        if record is None:
            raise ValueError(f"运行不存在：{run_id}")
        original_status = record["status"]
        if original_status == "running":
            original_status = "error"
            reason = "原运行状态为 running，上次运行未正常结束；补笔记按 error 处理"
            error = record.get("error")
            update_run(state_conn, run_id, error=f"{error}；{reason}" if error else reason)
        config = record["config_json"]
        measured = token_summary(state_conn, run_id)
        baseline = max(config.get("budget_used_tokens", 0),
                       sum(item["tokens_in"] + item["tokens_out"] for item in measured.values()))
        config.update(budget_tokens=budget_tokens, deep_dive_limit=deep_dive_limit)
        caller = Caller(client, state_path, run_id, budget_tokens=max(0, budget_tokens - baseline))
        _, status = _write_notes(papers_conn, state_conn, run_id, record["selection_json"], caller, config,
                                 data_dir=data_dir, deep_dive_limit=deep_dive_limit,
                                 stop_event=stop_event, progress=progress, baseline=baseline)
        if status == "ok":
            status = "partial" if record["scores_json"].get("failed_batches") else "ok"
        # 补笔记可以继续处理已选论文，但不能把未完成的原运行升级为成功。
        severity = ("ok", "partial", "stopped", "budget_stopped", "error")
        status = max((original_status, status), key=severity.index)
        return _finish(state_conn, run_id, status)
