"""模型精排，源自 daily-paper-reader@a240db4:src/4.llm_refine_papers.py。"""
from __future__ import annotations

import json
import re
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import partial
from typing import Any, Dict, List

from reading.llm import BudgetExceeded
from reading.prompts import SAFETY_NOTE

MAX_FILTER_RETRIES = 3


def _norm_text(value: Any) -> str:
    return str(value or "").strip()


def _unique_keep_order(items: List[str]) -> List[str]:
    seen: set[str] = set()
    output: List[str] = []
    for item in items:
        text = _norm_text(item)
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        output.append(text)
    return output


def _slug(text: str, fallback: str = "query") -> str:
    raw = str(text or "").strip().lower()
    raw = re.sub(r"[^a-z0-9]+", "-", raw)
    raw = re.sub(r"-+", "-", raw).strip("-")
    return raw or fallback


# 出处：daily-paper-reader@a240db4:src/4.llm_refine_papers.py::_normalize_query_tag。
def _normalize_query_tag(raw_tag: str, query_text: str, idx: int) -> str:
    text = str(raw_tag or "").strip()
    if text.startswith("query:"):
        base = text.split(":", 1)[1].strip()
        return f"query:{_slug(base, fallback=f'q{idx}')}"
    if text:
        return f"query:{_slug(text, fallback=f'q{idx}')}"
    return f"query:{_slug(query_text, fallback=f'q{idx}')}"


def build_requirements(profiles) -> list[dict]:
    requirements = []
    seen = set()
    for profile in profiles:
        for lane in profile["lanes"]:
            text = _norm_text(lane.get("requirement"))
            if not text or text.lower() in seen:
                continue
            seen.add(text.lower())
            requirements.append({"id": f"req-{len(requirements) + 1}", "query": text,
                                 "tag": _normalize_query_tag("query:" + profile["tag"], text, len(requirements) + 1),
                                 "kind": "direct", "direction": profile["tag"],
                                 "description_en": "Find papers relevant to this user requirement: " + text})
    for index, profile in enumerate(profiles):
        clauses = _unique_keep_order([lane["d"].get("query") or lane["d"].get("keyword") or ""
                                      for lane in profile["lanes"]])
        if len(clauses) < 2:
            continue
        tag = _norm_text(profile.get("tag") or f"profile-{index + 1}")
        focus_label = _norm_text(profile.get("description") or tag)
        query = (f"Papers central to {focus_label}, especially work that connects or combines: "
                 f"{'; '.join(clauses[:10])}.")
        if query.lower() in seen:
            continue
        seen.add(query.lower())
        slug = _slug(tag, fallback=f"profile-{index + 1}")
        requirements.append({"id": f"req-composite-{slug}", "query": query,
                             "tag": f"query:{slug}:composite", "kind": "composite", "direction": profile["tag"],
                             "description_en": f"Find papers central to the combined {focus_label} theme. "
                             f"Consider these signals together: {'; '.join(clauses[:8])}"})
    return requirements


def direction_of(tag, profiles) -> str | None:
    directions = {requirement["tag"]: requirement["direction"] for requirement in build_requirements(profiles)}
    return directions.get(tag)


def format_doc(title: str, abstract: str, max_chars: int) -> str:
    content = f"Title: {title}\nAbstract: {abstract}".strip()
    if len(content) > max_chars:
        content = content[:max_chars]
    return content


def chunk_list(items: List[Any], batch_size: int) -> List[List[Any]]:
    return [items[i : i + batch_size] for i in range(0, len(items), batch_size)]


def build_repeated_user_prompt(query: str) -> str:
    base = _norm_text(query)
    if not base:
        return ""
    return f"{base}\n\nLet me repeat that:\n{base}"


