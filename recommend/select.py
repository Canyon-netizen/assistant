"""纯函数选篇，源自 daily-paper-reader@a240db4:src/5.select_papers.py。"""
from __future__ import annotations

from functools import partial
from typing import Any, Dict, List, Tuple


MODES = {
    "standard": {
        "quick_base": 10,
        "quick_strategy": "uniform",
        "deep_unlimited": False,
        "deep_base": 5,
        "deep_strategy": "round_robin",
    },
    "extend": {
        "quick_base": 15,
        "quick_strategy": "uniform",
        "deep_unlimited": False,
        "deep_base": 10,
        "deep_strategy": "round_robin",
    },
    "spark": {
        "quick_base": 10,
        "quick_strategy": "low_bias",
        "deep_unlimited": False,
        "deep_base": 5,
        "deep_strategy": "round_robin",
    },
    # 回溯窗口（days）专用：>=8 分全量输出，全部进入速览区
    "skims": {
        "all_quick_min_score": 8.0,
    },
}

CARRYOVER_DAYS = 5
CARRYOVER_RATIO = 0.5
SOURCE_FRESH_FETCH = "fresh_fetch"
SOURCE_CARRYOVER_CACHE = "carryover_cache"
PRIORITY_DEEP_SCORE = 9.0
CARRYOVER_MIN_SCORE = 8.0
CARRYOVER_UNTAGGED = "untagged"


def parse_score(value: Any) -> float:
    try:
        return float(value)
    except Exception:
        return 0.0


def _score_order(item):
    return -float(item.get("llm_score", 0)), str(item.get("id") or "")


def _tag_order(tag_map, tag):
    return -float(tag_map[tag][0].get("llm_score", 0)), tag


def build_scored(papers, scores) -> list[dict]:
    scored = []
    for paper in papers:
        item = scores.get(paper["id"])
        if item is None:
            continue
        evidence_en = str(item.get("evidence_en") or item.get("evidence") or "").strip()
        evidence_cn = str(item.get("evidence_cn") or evidence_en).strip()
        tldr_en = str(item.get("tldr_en") or "").strip()
        tldr_cn = str(item.get("tldr_cn") or tldr_en).strip()
        tag = str(item.get("matched_query_tag") or "").strip()
        scored.append({**paper, "llm_score": parse_score(item.get("score")),
                       "llm_evidence_en": evidence_en, "llm_evidence_cn": evidence_cn,
                       "llm_evidence": evidence_cn, "canonical_evidence": evidence_cn or evidence_en,
                       "llm_tldr_en": tldr_en, "llm_tldr_cn": tldr_cn, "llm_tldr": tldr_cn,
                       "llm_tags": [tag] if tag else [], "matched_query_tag": tag,
                       "matched_query_text": str(item.get("matched_query_text") or "").strip(),
                       "matched_requirement_id": str(item.get("matched_requirement_id") or "").strip()})
    return scored


def build_candidates(
    scored_papers: List[Dict[str, Any]],
    carryover_items: List[Dict[str, Any]],
    seen_ids: set,
) -> List[Dict[str, Any]]:
    merged: Dict[str, Dict[str, Any]] = {}

    for item in carryover_items:
        pid = str(item.get("id") or item.get("paper_id") or "").strip()
        if float(item.get("llm_score", 0)) < CARRYOVER_MIN_SCORE:
            continue
        if not pid or pid in seen_ids:
            continue
        copied = dict(item)
        copied["id"] = pid
        copied["_source"] = "carryover"
        copied["selection_source"] = SOURCE_CARRYOVER_CACHE
        merged[pid] = copied

    for item in scored_papers:
        pid = str(item.get("id") or "").strip()
        if not pid or pid in seen_ids:
            continue
        copied = dict(item)
        copied["_source"] = "new"
        copied["selection_source"] = SOURCE_FRESH_FETCH
        merged[pid] = copied

    return list(merged.values())


