"""组会 PPT、Kill Test 实验蓝图与顶会论文写作素材三大科研交付工坊。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from core.io_utils import atomic_json_write, atomic_text_write, read_json_object
from core.quota import iterative_research as iter_research
from core.quota.schedule import DEFAULT_CHARTER_STATE_FILE

SLIDE_DECK_TRACK = "slide_deck_studio"
EXPERIMENT_BLUEPRINT_TRACK = "experiment_blueprints"
PAPER_WRITING_TRACK = "paper_writing_kits"

STUDIO_TRACKS: dict[str, str] = {
    SLIDE_DECK_TRACK: "Slide Deck Studio",
    EXPERIMENT_BLUEPRINT_TRACK: "Experiment Blueprints",
    PAPER_WRITING_TRACK: "Paper Writing Kits",
}

STUDIO_SUBDIR = "research_studio"
MANIFEST_FILE = "STUDIO_MANIFEST.json"
INDEX_FILE = "STUDIO_INDEX.md"

_FLAGSHIP_PREFIXES: tuple[str, ...] = (
    "dir_01", "dir_02", "dir_03", "dir_04", "dir_05", "dir_06",
    "dir_001", "dir_002", "dir_003", "dir_004", "dir_005",
)

SLIDE_DECK_LENSES: tuple[tuple[str, str, str, str], ...] = (
    (
        "01_outline_and_story",
        "组会大纲与叙事弧线",
        "academic_writing",
        "为本专题设计 12–15 页顶会级组会汇报大纲。逐页列出：页标题、核心断言（1 句话）、"
        "关键图表/示意图设计、以及必须严格对应的 `[paper_id]` 原文证据锚点与未验证边界。",
    ),
    (
        "02_slides_marp",
        "Marp 可渲染 Slide Deck",
        "academic_writing",
        "基于本会话已加载论文与背景沉淀，直接输出一份完整的 12–15 页 **Marp / Reveal.js Markdown Slide Deck**"
        "（以 `---` 分页，顶部含 `marp: true`、`paginate: true` YAML 头，内含 LaTeX 公式、Mermaid 架构图与定量对比表）。"
        "每页信息高密度、可直接导出 PDF/PPTX，严禁编造论文编号或实验数字。",
    ),
    (
        "03_speaker_notes_and_qa",
        "逐页口播稿与导师 Q&A 题库",
        "peer_review",
        "对照上述 12–15 页大纲，撰写逐页口播演讲稿（每页 120–200 中文字，突出动机转折与可信证据），"
        "并附 8–12 个导师/顶会审稿人最可能追问的尖锐问题及可直接回答的硬核应答要点。",
    ),
    (
        "04_build_pptx_script",
        "python-pptx 16:9 生成脚本",
        "engineering_design",
        "编写一份独立可运行的 `python-pptx` 脚本（16:9 宽屏，统一学术深蓝/浅灰配色、清晰层级字号与表格/公式占位），"
        "运行即可生成完整的 12–15 页组会 `.pptx` 文件；代码放在单个 ```python 代码块中。",
    ),
)

EXPERIMENT_BLUEPRINT_LENSES: tuple[tuple[str, str, str, str], ...] = (
    (
        "01_data_and_protocol",
        "Kill Test 数据构建与防泄露协议",
        "engineering_design",
        "依据可查的同任务文献和可获得数据设计最小可证伪实验，写明样本及切分单位、数据泄漏检查、"
        "公平基线、控制变量、主指标和判据校准。缺少协议或数据时，列出需要补核的具体材料。",
    ),
    (
        "02_eval_harness_code",
        "可执行评测框架与指标骨架",
        "engineering_design",
        "核对先前的数据契约、基线和指标后给出最小 Python 评测框架，含输入校验、主指标和测试。"
        "未确认输入或协议时，给出待核对的接口和测试条件，保留预实验草案状态。",
    ),
    (
        "03_ablation_and_latex_tables",
        "消融矩阵与 LaTeX 表格模板",
        "academic_writing",
        "把主实验与关键消融列为预实验通过后的安排。给出可编译的 LaTeX `booktabs` 表格模板，"
        "用待填位置保留真实结果入口，并写明哪些观测应继续、停止或补测。",
    ),
    (
        "04_three_day_mvp_plan",
        "3 天最小验证路线图与算力预算",
        "engineering_design",
        "把数据与基线核对、核心对照、误差审计列为有依赖关系的步骤。依据已知预算安排最小验证，"
        "缺少耗时测量时先用小批次估算，并记录进入下一阶段的判据。",
    ),
)

PAPER_WRITING_LENSES: tuple[tuple[str, str, str, str], ...] = (
    (
        "01_related_work_latex_matrix",
        "Related Work 段落与 LaTeX 对比矩阵",
        "literature_survey",
        "严格基于本会话已加载的 `[paper_id]` 文献，撰写 3–4 个子主题的顶会级 Related Work Markdown/LaTeX 段落，"
        "并输出一张 LaTeX `booktabs` 多维能力对比表（明确标注本工作解决的空白，严禁引用未提供的论文）。",
    ),
    (
        "02_three_venue_intros",
        "CVPR / NeurIPS / ICLR 三视角 Introduction",
        "academic_writing",
        "分别以 **CVPR（三维视觉与几何重建）**、**NeurIPS（世界模型与验证学习）**、**ICLR（表示与程序合成）**"
        "三种顶会审稿偏好撰写三套完整的 Introduction 草稿，并附 Teaser Figure 构图与 3 条可验证 Contributions。",
    ),
    (
        "03_method_and_claims_checklist",
        "Method 形式化骨架与 Claim-Evidence 对账表",
        "academic_writing",
        "给出 Method 章节的完整符号定义表、核心状态转移/验证契约公式与算法伪代码，"
        "并列出『论文核心宣称 ↔ 所需实验证据 ↔ 对应对照基线 ↔ 潜在失败反例』逐条核查表。",
    ),
    (
        "04_reviewer2_rebuttal_bank",
        "Reviewer #2 致命意见与 Rebuttal 弹药库",
        "peer_review",
        "站在最挑剔的 Reviewer #2 立场提出 10–12 条最可能导致 Reject 的审稿质疑（含新颖性、共谋、泛化、算力公平性），"
        "逐条给出高分 Rebuttal 话术模板与最小补实验预案。",
    ),
)

_TRACK_DIR_PREFIX: dict[str, str] = {
    SLIDE_DECK_TRACK: "slide_decks",
    EXPERIMENT_BLUEPRINT_TRACK: "experiment_blueprints",
    PAPER_WRITING_TRACK: "paper_writing_kits",
}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _as_paper_dict(row: Any) -> dict[str, Any]:
    return row if isinstance(row, dict) else dict(row)


def _paper_sort_key(row: dict[str, Any]) -> tuple[int, int, str]:
    return -(row.get("year") or 0), -(row.get("chunk_count") or 0), str(row.get("id") or "")


def read_studio_policy(data_dir: str | Path, out_dir: str | Path) -> dict[str, Any]:
    """读取三大科研工坊开关；未显式配置时跟随 allow_iterative_research 保持向后兼容。"""
    saved = read_json_object(Path(data_dir) / DEFAULT_CHARTER_STATE_FILE) or {}
    charter = saved.get("charter") if isinstance(saved.get("charter"), dict) else {}
    iter_policy = iter_research.read_charter_iterative_policy(data_dir, out_dir)
    raw = charter.get("allow_research_studio")
    enabled = raw if isinstance(raw, bool) else iter_policy["enabled"]
    return {
        "enabled": enabled,
        "allowed_project_ids": iter_policy["allowed_project_ids"],
        "custom_focus": iter_policy["custom_focus"],
    }


def _direction_priority_key(direction: dict[str, Any]) -> tuple[int, int, str]:
    did = str(direction.get("id") or "")
    flagship_idx = next((idx for idx, p in enumerate(_FLAGSHIP_PREFIXES) if did.startswith(p)), len(_FLAGSHIP_PREFIXES))
    rounds = int(direction.get("current_round") or 0)
    updated = str(direction.get("updated_at") or "")
    return (flagship_idx, -rounds, "" if not updated else f"~{updated}")


def _load_direction_brief(out_dir: str | Path, direction: dict[str, Any], max_chars: int = 5500) -> str:
    parts = [
        f"专题方向：{direction.get('title', direction.get('id'))}（ID: `{direction.get('id')}`）",
        f"核心论点：{direction.get('thesis') or ''}",
    ]
    if direction.get("open_questions"):
        parts.append("核心待验证问题：\n" + "\n".join(f"- {q}" for q in direction["open_questions"][:6]))
    if direction.get("rejected_hype"):
        parts.append("已排除伪热点（严禁硬蹭）：" + "；".join(direction["rejected_hype"][:6]))
    rounds = list(direction.get("rounds") or [])
    for stage_suffix in ("redteam_and_evolve", "formulation_and_killtest"):
        match = next((r for r in reversed(rounds) if r.get("stage") == stage_suffix and r.get("path")), None)
        if not match:
            continue
        p = Path(out_dir) / str(match["path"])
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="replace").strip()
                parts.append(f"--- 近期终审/实验设计沉淀（R{match.get('round')}）---\n{text[:2400]}")
            except OSError:
                pass
    return "\n\n".join(parts)[:max_chars]


def _pick_direction_papers(
    direction: dict[str, Any],
    eligible: list[dict[str, Any]],
    main_attached_ids: set[str],
    target_n: int,
) -> tuple[str, ...]:
    by_id = {r["id"]: r for r in eligible}
    picked: list[str] = []
    seen: set[str] = set()
    for eid in direction.get("key_evidence_ids") or []:
        sid = str(eid)
        if sid in by_id and sid not in seen:
            picked.append(sid)
            seen.add(sid)
        if len(picked) >= min(target_n, 10):
            break
    for r in eligible:
        if r["id"] in main_attached_ids and r["id"] not in seen:
            picked.append(r["id"])
            seen.add(r["id"])
        if len(picked) >= target_n:
            break
    for r in eligible:
        if r["id"] not in seen:
            picked.append(r["id"])
            seen.add(r["id"])
        if len(picked) >= target_n:
            break
    return tuple(picked)


def _interleave_groups(buckets: list[list[list[Any]]]) -> list[list[Any]]:
    merged: list[list[Any]] = []
    idx = 0
    while True:
        progressed = False
        for bucket in buckets:
            if idx < len(bucket):
                merged.append(bucket[idx])
                progressed = True
        if not progressed:
            break
        idx += 1
    return merged


def build_research_studio_tasks(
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
) -> list[Any]:
    """构建组会 PPT、Kill Test 实验蓝图与顶会论文写作素材三轨任务（每组 4 透镜共享缓存）。"""
    policy = read_studio_policy(data_dir, out_dir)
    if not policy["enabled"]:
        return []
    eligible = sorted((_as_paper_dict(r) for r in library if _as_paper_dict(r).get("chunk_count")), key=_paper_sort_key)
    if len(eligible) < 4:
        return []

    target_n = max(4, min(bundle_papers, len(eligible), 16))
    allowed_set = set(policy["allowed_project_ids"])
    main_attached_ids: set[str] = set()
    for pid, pids in attached.items():
        if not allowed_set or pid in allowed_set:
            main_attached_ids.update(pids)

    state = iter_research.load_directions_state(out_dir)
    ready_dirs = sorted(
        (d for d in state["directions"] if d.get("status") == "ready_for_experiment"),
        key=_direction_priority_key,
    )[:10]

    budget = min(bundle_chars, 550_000)
    slide_groups: list[list[Any]] = []
    blueprint_groups: list[list[Any]] = []
    writing_groups: list[list[Any]] = []

    def _make_group(
        track: str,
        slug: str,
        label: str,
        context_block: str,
        pack: tuple[str, ...],
        lenses: tuple[tuple[str, str, str, str], ...],
        project=None,
    ) -> list[Any]:
        key = fingerprint_fn(track, slug, *pack)
        cache_group = f"studio:{track}:{slug}:{key[:8]}"
        rel_dir = f"{_TRACK_DIR_PREFIX[track]}/{slug}"
        return [
            task_type(
                f"studio:{track}:{slug}:{lens}",
                track,
                f"{label} · {title}",
                f"{rel_dir}/{lens}.md",
                profile,
                f"{context_block}\n\n[工坊任务要求]\n{inst}\n\n请只基于已提供的论文编号与上下文产出完整、可直接落地的 Markdown。",
                pack,
                project=project,
                cache_group=cache_group,
                bundle_char_budget=budget,
                nightly_priority=0,
            )
            for lens, title, profile, inst in lenses
        ]

    for d in ready_dirs:
        pack = _pick_direction_papers(d, eligible, main_attached_ids, target_n)
        if not pack:
            continue
        slug = f"dir_{file_key_fn(str(d['id']))}"
        brief = _load_direction_brief(out_dir, d)
        title = str(d.get("title") or d["id"])[:80]
        slide_groups.append(_make_group(SLIDE_DECK_TRACK, slug, f"组会Deck·{title}", brief, pack, SLIDE_DECK_LENSES))
        blueprint_groups.append(_make_group(EXPERIMENT_BLUEPRINT_TRACK, slug, f"KillTest·{title}", brief, pack, EXPERIMENT_BLUEPRINT_LENSES))
        if len(writing_groups) < 8:
            writing_groups.append(_make_group(PAPER_WRITING_TRACK, slug, f"论文素材·{title}", brief, pack, PAPER_WRITING_LENSES))

    # 近期论文群组会精读 Deck（最多 4 组，每组 12 篇）
    paper_batch_size = min(12, len(eligible))
    for b_idx in range(4):
        start = (b_idx * paper_batch_size) % len(eligible)
        batch = (eligible[start:] + eligible[:start])[:paper_batch_size]
        pack = tuple(r["id"] for r in batch)
        if len(pack) < 4:
            continue
        brief = (
            f"专题：最新顶会/arXiv 论文群组会精读报告（第 {b_idx + 1} 批，Window W{window_id}）\n"
            f"用户聚焦：{policy['custom_focus'] or '城市建模与 Coding World Model'}"
        )
        slide_groups.append(_make_group(
            SLIDE_DECK_TRACK, f"papers_W{window_id}_b{b_idx + 1}", f"新论文组会Deck #{b_idx + 1}", brief, pack, SLIDE_DECK_LENSES,
        ))

    # 活跃课题论文写作素材包
    eligible_ids = {r["id"] for r in eligible}
    for proj in sorted(projects.values(), key=lambda item: item.id)[:6]:
        if not getattr(proj, "active", True):
            continue
        if allowed_set and proj.id not in allowed_set:
            continue
        pids = tuple(p for p in attached.get(proj.id, ()) if p in eligible_ids)[:target_n]
        if len(pids) < 2:
            continue
        slug = f"proj_{file_key_fn(proj.id)}"
        brief = f"课题：{proj.title}\n研究目标：{str(getattr(proj, 'objective', '') or '')[:1200]}"
        writing_groups.append(_make_group(
            PAPER_WRITING_TRACK, slug, f"课题写作·{proj.title[:50]}", brief, pids, PAPER_WRITING_LENSES, project=proj,
        ))

    ordered_groups = _interleave_groups([slide_groups, blueprint_groups, writing_groups])
    return [task for group in ordered_groups for task in group]


def _render_studio_index(manifest: dict[str, Any]) -> str:
    items = manifest.get("items") or []
    lines = [
        "# 科研交付工坊总索引（PPT / Kill Test 蓝图 / 论文写作素材）",
        "",
        f"- 更新时间：`{manifest.get('updated_at', '')}` · 累计交付：**{len(items)}** 份",
        "",
    ]
    for track, heading in (
        (SLIDE_DECK_TRACK, "## 1. 组会 PPT 讲稿与 Slide Deck（`slide_decks/`）"),
        (EXPERIMENT_BLUEPRINT_TRACK, "## 2. Kill Test 实验蓝图与代码骨架（`experiment_blueprints/`）"),
        (PAPER_WRITING_TRACK, "## 3. 顶会论文写作素材库（`paper_writing_kits/`）"),
    ):
        matched = [x for x in items if x.get("track") == track]
        lines.extend([heading, ""])
        if not matched:
            lines.append("- （暂无交付）")
        else:
            for entry in reversed(matched[-30:]):
                lines.append(f"- [{entry.get('title', entry.get('path'))}](../{entry.get('path')}) · `{entry.get('at', '')}`")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def handle_studio_delivery(
    out_dir: str | Path,
    task_id: str,
    track: str,
    rel_path: str,
    title: str,
) -> None:
    """记录三大科研工坊产出并更新 STUDIO_INDEX.md（绝不向提案池写入）。"""
    if track not in STUDIO_TRACKS:
        return
    studio_dir = Path(out_dir) / STUDIO_SUBDIR
    studio_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = studio_dir / MANIFEST_FILE
    manifest = read_json_object(manifest_path) or {"version": 1, "items": []}
    items = [x for x in (manifest.get("items") or []) if isinstance(x, dict)]
    if not any(x.get("path") == rel_path for x in items):
        items.append({
            "task_id": task_id,
            "track": track,
            "title": title,
            "path": rel_path,
            "at": _now_iso(),
        })
    manifest = {"version": 1, "updated_at": _now_iso(), "items": items[-400:]}
    atomic_json_write(manifest_path, manifest)
    atomic_text_write(studio_dir / INDEX_FILE, _render_studio_index(manifest))