def build_filter_prompts(all_requirements, docs, retry_note=""):
    system_prompt = (
        "You are an intelligent Research Relevance Evaluator. "
        "Score papers (0-10) based purely on relevance to ANY item in user's requirement list. "
        "Prioritize conceptual/method relevance over exact term overlap. "
        "Use the rubric and return JSON only."
    )
    system_prompt += " " + SAFETY_NOTE
    req_lines = []
    for idx, req in enumerate(all_requirements, start=1):
        desc = (req.get("description_en") or req.get("query") or "").strip()
        req_tag = (req.get("tag") or "").strip()
        req_kind = (req.get("kind") or "").strip()
        if desc:
            if req_tag and req_kind:
                req_lines.append(f"{idx}. {desc} [tag={req_tag}; type={req_kind}]")
            elif req_tag:
                req_lines.append(f"{idx}. {desc} [tag={req_tag}]")
            else:
                req_lines.append(f"{idx}. {desc}")
    user_prompt = (
        "User requirements list:\n"
        f"{chr(10).join(req_lines)}\n\n"
        "SCORING RUBRIC:\n"
        "9-10: Direct Requirement Match (same problem target and same evaluation intent)\n"
        "8-9: Strong Method Match (different wording but equivalent objective/technical core)\n"
        "6-8: Methodological Bridge (transferable method/approach likely useful for requirement)\n"
        "3-4: Tangential (same broad discipline, weak link)\n"
        "0-2: Noise (irrelevant)\n\n"
        "GUARDRAILS:\n"
        "1) Beware of Polysemy: If a keyword is ambiguous, only match the sense that aligns with the user's intent.\n"
        "2) Reject Literal Matching: Do NOT score high just because the same word appears.\n"
        "3) Reward Conceptual Equivalence: If wording differs but goals/methods are equivalent, score as high relevance.\n"
        "4) Reward Enabling Methods: If a paper provides a generally applicable method/tool that directly supports requirement tasks, do not under-score it.\n"
        "5) Be strict only when mismatch is substantive (different task objective, incompatible setting, or no reusable method).\n"
        "6) Some requirements may be profile-level composite requirements built from multiple keywords. "
        "Use them when a paper is clearly central to the overall theme but does not fit a narrower requirement cleanly.\n"
        "7) Do not over-score generic LLM-for-science or infrastructure papers under a composite requirement unless they materially advance the core task.\n\n"
        "Papers:\n"
        f"{json.dumps(docs, ensure_ascii=False)}\n\n"
        "Output JSON format example:\n"
        "{\"results\": [{\"id\": \"paper_id\", \"matched_requirement_index\": 1, \"evidence_en\": \"short English phrase\", \"evidence_cn\": \"简短中文短语\", \"tldr_en\": \"one-sentence TLDR\", \"tldr_cn\": \"一句话 TLDR\", \"score\": 7}]}\n\n"
        "Requirement: You MUST return exactly one result for every input paper. "
        "The results length must match the papers length, and every input id must appear once.\n\n"
        "Output must be a single-line JSON string. "
        "Do not include line breaks inside any string fields. "
        "Avoid double quotes inside evidence text fields.\n\n"
        "Task: Evaluate papers against the WHOLE requirement list. "
        "If a paper matches any one point, it can get a high score. "
        "Set matched_requirement_index to the best-matched requirement (1-based). "
        "Use semantic interpretation, not only lexical overlap, to decide relevance and score tier. "
        "Evidence must be provided in both languages: "
        "evidence_en (English) and evidence_cn (Chinese). "
        "They should be short phrases linking the paper to the matched requirement; "
        "they do NOT need to be direct quotes. "
        "Also generate TLDR in both languages: tldr_en and tldr_cn. "
        "TLDR should be one sentence summarizing what the paper does and why it matters. "
        "Aim for 150-220 Chinese characters for tldr_cn (and the same range for motivation_cn, "
        "method_cn, result_cn, conclusion_cn), and 30-70 Chinese characters for title_zh. "
        "These length targets are guidance, not strict limits — keep the same style as a "
        "paper-page TLDR abstract (concise summary paragraph, not a bullet list). "
        "Then give a score (0-10). "
        "If unrelated, use evidence_en=\"not relevant\", evidence_cn=\"不相关\", "
        "tldr_en=\"not relevant\", tldr_cn=\"不相关\", score 0, matched_requirement_index=0. "
        "When the paper IS related, also include title_zh, motivation_cn, method_cn, "
        "result_cn, conclusion_cn — each a short paragraph in the same character range."
    )
    if retry_note:
        user_prompt += f"\n\nRetry correction note:\n{retry_note}"
    repeated_user_prompt = build_repeated_user_prompt(user_prompt)

    return system_prompt, repeated_user_prompt + "\n\nOutput must be strict JSON only, no markdown, no fences, no extra text."


def _coerce_score(value: Any) -> float:
    try:
        score = float(value)
    except Exception:
        score = 0.0
    return max(0.0, min(10.0, score))


def _coerce_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _normalize_filter_result_item(item: Dict[str, Any]) -> Dict[str, Any]:
    legacy = _norm_text(item.get("evidence"))
    evidence_en = _norm_text(item.get("evidence_en") or legacy)
    evidence_cn = _norm_text(item.get("evidence_cn") or legacy or evidence_en)
    score = _coerce_score(item.get("score"))
    tldr_en = _norm_text(item.get("tldr_en")) or ("not relevant" if score <= 0 else evidence_en)
    tldr_cn = _norm_text(item.get("tldr_cn")) or ("不相关" if score <= 0 else (evidence_cn or tldr_en))
    return {
        "id": _norm_text(item.get("id")),
        "matched_requirement_index": _coerce_int(item.get("matched_requirement_index"), 0),
        "evidence_en": evidence_en,
        "evidence_cn": evidence_cn,
        "tldr_en": tldr_en,
        "tldr_cn": tldr_cn,
        "score": score,
    }