def sort_by_score(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(items, key=_score_order)


def build_tag_map(candidates: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    tag_map: Dict[str, List[Dict[str, Any]]] = {}
    for item in candidates:
        tags = item.get("llm_tags") or []
        if not tags:
            tags = ["untagged"]
        for tag in tags:
            tag_map.setdefault(str(tag), []).append(item)

    for tag, items in tag_map.items():
        tag_map[tag] = sort_by_score(items)
    return tag_map


def round_robin_select(candidates: List[Dict[str, Any]], cap: int) -> List[Dict[str, Any]]:
    if cap <= 0:
        return []
    tag_map = build_tag_map(candidates)
    if not tag_map:
        return []

    tag_order = sorted(
        tag_map.keys(),
        key=partial(_tag_order, tag_map),
    )

    selected: List[Dict[str, Any]] = []
    selected_ids = set()
    indices = {tag: 0 for tag in tag_order}

    while len(selected) < cap:
        added = False
        for tag in tag_order:
            items = tag_map[tag]
            idx = indices[tag]
            while idx < len(items) and items[idx].get("id") in selected_ids:
                idx += 1
            if idx < len(items):
                item = items[idx]
                selected.append(item)
                selected_ids.add(item.get("id"))
                indices[tag] = idx + 1
                added = True
                if len(selected) >= cap:
                    break
            else:
                indices[tag] = idx
        if not added:
            break
    return selected


def split_layers(candidates: List[Dict[str, Any]]) -> List[Tuple[str, List[Dict[str, Any]]]]:
    results: List[Tuple[str, List[Dict[str, Any]]]] = []

    high_bucket = [p for p in candidates if float(p.get("llm_score", 0)) >= 8.0]
    if high_bucket:
        results.append(("8plus", sort_by_score(high_bucket)))

    mid_bucket = [p for p in candidates if 7.0 <= float(p.get("llm_score", 0)) < 8.0]
    results.append(("7", sort_by_score(mid_bucket)))

    low_bucket = [p for p in candidates if 6.0 <= float(p.get("llm_score", 0)) < 7.0]
    results.append(("6", sort_by_score(low_bucket)))

    return results


def allocate_uniform(layers: List[Tuple[str, List[Dict[str, Any]]]], target: int) -> Dict[str, List[Dict[str, Any]]]:
    if target <= 0:
        return {name: [] for name, _ in layers}
    num_layers = len(layers)
    base = target // num_layers if num_layers else 0
    remainder = target % num_layers if num_layers else 0

    quotas: Dict[str, int] = {}
    for idx, (name, _items) in enumerate(layers):
        quotas[name] = base + (1 if idx < remainder else 0)

    selected: Dict[str, List[Dict[str, Any]]] = {name: [] for name, _ in layers}
    remaining = target
    for name, items in layers:
        take = min(len(items), quotas[name])
        selected[name] = items[:take]
        remaining -= take

    if remaining > 0:
        for name, items in layers:
            if remaining <= 0:
                break
            extra = items[len(selected[name]) :]
            if not extra:
                continue
            take = min(len(extra), remaining)
            selected[name].extend(extra[:take])
            remaining -= take

    return selected


def allocate_low_bias(
    layers: List[Tuple[str, List[Dict[str, Any]]]],
    target: int,
    low_ratio: float = 0.7,
) -> Dict[str, List[Dict[str, Any]]]:
    if target <= 0:
        return {name: [] for name, _ in layers}

    tier_names = [name for name, _ in layers]
    quotas: Dict[str, int] = {name: 0 for name in tier_names}

    if "6" in tier_names:
        low_quota = int(round(target * low_ratio))
        quotas["6"] = low_quota
        remaining = max(target - low_quota, 0)
        others = [n for n in tier_names if n != "6"]
    else:
        remaining = target
        others = tier_names[:]

    if others:
        base = remaining // len(others)
        rem = remaining % len(others)
        for idx, name in enumerate(others):
            quotas[name] += base + (1 if idx < rem else 0)

    selected: Dict[str, List[Dict[str, Any]]] = {name: [] for name, _ in layers}
    remaining = target
    for name, items in layers:
        take = min(len(items), quotas.get(name, 0))
        selected[name] = items[:take]
        remaining -= take

    if remaining > 0:
        for name, items in layers:
            if remaining <= 0:
                break
            extra = items[len(selected[name]) :]
            if not extra:
                continue
            take = min(len(extra), remaining)
            selected[name].extend(extra[:take])
            remaining -= take

    return selected


def interleave_layers(
    selected_by_layer: Dict[str, List[Dict[str, Any]]],
    order: List[str],
) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    idx = {name: 0 for name in order}
    added = True
    while added:
        added = False
        for name in order:
            items = selected_by_layer.get(name) or []
            if idx[name] < len(items):
                result.append(items[idx[name]])
                idx[name] += 1
                added = True
    return result


def select_quick_skim(
    candidates: List[Dict[str, Any]],
    target: int,
    strategy: str,
) -> List[Dict[str, Any]]:
    layers = split_layers(candidates)
    order = [name for name, _ in layers]

    if strategy == "low_bias":
        selected_by_layer = allocate_low_bias(layers, target)
    else:
        selected_by_layer = allocate_uniform(layers, target)

    # 标记分层信息，便于消费侧识别
    marked: Dict[str, List[Dict[str, Any]]] = {}
    for name, items in selected_by_layer.items():
        marked[name] = [dict(item, quick_tier=name) for item in items]

    return interleave_layers(marked, order)[:target]


def sanitize_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    cleaned: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        copied = dict(item)
        copied.pop("_source", None)
        copied.pop("carry_days", None)
        cleaned.append(copied)
    return cleaned


def select_deep_with_carryover(
    candidates: List[Dict[str, Any]],
    cap: int,
    carryover_ratio: float,
) -> List[Dict[str, Any]]:
    if cap <= 0:
        return []
    new_items = [p for p in candidates if p.get("_source") != "carryover"]
    carry_items = [p for p in candidates if p.get("_source") == "carryover"]

    max_carry = int(cap * carryover_ratio) if carryover_ratio > 0 else 0
    cap_new = max(cap - max_carry, 0)

    selected: List[Dict[str, Any]] = []
    selected_ids = set()

    if new_items:
        pick_new = round_robin_select(new_items, min(cap_new, len(new_items)))
        selected.extend(pick_new)
        selected_ids.update(p.get("id") for p in pick_new)

    remaining = cap - len(selected)
    if remaining > 0 and carry_items:
        pick_carry = round_robin_select(carry_items, min(remaining, len(carry_items)))
        selected.extend(pick_carry)
        selected_ids.update(p.get("id") for p in pick_carry)
        remaining = cap - len(selected)

    if remaining > 0 and new_items:
        extra_new = [p for p in new_items if p.get("id") not in selected_ids]
        if extra_new:
            pick_extra = round_robin_select(extra_new, min(remaining, len(extra_new)))
            selected.extend(pick_extra)

    return selected


def build_carryover_out(
    candidates: List[Dict[str, Any]],
    recommended_ids: set,
    carryover_days: int,
) -> List[Dict[str, Any]]:
    carryover_out: List[Dict[str, Any]] = []
    for item in candidates:
        pid = str(item.get("id") or "").strip()
        if not pid or pid in recommended_ids:
            continue
        if float(item.get("llm_score", 0)) < 8.0:
            continue
        carry_days = int(item.get("carry_days") or 1)
        if carry_days > carryover_days:
            continue
        copied = dict(item)
        copied.pop("_source", None)
        copied["selection_source"] = SOURCE_CARRYOVER_CACHE
        copied["paper_id"] = copied.get("id")
        copied["carry_days"] = carry_days
        carryover_out.append(copied)
    return carryover_out


def process_mode(
    candidates: List[Dict[str, Any]],
    tag_count: int,
    mode: str,
    cfg: Dict[str, Any],
    carryover_ratio: float,
) -> Dict[str, Any]:
    if cfg.get("all_quick_min_score") is not None:
        return process_mode_all_quick_min_score(
            candidates=candidates,
            mode=mode,
            min_score=float(cfg.get("all_quick_min_score") or 0),
        )

    deep_candidates = [p for p in candidates if float(p.get("llm_score", 0)) >= 8.0]
    deep_candidates = sort_by_score(deep_candidates)

    priority_deep_candidates = [
        p
        for p in deep_candidates
        if float(p.get("llm_score", 0)) >= PRIORITY_DEEP_SCORE
    ]
    regular_deep_candidates = [
        p
        for p in deep_candidates
        if float(p.get("llm_score", 0)) < PRIORITY_DEEP_SCORE
    ]

    cap = None
    deep_selected: List[Dict[str, Any]] = []
    if cfg.get("deep_unlimited"):
        deep_selected = priority_deep_candidates + regular_deep_candidates
    else:
        deep_base = int(cfg.get("deep_base") or 0)
        cap = deep_base + tag_count

        need = max(cap - len(priority_deep_candidates), 0)
        if need == 0 or not regular_deep_candidates:
            deep_selected = priority_deep_candidates
        elif len(priority_deep_candidates) >= cap:
            deep_selected = priority_deep_candidates
        else:
            strategy = str(cfg.get("deep_strategy") or "round_robin")
            if strategy == "score":
                extra_selected = regular_deep_candidates[:need]
            else:
                extra_selected = select_deep_with_carryover(
                    regular_deep_candidates,
                    need,
                    carryover_ratio,
                )
            deep_selected = priority_deep_candidates + extra_selected

    selected_ids = {p.get("id") for p in deep_selected}
    deep_overflow = [p for p in deep_candidates if p.get("id") not in selected_ids]

    quick_candidates = [
        p
        for p in candidates
        if p.get("id") not in selected_ids and 6.0 <= float(p.get("llm_score", 0)) < 8.0
    ]
    if deep_overflow:
        quick_map = {p.get("id"): p for p in quick_candidates}
        for item in deep_overflow:
            pid = item.get("id")
            if pid not in quick_map:
                quick_candidates.append(item)

    quick_base = int(cfg.get("quick_base") or 0)
    quick_target = quick_base + tag_count
    quick_strategy = str(cfg.get("quick_strategy") or "uniform")
    quick_selected = select_quick_skim(quick_candidates, quick_target, quick_strategy)

    stats = {
        "mode": mode,
        "tag_count": tag_count,
        "deep_divecandidates": len(deep_candidates),
        "deep_cap": cap,
        "deep_selected": len(deep_selected),
        "quick_candidates": len(quick_candidates),
        "quick_skim_target": quick_target,
        "quick_selected": len(quick_selected),
    }

    return {
        "mode": mode,
        "stats": stats,
        "deep_dive": sanitize_items(deep_selected),
        "quick_skim": sanitize_items(quick_selected),
    }


def process_mode_all_quick_min_score(
    candidates: List[Dict[str, Any]],
    mode: str,
    min_score: float,
) -> Dict[str, Any]:
    """
    回溯窗口（days）场景：不再做“精读/速览配额分配”，而是将达到阈值的论文全部输出到速览区。
    """
    threshold = float(min_score)
    picked = [p for p in candidates if float(p.get("llm_score", 0)) >= threshold]
    picked = sort_by_score(picked)

    stats = {
        "mode": mode,
        "forced_all_quick": True,
        "min_score": threshold,
        "deep_divecandidates": len(picked),
        "deep_cap": None,
        "deep_selected": 0,
        "quick_candidates": len(picked),
        "quick_skim_target": None,
        "quick_selected": len(picked),
    }

    return {
        "mode": mode,
        "stats": stats,
        "deep_dive": [],
        "quick_skim": sanitize_items(picked),
    }


def select(scored, *, carryover, seen_ids, tag_count, mode="standard") -> dict:
    candidates = build_candidates(scored, carryover, set(seen_ids))
    result = process_mode(candidates, tag_count, mode, MODES[mode], CARRYOVER_RATIO)
    selected_ids = {paper["id"] for paper in result["deep_dive"] + result["quick_skim"]}
    return {"deep_dive": result["deep_dive"], "quick_skim": result["quick_skim"],
            "stats": result["stats"],
            "carryover_out": build_carryover_out(candidates, selected_ids, CARRYOVER_DAYS)}


def next_carryover(previous_carryover_out, days_between) -> list[dict]:
    # D 按方向分桶推进日期；这里每条只存一次的平列表与单桶归属效果一致。
    advanced = []
    for item in previous_carryover_out:
        days = int(item.get("carry_days") or 1) + max(0, days_between)
        if days <= CARRYOVER_DAYS:
            advanced.append({**item, "carry_days": days})
    return advanced

