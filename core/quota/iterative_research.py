"""有状态科研方向多轮迭代深思、跨域机制借鉴与前沿热点迁移引擎。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from core.io_utils import atomic_json_write, atomic_text_write, read_json_object
from core.quota.schedule import DEFAULT_CHARTER_STATE_FILE

ITERATIVE_RESEARCH_TRACK = "iterative_research"
TRENDING_RADAR_TRACK = "trending_radar"
ITERATIVE_SUBDIR = "iterative_directions"
DIRECTIONS_FILE = "directions.json"
RADAR_FILE = "trending_radar.json"
DASHBOARD_FILE = "DIRECTIONS_DASHBOARD.md"
ACTIVE_STATUSES = {"exploring", "deepening", "redteamed"}
VALID_STATUSES = {"exploring", "deepening", "redteamed", "ready_for_experiment", "paused", "dropped"}
RADAR_REFRESH_SECONDS = 24 * 3600
MAX_ACTIVE_DIRECTIONS = 20
MIN_ACTIVE_DIRECTIONS = 14
MAX_ROUNDS_PER_DIRECTION = 10

DEFAULT_TRENDING_CONCEPTS: tuple[str, ...] = (
    "Test-Time Scaling / 推理时搜索",
    "RLVR 可验证奖励强化学习",
    "4DGS / 生成式世界模型",
    "Agentic Memory & Skills",
    "Self-Evolving Verifiers & 形式化契约",
    "Test-Time Training (TTT) / 循环计算",
    "MCP & Tool-Use 编排生态",
)

ITERATIVE_STAGES: tuple[tuple[str, str, str, str], ...] = (
    (
        "keypoint_synthesis",
        "关键点深挖与文献对账",
        "deep_paper_read",
        "聚焦本方向核心研究问题与已有工作，梳理关键技术瓶颈、已有 SOTA 边界与形式化空白。"
        "结合[前序迭代思考沉淀]与本批主域论文原文，明确指出哪些假设已被证实、哪些仍是空白。",
    ),
    (
        "cross_domain_transfer",
        "跨领域机制借鉴（看别的领域）",
        "hypothesis_ideation",
        "本批材料刻意选自非主域的跨领域前沿论文（如形式化验证、RLVR、游戏长程规划、表征操控、评测校准等）。"
        "请分析这些领域如何解决结构相似的难题，逐条评估能否、以及如何将有效机制嫁接到本方向。",
    ),
    (
        "trending_concept_transfer",
        "前沿热点概念迁移评估",
        "hypothesis_ideation",
        "对照下方[前沿热点概念清单]与[最新热点雷达]，严格逐一评估哪些热点能带来真结构增益、"
        "哪些只是硬蹭概念（将伪热点写入 rejected_hype），严禁空洞套壳。",
    ),
    (
        "formulation_and_killtest",
        "方法深化与最小 Kill Test 设计",
        "hypothesis_ideation",
        "吸收前几轮已验证的有效机制与热点迁移点，写出清晰的形式化问题/算法蓝图、"
        "关键消融变量、可量化 Go/No-Go 门槛与最低成本可证伪实验（Kill Test）。",
    ),
    (
        "redteam_and_evolve",
        "红队审稿挑刺与下轮演进决策",
        "peer_review",
        "以顶会 Reviewer #2 视角对当前方向与方案做残酷挑刺：核查新颖性、抢先风险、捷径与循环论证。"
        "注意：本系统仅负责文献综合与实验设计，无法自行执行实验代码；只要核心问题、差异化贡献与最小可证伪 Kill Test 及 Go/No-Go 门槛已收敛，"
        "就应判定 verdict=ready_for_experiment 并给出完整 proposal，禁止以『尚未实跑实验或缺少未公开项目源码』为由无限 deepening。"
        "若仍需补充关键设计再判定 deepening 或止损 dropped，且在 open_questions 中给出下一轮子问题。",
    ),
)

_STAGE_INDEX = {stage[0]: idx for idx, stage in enumerate(ITERATIVE_STAGES)}
_JSON_FENCE_RE = re.compile(r"```json\s*(\{.*?\}|\[.*?\])\s*```", re.S | re.I)
_ROUND_PATH_RE = re.compile(r"iterative_directions/([^/]+)/R(\d+)_([a-z0-9_]+)\.md$")
_MAIN_DOMAIN_HINT_RE = re.compile(
    r"urban|city|building|architect|3d|scene|world\s*model|gaussian|nerf|geo|place|spatial|mesh|program|code",
    re.I,
)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def directions_dir(out_dir: str | Path) -> Path:
    return Path(out_dir) / ITERATIVE_SUBDIR


def _default_directions_state() -> dict[str, Any]:
    return {"version": 1, "updated_at": _now_iso(), "directions": []}


def load_directions_state(out_dir: str | Path) -> dict[str, Any]:
    path = directions_dir(out_dir) / DIRECTIONS_FILE
    saved = read_json_object(path)
    if not saved:
        return _default_directions_state()
    directions = saved.get("directions")
    return {
        "version": int(saved.get("version") or 1),
        "updated_at": str(saved.get("updated_at") or _now_iso()),
        "directions": [d for d in directions if isinstance(d, dict) and d.get("id")] if isinstance(directions, list) else [],
    }


def save_directions_state(out_dir: str | Path, state: dict[str, Any]) -> dict[str, Any]:
    root = directions_dir(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _now_iso()
    atomic_json_write(root / DIRECTIONS_FILE, state)
    atomic_text_write(root / DASHBOARD_FILE, render_directions_dashboard(state))
    return state


def load_trending_radar(out_dir: str | Path) -> dict[str, Any]:
    saved = read_json_object(directions_dir(out_dir) / RADAR_FILE)
    return saved if isinstance(saved, dict) else {}


def save_trending_radar(out_dir: str | Path, radar: dict[str, Any]) -> dict[str, Any]:
    root = directions_dir(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    radar["updated_at"] = _now_iso()
    atomic_json_write(root / RADAR_FILE, radar)
    return radar


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return slug[:36] or "dir"


def _cycle_num(round_num: int) -> int:
    return (max(1, int(round_num)) - 1) // len(ITERATIVE_STAGES) + 1


def _norm_sim_text(text: str) -> str:
    cleaned = re.sub(r"^(?:把|将|用|对|直接|单纯|仅|把没有|仅靠)\s*", "", str(text or "").strip().lower())
    return re.sub(r"[\s\W_]+", "", cleaned)


def _bigram_jaccard(a: str, b: str) -> float:
    na, nb = _norm_sim_text(a), _norm_sim_text(b)
    if not na or not nb:
        return 0.0
    if na == nb or (min(len(na), len(nb)) >= 6 and (na in nb or nb in na)):
        return 1.0
    sa = {na[i : i + 2] for i in range(max(1, len(na) - 1))}
    sb = {nb[i : i + 2] for i in range(max(1, len(nb) - 1))}
    return len(sa & sb) / max(1, len(sa | sb))


def _dedup_similar_strings(values: Any, *, limit: int = 12, threshold: float = 0.62) -> list[str]:
    if not isinstance(values, list):
        return []
    kept: list[str] = []
    for item in values:
        text = str(item).strip()[:300]
        if not text:
            continue
        if any(_bigram_jaccard(text, prev) >= threshold for prev in kept):
            continue
        kept.append(text)
        if len(kept) >= limit:
            break
    return kept


def _normalize_str_list(values: Any, *, limit: int = 12) -> list[str]:
    if not isinstance(values, list):
        return []
    seen: list[str] = []
    for item in values:
        text = str(item).strip()
        if text and text not in seen:
            seen.append(text[:300])
        if len(seen) >= limit:
            break
    return seen


def upsert_direction(out_dir: str | Path, payload: dict[str, Any]) -> dict[str, Any]:
    state = load_directions_state(out_dir)
    title = str(payload.get("title") or "").strip()[:200]
    dir_id = str(payload.get("id") or "").strip() or f"dir_{_slugify(title)}"
    existing = next((d for d in state["directions"] if d.get("id") == dir_id), None)
    status = str(payload.get("status") or (existing or {}).get("status") or "exploring")
    if status not in VALID_STATUSES:
        status = "exploring"
    entry = existing or {
        "id": dir_id,
        "title": title or dir_id,
        "thesis": "",
        "status": status,
        "current_round": 0,
        "next_stage_idx": 0,
        "key_evidence_ids": [],
        "open_questions": [],
        "rejected_hype": [],
        "rounds": [],
        "created_at": _now_iso(),
    }
    if title:
        entry["title"] = title
    if isinstance(payload.get("thesis"), str) and payload["thesis"].strip():
        entry["thesis"] = payload["thesis"].strip()[:2000]
    entry["status"] = status
    if "key_evidence_ids" in payload:
        entry["key_evidence_ids"] = _normalize_str_list(payload["key_evidence_ids"], limit=20)
    if "open_questions" in payload:
        entry["open_questions"] = _normalize_str_list(payload["open_questions"], limit=10)
    if "rejected_hype" in payload:
        entry["rejected_hype"] = _normalize_str_list(payload["rejected_hype"], limit=10)
    if existing is None:
        state["directions"].append(entry)
    entry["updated_at"] = _now_iso()
    save_directions_state(out_dir, state)
    return entry


def update_direction_status(out_dir: str | Path, dir_id: str, status: str, note: str = "") -> dict[str, Any] | None:
    if status not in VALID_STATUSES:
        raise ValueError(f"无效方向状态: {status}")
    state = load_directions_state(out_dir)
    target = next((d for d in state["directions"] if d.get("id") == dir_id), None)
    if target is None:
        return None
    target["status"] = status
    if note.strip():
        target["decision_note"] = note.strip()[:500]
    target["updated_at"] = _now_iso()
    save_directions_state(out_dir, state)
    return target


def set_trending_concepts(data_dir: str | Path, concepts: list[str]) -> list[str]:
    from core import quota_command_center as center

    cleaned = _normalize_str_list(concepts, limit=20) or list(DEFAULT_TRENDING_CONCEPTS)
    with center.edit_state(data_dir) as state:
        state["charter"]["trending_concepts"] = cleaned
        state["charter"]["updated_at"] = center._now().isoformat()
    return cleaned


def read_charter_iterative_policy(data_dir: str | Path, out_dir: str | Path) -> dict[str, Any]:
    """读取方向迭代策略；未显式设置开关时仅当 directions.json 已存在才默认启用以兼容旧沙箱单测。"""
    saved = read_json_object(Path(data_dir) / DEFAULT_CHARTER_STATE_FILE) or {}
    charter = saved.get("charter") if isinstance(saved.get("charter"), dict) else {}
    raw_enabled = charter.get("allow_iterative_research")
    has_directions = (directions_dir(out_dir) / DIRECTIONS_FILE).is_file()
    enabled = raw_enabled if isinstance(raw_enabled, bool) else has_directions
    raw_radar = charter.get("allow_trending_web_radar")
    radar_enabled = raw_radar if isinstance(raw_radar, bool) else True
    concepts = _normalize_str_list(charter.get("trending_concepts"), limit=20) or list(DEFAULT_TRENDING_CONCEPTS)
    allowed = _normalize_str_list(charter.get("allowed_project_ids"), limit=20)
    custom_focus = str(charter.get("custom_focus") or "").strip()[:500]
    return {
        "enabled": enabled,
        "allow_trending_web_radar": radar_enabled,
        "trending_concepts": concepts,
        "allowed_project_ids": allowed,
        "custom_focus": custom_focus,
    }


def render_directions_dashboard(state: dict[str, Any]) -> str:
    directions = state.get("directions") or []
    lines = [
        "# 科研方向多轮迭代演进看板",
        "",
        f"- 更新时间：`{state.get('updated_at', '')}` · 方向总数：**{len(directions)}**",
        "",
        "| 方向 ID | 名称 | 状态 | 轮次 | 下一阶段 | 核心论点摘要 |",
        "|---|---|---|---:|---|---|",
    ]
    for d in directions:
        idx = int(d.get("next_stage_idx") or 0) % len(ITERATIVE_STAGES)
        next_stage = ITERATIVE_STAGES[idx][1] if d.get("status") in ACTIVE_STATUSES else "-"
        thesis = str(d.get("thesis") or "").replace("\n", " ")[:90]
        lines.append(
            f"| `{d.get('id')}` | {d.get('title', '')} | `{d.get('status', '')}` | "
            f"{int(d.get('current_round') or 0)} | {next_stage} | {thesis} |"
        )
    for d in directions:
        lines.extend(["", f"## `{d.get('id')}` · {d.get('title', '')}"])
        lines.append(f"- **状态**：`{d.get('status', '')}` · **已完成轮次**：{int(d.get('current_round') or 0)}")
        if d.get("thesis"):
            lines.append(f"- **最新核心论点**：{d['thesis']}")
        if d.get("key_evidence_ids"):
            lines.append(f"- **核心论文**：{', '.join(f'`{x}`' for x in d['key_evidence_ids'][:10])}")
        if d.get("open_questions"):
            lines.append("- **下轮待解问题**：" + "；".join(d["open_questions"][:4]))
        if d.get("rejected_hype"):
            lines.append("- **已排除伪热点**：" + "；".join(d["rejected_hype"][:4]))
        rounds = d.get("rounds") or []
        if rounds:
            recent = rounds[-4:]
            lines.append("- **近期迭代产物**：" + " | ".join(
                f"[R{r.get('round')} {r.get('stage')}]({r.get('path')})" for r in recent
            ))
    return "\n".join(lines).strip() + "\n"


def _as_paper_dict(row: Any) -> dict[str, Any]:
    return row if isinstance(row, dict) else dict(row)


def _paper_sort_key(row: dict[str, Any]) -> tuple[int, int, str]:
    return -(row.get("year") or 0), -(row.get("chunk_count") or 0), str(row.get("id") or "")


def _seen_paper_ids(direction: dict[str, Any]) -> set[str]:
    seen: set[str] = set()
    for rnd in direction.get("rounds") or []:
        for pid in rnd.get("paper_ids") or []:
            seen.add(str(pid))
    return seen


def _select_papers_for_stage(
    stage: str,
    direction: dict[str, Any],
    library: list[Any],
    attached: dict[str, tuple[str, ...]],
    allowed_ids: list[str],
    bundle_papers: int,
    trending_concepts: list[str],
    *,
    round_num: int | None = None,
) -> tuple[str, ...]:
    library = [_as_paper_dict(r) for r in library]
    eligible = sorted((r for r in library if r.get("chunk_count")), key=_paper_sort_key)
    if not eligible:
        return ()
    eligible_ids = {r["id"] for r in eligible}
    cur_round = int(round_num) if round_num is not None else int(direction.get("current_round") or 0) + 1
    cycle = _cycle_num(cur_round)
    saved = ((direction.get("cycle_packs") or {}).get(str(cycle)) or {})
    saved_main = tuple(p for p in (saved.get("main") or []) if p in eligible_ids)
    saved_cross = tuple(p for p in (saved.get("cross") or []) if p in eligible_ids)

    target_n = max(4, min(bundle_papers, len(eligible), 12))
    allowed_set = set(allowed_ids)
    main_attached_ids: set[str] = set()
    for proj_id, pids in attached.items():
        if not allowed_set or proj_id in allowed_set:
            main_attached_ids.update(pids)

    seen_prev = {
        str(pid)
        for rnd in (direction.get("rounds") or [])
        if _cycle_num(int(rnd.get("round") or 1)) < cycle
        for pid in (rnd.get("paper_ids") or [])
    }
    dir_tokens = {tok for tok in re.findall(r"[a-z0-9]{3,}", (direction.get("title", "") + " " + direction.get("thesis", "")).lower())}

    def is_main(row: dict[str, Any]) -> bool:
        if row["id"] in main_attached_ids:
            return True
        if not main_attached_ids:
            return bool(_MAIN_DOMAIN_HINT_RE.search(row.get("title", "")))
        return False

    def relevance_key(row: dict[str, Any], *, prefer_unseen: bool = True) -> tuple[int, int, int, int, str]:
        title_l = row.get("title", "").lower()
        overlap = sum(1 for t in dir_tokens if t in title_l)
        unseen = 0 if (prefer_unseen and row["id"] in seen_prev) else 1
        return (-unseen, -overlap, -(row.get("year") or 0), -(row.get("chunk_count") or 0), row["id"])

    main_pool = [r for r in eligible if is_main(r)] or eligible
    cross_pool = [r for r in eligible if not is_main(r)] or eligible

    if stage == "keypoint_synthesis":
        if saved_main:
            return saved_main
        ordered_main = sorted(main_pool, key=lambda r: relevance_key(r))
        anchors = set(direction.get("key_evidence_ids") or [])
        anchor_rows = [r for r in ordered_main if r["id"] in anchors][:3]
        anchor_ids = {r["id"] for r in anchor_rows}
        main_cap = min(12, max(4, target_n), len(ordered_main))
        rest_rows = [r for r in ordered_main if r["id"] not in anchor_ids][: max(0, main_cap - len(anchor_rows))]
        return tuple(r["id"] for r in (*anchor_rows, *rest_rows))

    if stage == "cross_domain_transfer":
        if saved_cross:
            return saved_cross
        ordered = sorted(cross_pool, key=lambda r: relevance_key(r, prefer_unseen=True))
        shift = ((cycle - 1) * 3) % len(ordered)
        rotated = ordered[shift:] + ordered[:shift]
        cross_cap = min(8, max(3, bundle_papers), len(rotated))
        return tuple(r["id"] for r in rotated[:cross_cap])

    if stage == "trending_concept_transfer":
        if saved_main and saved_cross:
            head = list(saved_main[:5])
            tail = [p for p in saved_cross if p not in set(head)][:4]
            return tuple(head + tail)
        trend_tokens = {tok for c in trending_concepts for tok in re.findall(r"[a-z0-9]{3,}", c.lower())}
        main_n = max(2, int(round(target_n * 0.6)))
        cross_n = max(1, target_n - main_n)
        main_pick = sorted(main_pool, key=lambda r: relevance_key(r))[:main_n]
        picked_ids = {r["id"] for r in main_pick}
        cross_scored = sorted(
            (r for r in cross_pool if r["id"] not in picked_ids),
            key=lambda r: (-sum(1 for t in trend_tokens if t in r.get("title", "").lower()), *relevance_key(r)),
        )[:cross_n]
        return tuple(r["id"] for r in (*main_pick, *cross_scored))

    if saved_main:
        return saved_main
    ordered_main = sorted(main_pool, key=lambda r: relevance_key(r))
    anchors = set(direction.get("key_evidence_ids") or [])
    anchor_rows = [r for r in ordered_main if r["id"] in anchors][:3]
    anchor_ids = {r["id"] for r in anchor_rows}
    rest_rows = [r for r in ordered_main if r["id"] not in anchor_ids][: max(0, target_n - len(anchor_rows))]
    return tuple(r["id"] for r in (*anchor_rows, *rest_rows))


def _load_previous_rounds_context(out_dir: str | Path, direction: dict[str, Any], max_prev: int = 2, max_chars: int = 7000) -> str:
    parts: list[str] = []
    if direction.get("thesis"):
        parts.append(f"当前累计核心论点：{direction['thesis']}")
    if direction.get("open_questions"):
        parts.append("上轮遗留待解问题：\n" + "\n".join(f"- {q}" for q in direction["open_questions"][:6]))
    if direction.get("rejected_hype"):
        parts.append("已排除伪热点（勿再硬蹭）：" + "；".join(direction["rejected_hype"][:6]))
    rounds = (direction.get("rounds") or [])[-max_prev:]
    per_round_budget = max(1200, max_chars // max(1, len(rounds)))
    for rnd in rounds:
        rel = rnd.get("path")
        if not rel:
            continue
        p = Path(out_dir) / rel
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        parts.append(f"--- 第 {rnd.get('round')} 轮 [{rnd.get('stage')}] 思考摘录 ---\n{text[:per_round_budget]}")
    return "\n\n".join(parts)[:max_chars]


def fetch_trending_web_snippets(focus_text: str, concepts: list[str]) -> tuple[str, str]:
    """联网抓取近期 AI/3D/World Model/RL/Agent 前沿热点，失败时优雅降级。"""
    day = datetime.now().astimezone().date().isoformat()
    query = f"{focus_text[:120]} {' '.join(concepts[:3])} latest breakthroughs 2026".strip()
    try:
        from skills.network import web_search

        response = web_search.run(web_search.WebSearchInput(
            query=query, provider="academic_fusion", max_results=8, deadline_ms=15000,
        ))
        results = web_search.real_results(response.results) if response.ok else []
    except Exception:
        results = []

    sources, snippets = [], []
    for entry in results:
        url = str(entry.get("url") or "").strip()
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or re.search(r"[\s<>]", url):
                continue
        except ValueError:
            continue
        label = f"[W{len(sources) + 1}]"
        sources.append(f"- {label} <{url}>")
        snippets.append(f"{label} {entry.get('title', '')} {url}\n{str(entry.get('snippet', ''))[:1200]}")
        if len(sources) == 8:
            break
    if not sources:
        return (
            f"热点雷达日期：{day}。联网检索暂不可用，请仅基于本地论文与已有前沿概念清单归纳趋势，严禁编造外部文献或链接。",
            "",
        )
    return (
        f"热点雷达日期：{day}。以下为最新检索摘要，学术细节尚需核对原文。\n\n" + "\n\n".join(snippets),
        "\n\n## 本次热点雷达检索来源\n\n" + "\n".join(sources),
    )


def _radar_is_stale(radar: dict[str, Any]) -> bool:
    raw = str(radar.get("updated_at") or "").strip()
    if not raw:
        return True
    try:
        dt = datetime.fromisoformat(raw)
        return (datetime.now().astimezone() - dt.astimezone()).total_seconds() >= RADAR_REFRESH_SECONDS
    except ValueError:
        return True


def _build_stage_instructions(
    direction: dict[str, Any],
    stage: str,
    stage_title: str,
    stage_desc: str,
    round_num: int,
    prev_ctx: str,
    policy: dict[str, Any],
    radar: dict[str, Any],
) -> str:
    concepts_str = "\n".join(f"- {c}" for c in policy["trending_concepts"])
    radar_summary = str(radar.get("summary") or "").strip()[:1200]
    radar_block = f"\n\n[最新前沿热点雷达]\n{radar_summary}" if radar_summary else ""
    extra_json = (
        '\n\n文末必须附一个 ```json 围栏对象，格式如下：'
        '{"updated_thesis": "本轮凝练后的核心论点(<=200字)", '
        '"key_evidence_ids": ["paper_id_1"], '
        '"open_questions": ["下轮最值得深挖的子问题1", "子问题2"], '
        '"rejected_hype": ["经评估为硬蹭/不适用的热点"]'
    )
    if stage == "redteam_and_evolve":
        if round_num >= MAX_ROUNDS_PER_DIRECTION:
            cap_hint = (
                f"\n⚠️ 注意：本方向已达第 {round_num} 轮上限，本轮必须做最终裁决（ready_for_experiment 或 dropped），"
                "不得继续输出 deepening。"
            )
        else:
            cap_hint = (
                "\n提示：当前处于第 1 周期中期红队，除非方案、消融与反例均已充分无短板，否则优先判定 deepening "
                "进入第 2 周期（R6–R10）继续深度打磨，避免过早浅尝辄止。"
            )
        extra_json += (
            ', "verdict": "deepening|ready_for_experiment|dropped", '
            '"proposal": {"title": "...", "summary": "...", "min_verification_cost": "...", "expected_gain": "..."}'
            f'（注意：仅当 verdict 为 ready_for_experiment 时才填 proposal，否则设为 null）}}{cap_hint}'
        )
    else:
        extra_json += "}"

    return (
        f"你正在对研究方向【{direction.get('title')} (`{direction.get('id')}`)】执行第 {round_num} 轮深度迭代思考（阶段：{stage_title}）。\n"
        f"用户聚焦重点：{policy['custom_focus'] or '城市建模与 Coding World Model'}\n"
        f"阶段指令：{stage_desc}\n\n"
        f"[前序迭代思考沉淀]\n{prev_ctx or '（本方向首轮深思，尚无历史稿，请建立扎实基线）'}\n\n"
        f"[前沿热点概念清单]\n{concepts_str}{radar_block}"
        f"\n\n请输出 1800–3000 中文字的高密度深度推演 Markdown（含形式化定义、逐篇论文反例对账与完整实验设计矩阵），"
        f"明确标注 [paper_id] 证据与未验证假设。{extra_json}"
    )


def build_iterative_research_tasks(
    library: list[Any],
    projects: dict[str, Any],
    attached: dict[str, tuple[str, ...]],
    window_id: int,
    bundle_chars: int,
    bundle_papers: int,
    fingerprint_fn,
    file_key_fn,
    *,
    task_type,
    data_dir: str | Path,
    out_dir: str | Path,
    disable_web_sweep: bool = False,
) -> list[Any]:
    policy = read_charter_iterative_policy(data_dir, out_dir)
    if not policy["enabled"]:
        return []
    library = [_as_paper_dict(r) for r in library]
    eligible = sorted((r for r in library if r.get("chunk_count")), key=_paper_sort_key)
    if len(eligible) < 4:
        return []

    tasks: list[Any] = []
    radar = load_trending_radar(out_dir)
    if policy["allow_trending_web_radar"] and not disable_web_sweep and _radar_is_stale(radar):
        radar_key = fingerprint_fn("radar", str(window_id))
        radar_inst = (
            f"请结合下方联网检索摘要与已有热点清单，提炼当前对「{policy['custom_focus'] or '城市建模与 Coding World Model'}」"
            "最有借鉴价值的 5–8 个 AI/CV/Agent/RL/3D 前沿热点概念与可迁移机制。\n"
            '文末附 ```json 围栏：{"concepts": ["概念1", "..."], "summary": "200字以内趋势简报"}。'
        )
        tasks.append(task_type(
            f"radar:W{window_id}:{radar_key[:8]}",
            TRENDING_RADAR_TRACK,
            f"前沿热点雷达 · W{window_id}",
            f"{ITERATIVE_SUBDIR}/trending_radar_W{window_id}.md",
            "web_evidence_synthesis",
            radar_inst,
            tuple(r["id"] for r in eligible[:6]),
            cache_group=f"radar:W{window_id}",
            bundle_char_budget=min(bundle_chars, 260_000),
            nightly_priority=0,
        ))

    state = load_directions_state(out_dir)
    active_dirs = [d for d in state["directions"] if d.get("status") in ACTIVE_STATUSES]

    if len(active_dirs) < MIN_ACTIVE_DIRECTIONS:
        seed_pack = tuple(r["id"] for r in eligible[: min(len(eligible), max(6, bundle_papers))])
        existing_titles = [str(d.get("title") or "") for d in state["directions"]]
        n_dirs = len(state["directions"])
        seed_key = fingerprint_fn("seed", str(window_id), str(n_dirs), *seed_pack)
        seed_inst = (
            f"请综合全部待分析论文，围绕「{policy['custom_focus'] or '城市建模与 Coding World Model'}」找出 5–8 个"
            "高价值、互不重复的新研究方向种子（严禁与以下已有方向重复或同义改写：" + "；".join(existing_titles[:25]) + "）。\n"
            '文末附 ```json 围栏：{"directions": [{"id": "dir_xxx", "title": "...", "thesis": "...", "key_evidence_ids": ["..."], "open_questions": ["..."]}]}。'
        )
        tasks.append(task_type(
            f"seed_discovery:W{window_id}:n{n_dirs}:{seed_key[:8]}",
            ITERATIVE_RESEARCH_TRACK,
            f"方向种子发现 · W{window_id}",
            f"{ITERATIVE_SUBDIR}/seed_discovery_W{window_id}_n{n_dirs}.md",
            "literature_survey",
            seed_inst,
            seed_pack,
            cache_group=f"iter_seed:W{window_id}:n{n_dirs}:{seed_key[:8]}",
            bundle_char_budget=min(bundle_chars, 480_000),
            nightly_priority=0,
        ))

    for d in active_dirs:
        stage_idx = int(d.get("next_stage_idx") or 0) % len(ITERATIVE_STAGES)
        stage, stage_title, profile, stage_desc = ITERATIVE_STAGES[stage_idx]
        round_num = int(d.get("current_round") or 0) + 1
        cycle = _cycle_num(round_num)
        pack = _select_papers_for_stage(
            stage, d, library, attached, policy["allowed_project_ids"], bundle_papers, policy["trending_concepts"],
            round_num=round_num,
        )
        if not pack:
            continue
        prev_ctx = _load_previous_rounds_context(out_dir, d)
        instructions = _build_stage_instructions(d, stage, stage_title, stage_desc, round_num, prev_ctx, policy, radar)
        dir_slug = file_key_fn(d["id"])
        rel_path = f"{ITERATIVE_SUBDIR}/{dir_slug}/R{round_num:02d}_{stage}.md"
        task_id = f"iter:{d['id']}:R{round_num}:{stage}"
        stage_budget = 400_000 if stage == "keypoint_synthesis" else 280_000 if stage == "cross_domain_transfer" else 480_000
        tasks.append(task_type(
            task_id,
            ITERATIVE_RESEARCH_TRACK,
            f"{d.get('title', d['id'])} · R{round_num} {stage_title}",
            rel_path,
            profile,
            instructions,
            pack,
            cache_group=f"iter:{d['id']}:C{cycle}",
            bundle_char_budget=min(bundle_chars, stage_budget),
            nightly_priority=0,
        ))

    return tasks


def _extract_last_json(body: str) -> Any:
    matches = _JSON_FENCE_RE.findall(body or "")
    for raw in reversed(matches):
        try:
            return json.loads(raw)
        except ValueError:
            continue
    return None


def _persist_ready_proposal(data_dir: Path, direction: dict[str, Any], proposal: dict[str, Any], rel_path: str) -> None:
    title = str(proposal.get("title") or "").strip()[:200]
    if not title:
        return
    try:
        from core import quota_command_center as center

        with center.edit_state(data_dir) as state:
            if any(str(v.get("title", "")).strip() == title for v in state["proposals"]):
                return
            center.add_proposal(
                state,
                title=title,
                source_pool="minimax_5h",
                project_id="",
                summary=str(proposal.get("summary") or direction.get("thesis") or "")[:4000],
                evidence_paths=[rel_path],
                min_verification_cost=str(proposal.get("min_verification_cost") or "")[:4000],
                expected_gain=str(proposal.get("expected_gain") or "")[:4000],
            )
    except Exception:
        pass


def handle_iterative_delivery(
    data_dir: str | Path,
    out_dir: str | Path,
    task_id: str,
    track: str,
    rel_path: str,
    title: str,
    body: str,
    paper_ids: tuple[str, ...] | list[str] = (),
) -> None:
    parsed = _extract_last_json(body)
    data_path = Path(data_dir)

    if track == TRENDING_RADAR_TRACK:
        radar = load_trending_radar(out_dir)
        if isinstance(parsed, dict):
            concepts = _normalize_str_list(parsed.get("concepts"), limit=16)
            if concepts:
                radar["concepts"] = concepts
            if isinstance(parsed.get("summary"), str) and parsed["summary"].strip():
                radar["summary"] = parsed["summary"].strip()[:2000]
        radar["last_report_path"] = rel_path
        save_trending_radar(out_dir, radar)
        return

    if task_id.startswith("seed_discovery:") or "seed_discovery_" in rel_path:
        if isinstance(parsed, dict) and isinstance(parsed.get("directions"), list):
            state = load_directions_state(out_dir)
            existing_ids = {str(d.get("id")) for d in state["directions"]}
            existing_titles = [str(d.get("title") or "") for d in state["directions"]]
            active_cnt = sum(1 for d in state["directions"] if d.get("status") in ACTIVE_STATUSES)
            next_seq = 1
            for item in parsed["directions"]:
                if active_cnt >= MAX_ACTIVE_DIRECTIONS:
                    break
                if not isinstance(item, dict) or not item.get("title"):
                    continue
                new_title = str(item.get("title") or "").strip()
                if any(_bigram_jaccard(new_title, old_t) >= 0.55 for old_t in existing_titles):
                    continue
                cand = dict(item)
                cand_id = str(cand.get("id") or "").strip()
                if not cand_id or cand_id in existing_ids:
                    while f"dir_{next_seq:03d}" in existing_ids:
                        next_seq += 1
                    cand["id"] = f"dir_{next_seq:03d}"
                existing_ids.add(cand["id"])
                existing_titles.append(new_title)
                upsert_direction(out_dir, cand)
                active_cnt += 1
        return

    dir_id = ""
    round_num = 0
    stage = ""
    if task_id.startswith("iter:"):
        parts = task_id.split(":", 3)
        if len(parts) == 4:
            dir_id, round_num, stage = parts[1], int(parts[2].lstrip("R") or 0), parts[3]
    if not dir_id:
        match = _ROUND_PATH_RE.search(rel_path.replace("\\", "/"))
        if match:
            dir_id, r_str, stage = match.group(1), match.group(2), match.group(3)
            round_num = int(r_str)
    if not dir_id:
        return

    state = load_directions_state(out_dir)
    target = next((d for d in state["directions"] if d.get("id") == dir_id), None)
    if target is None:
        target = next((d for d in state["directions"] if dir_id.startswith(f"{d.get('id')}-")), None)
    if target is None:
        return

    rounds = target.setdefault("rounds", [])
    if not any(r.get("round") == round_num and r.get("stage") == stage for r in rounds):
        rounds.append({
            "round": round_num,
            "stage": stage,
            "path": rel_path,
            "at": _now_iso(),
            "paper_ids": list(paper_ids)[:16],
        })
    target["current_round"] = max(int(target.get("current_round") or 0), round_num)
    if stage in _STAGE_INDEX:
        target["next_stage_idx"] = (_STAGE_INDEX[stage] + 1) % len(ITERATIVE_STAGES)
    if paper_ids and stage in ("keypoint_synthesis", "cross_domain_transfer"):
        c_key = str(_cycle_num(round_num))
        c_packs = target.setdefault("cycle_packs", {})
        c_entry = c_packs.setdefault(c_key, {})
        c_entry["main" if stage == "keypoint_synthesis" else "cross"] = list(paper_ids)[:12]
        for old_k in sorted(c_packs, key=lambda x: int(x) if x.isdigit() else 0)[:-3]:
            c_packs.pop(old_k, None)

    if isinstance(parsed, dict):
        if isinstance(parsed.get("updated_thesis"), str) and parsed["updated_thesis"].strip():
            target["thesis"] = parsed["updated_thesis"].strip()[:2000]
        for key, limit in (("open_questions", 10), ("key_evidence_ids", 20)):
            merged = _normalize_str_list(
                (parsed.get(key) if isinstance(parsed.get(key), list) else []) + list(target.get(key) or []),
                limit=limit,
            )
            if merged:
                target[key] = merged
        raw_hype = (parsed.get("rejected_hype") if isinstance(parsed.get("rejected_hype"), list) else []) + list(
            target.get("rejected_hype") or []
        )
        merged_hype = _dedup_similar_strings(raw_hype, limit=10)
        if merged_hype:
            target["rejected_hype"] = merged_hype
        if stage == "redteam_and_evolve":
            verdict = str(parsed.get("verdict") or "").strip()
            if round_num >= MAX_ROUNDS_PER_DIRECTION and verdict not in ("ready_for_experiment", "dropped"):
                verdict = "ready_for_experiment"
            if verdict in ("deepening", "ready_for_experiment", "dropped"):
                target["status"] = verdict
            if verdict == "ready_for_experiment":
                proposal = parsed.get("proposal") if isinstance(parsed.get("proposal"), dict) else {
                    "title": f"{target.get('title', dir_id)} · Kill Test 决策案",
                    "summary": target.get("thesis") or "",
                    "min_verification_cost": "见最终红队稿 Kill Test",
                    "expected_gain": "达到最大迭代轮次自动收口待人工立项裁决",
                }
                _persist_ready_proposal(data_path, target, proposal, rel_path)
        elif target.get("status") == "exploring":
            target["status"] = "deepening"
    elif stage == "redteam_and_evolve" and round_num >= MAX_ROUNDS_PER_DIRECTION:
        target["status"] = "ready_for_experiment"
        _persist_ready_proposal(data_path, target, {
            "title": f"{target.get('title', dir_id)} · Kill Test 决策案",
            "summary": target.get("thesis") or "",
            "min_verification_cost": "见最终红队稿 Kill Test",
            "expected_gain": "达到最大迭代轮次自动收口待人工立项裁决",
        }, rel_path)

    target["updated_at"] = _now_iso()
    save_directions_state(out_dir, state)