def validate_filter_results(
    batch_docs: List[Dict[str, str]],
    results: Any,
) -> List[Dict[str, Any]]:
    expected_ids = [_norm_text(doc.get("id")) for doc in batch_docs if _norm_text(doc.get("id"))]
    if not expected_ids:
        return []
    if not isinstance(results, list):
        raise ValueError("results must be a list")

    expected_set = set(expected_ids)
    normalized_by_id: Dict[str, Dict[str, Any]] = {}
    problems: List[str] = []

    for idx, item in enumerate(results, start=1):
        if not isinstance(item, dict):
            problems.append(f"item#{idx}: not an object")
            continue
        normalized = _normalize_filter_result_item(item)
        pid = normalized["id"]
        if not pid:
            problems.append(f"item#{idx}: missing id")
            continue
        if pid not in expected_set:
            problems.append(f"item#{idx}: unexpected id={pid}")
            continue
        if pid in normalized_by_id:
            problems.append(f"item#{idx}: duplicate id={pid}")
            continue
        normalized_by_id[pid] = normalized

    missing_ids = [pid for pid in expected_ids if pid not in normalized_by_id]
    if missing_ids:
        problems.append(f"missing ids={','.join(missing_ids)}")

    if problems:
        raise ValueError("; ".join(problems))

    return [normalized_by_id[pid] for pid in expected_ids]


def build_filter_retry_note(
    batch_docs: List[Dict[str, str]],
    attempt: int,
    error: Exception | None,
) -> str:
    expected_ids = [_norm_text(doc.get("id")) for doc in batch_docs if _norm_text(doc.get("id"))]
    previous_error = _norm_text(error) or "unknown validation error"
    return (
        f"Retry attempt {attempt}. The previous output was invalid: {previous_error}. "
        f"You must return exactly {len(expected_ids)} results for these ids only: {', '.join(expected_ids)}. "
        "Every id must appear once. Do not omit ids. Do not repeat ids. "
        "Keep matched_requirement_index as an integer and score within 0-10."
    )


class FilterOutputTruncatedError(ValueError):
    """输出被 token 上限截断；立即拆批，避免原批重试仍装不下。"""


def merge_filter_result(
    merged: Dict[str, Dict[str, Any]],
    item: Dict[str, Any],
    requirement_by_index: Dict[int, Dict[str, str]],
) -> None:
    pid = _norm_text(item.get("id") or item.get("paper_id"))
    if not pid:
        return

    score = _coerce_score(item.get("score"))
    evidence_en = _norm_text(item.get("evidence_en"))
    evidence_cn = _norm_text(item.get("evidence_cn"))
    tldr_en = _norm_text(item.get("tldr_en"))
    tldr_cn = _norm_text(item.get("tldr_cn"))
    legacy = _norm_text(item.get("evidence"))
    if not evidence_en:
        evidence_en = legacy
    if not evidence_cn:
        evidence_cn = legacy or evidence_en
    if not tldr_en:
        tldr_en = "not relevant" if score <= 0 else evidence_en
    if not tldr_cn:
        tldr_cn = "不相关" if score <= 0 else (evidence_cn or tldr_en)

    matched_idx = _coerce_int(item.get("matched_requirement_index"), 0)
    matched_req = requirement_by_index.get(matched_idx) if matched_idx > 0 else None
    matched_tag = _norm_text((matched_req or {}).get("tag"))
    matched_id = _norm_text((matched_req or {}).get("id"))
    matched_query = _norm_text((matched_req or {}).get("query"))

    prev = merged.get(pid)
    if (prev is None) or (score > float(prev.get("score", 0))):
        merged[pid] = {
            "paper_id": pid,
            "score": score,
            "evidence_en": evidence_en,
            "evidence_cn": evidence_cn,
            "canonical_evidence": evidence_cn or evidence_en or legacy,
            "tldr_en": tldr_en,
            "tldr_cn": tldr_cn,
            "matched_requirement_id": matched_id,
            "matched_query_tag": matched_tag,
            "matched_query_text": matched_query,
        }


class RankStopped(RuntimeError):
    """批间停止；已完成的子批结果随异常带回。"""


def call_filter(caller, all_requirements, docs, attempt=1, retry_note="", *, stop_event=None) -> list[dict]:
    if stop_event is not None and stop_event.is_set():
        raise RankStopped("已停止精排")
    system, user = build_filter_prompts(all_requirements, docs, retry_note)
    response = caller.call("rank", system, user, max_tokens=4096, temperature=0.1)
    if response.get("truncated"):
        raise FilterOutputTruncatedError("精排输出被截断")
    text = response.get("text") or ""
    first, last = text.find("{"), text.rfind("}")
    if first < 0 or last < first:
        raise ValueError("精排回复没有 JSON 对象")
    payload = json.loads(text[first:last + 1])
    if not isinstance(payload, dict):
        raise ValueError("精排回复不是对象")
    return payload.get("results", [])


def recover_filter_results(batch_docs, runner, max_attempts=MAX_FILTER_RETRIES,
                           debug_tag="batch", *, failed_batches=None) -> list[dict]:
    """沿用 D 的三次校验、截断立即拆批；失败单篇留痕后继续兄弟批。"""
    failures = [] if failed_batches is None else failed_batches
    pending = [(batch_docs, debug_tag)] if batch_docs else []
    recovered = []
    while pending:
        docs, tag = pending.pop(0)
        last_error = None
        for attempt in range(1, max(1, max_attempts) + 1):
            retry_note = build_filter_retry_note(docs, attempt, last_error) if last_error else ""
            try:
                recovered.extend(validate_filter_results(docs, runner(docs, attempt, retry_note)))
                last_error = None
                break
            except (BudgetExceeded, RankStopped) as exc:
                exc.recovered_results = recovered
                raise
            except FilterOutputTruncatedError as exc:
                last_error = exc
                break
            except Exception as exc:
                last_error = exc
                if getattr(exc, "infra_error", False):
                    # Caller 已重试；基础设施错误与批无关，拆批只会放大请求。
                    break
        if last_error is None:
            continue
        if getattr(last_error, "infra_error", False) or len(docs) == 1:
            failures.append({"batch": tag, "paper_ids": [doc["id"] for doc in docs],
                             "attempts": attempt, "error": str(last_error)})
        else:
            middle = max(1, len(docs) // 2)
            pending[:0] = [(docs[:middle], tag + "_left"), (docs[middle:], tag + "_right")]
    return recovered


def _filter_batch(caller, requirements, batch_index, docs, stop_event) -> dict:
    failures = []
    runner = partial(call_filter, caller, requirements, stop_event=stop_event)
    try:
        items = recover_filter_results(docs, runner, debug_tag=f"batch_{batch_index:03d}",
                                        failed_batches=failures)
    except (BudgetExceeded, RankStopped) as exc:
        exc.failed_batches = failures
        raise
    return {"items": items, "failed_batches": failures}


def _score_snapshot(outcomes, requirements, stopped=False) -> dict:
    scores, failures = {}, []
    by_index = dict(enumerate(requirements, 1))
    for index in sorted(outcomes):
        outcome = outcomes[index]
        for item in outcome["items"]:
            merge_filter_result(scores, item, by_index)
        failures.extend(outcome["failed_batches"])
    return {"scores": scores, "failed_batches": failures, "requirements": requirements,
            "stopped": stopped}


def score(caller, profiles, papers, *, batch_size=10, max_chars=850, concurrency=4,
          stop_event=None, on_batch=None) -> dict:
    """最多 concurrency 批在途；回调在主线程落盘，停止后不再派发新批。"""
    if batch_size < 1 or concurrency < 1 or max_chars < 1:
        raise ValueError("batch_size、concurrency 和 max_chars 必须为正数")
    requirements = build_requirements(profiles)
    docs = [{"id": paper["id"], "content": format_doc(paper.get("title", ""),
                                                  paper.get("abstract", ""), max_chars)} for paper in papers]
    batches = chunk_list(docs, batch_size)
    outcomes, pending = {}, {}
    next_batch = 0
    budget_error = None
    stopped = False
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        while pending or next_batch < len(batches):
            stopped = stopped or (stop_event is not None and stop_event.is_set())
            while not stopped and budget_error is None and next_batch < len(batches) and len(pending) < concurrency:
                future = executor.submit(_filter_batch, caller, requirements, next_batch, batches[next_batch], stop_event)
                pending[future] = next_batch
                next_batch += 1
            if not pending:
                break
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                index = pending.pop(future)
                try:
                    outcomes[index] = future.result()
                except BudgetExceeded as exc:
                    budget_error = exc
                    outcomes[index] = {"items": getattr(exc, "recovered_results", []),
                                       "failed_batches": getattr(exc, "failed_batches", [])}
                except RankStopped as exc:
                    stopped = True
                    outcomes[index] = {"items": getattr(exc, "recovered_results", []),
                                       "failed_batches": getattr(exc, "failed_batches", [])}
                if on_batch is not None:
                    on_batch(_score_snapshot(outcomes, requirements, stopped), len(outcomes), len(batches))
    result = _score_snapshot(outcomes, requirements, stopped)
    if budget_error is not None:
        budget_error.score_result = result
        raise budget_error
    return result


