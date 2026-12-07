"""汇总课题依据，审计执行工作区的交接条件，并生成交接文档。"""
from __future__ import annotations

import json
import math
import re

from skills._research_habits import dispatch, entries, project_shelf, read_only, table, text

SKILL_NAME = "workspace_handoff"
SKILL_VERSION = "1.0.0"

_CITATION = re.compile(
    r"(?<![a-z0-9])(?:arxiv(?:\.org/abs/|\s*:)|doi\s*:|10\.\d{4,9}/[^\s]+)|\[\d+\]|"
    r"\b[A-Z][\w-]+\s+et\s+al\.?[, ]+\(?20\d{2}|\([A-Z][\w-]+,?\s+20\d{2}\)|"
    r"《[^》]+》", re.I,
)
_METRIC_FREEZE = re.compile(
    r"\bmetric[s]?[ _-]*(?:freeze|contract)|\bfrozen[ _-]*metric[s]?\b|\bmetrics\.md\b|"
    r"指标(?:已)?冻结|冻结(?:评估)?指标|(?:评估|评价)指标契约", re.I,
)
_UNFROZEN = re.compile(
    r"(?:未|待|尚未|还没)(?:冻结(?:评估)?指标|完成指标冻结)|指标(?:尚未|未|待)冻结|"
    r"\b(?:no|missing|pending)\s+(?:metric freeze|frozen metrics?|metric contract)\b", re.I,
)
_PLACEHOLDER_STEP = re.compile(r"(?:todo|tbd|待定|稍后处理|后续跟进|继续研究|无|none)[.!。]?", re.I)
_SOURCE_LABELS = dict(shelf_papers="课题文献架", approved_plans="已批计划",
                      latest_matrices="论文矩阵", latest_validations="Idea 验证")


def _strings(value):
    return [item for entry in entries(value) if (item := text(entry))]


def _steps(value):
    steps = []
    for entry in entries(value):
        if isinstance(entry, dict):
            title = text(entry.get("title"))
            fields = [title, text(entry.get("instructions"))]
            if output := text(entry.get("output")):
                fields.append(f"产出 {output}")
            if acceptance := text(entry.get("acceptance")):
                fields.append(f"验收 {acceptance}")
            entry = "。".join(filter(None, fields)) if title else ""
        line = text(entry)
        if line and not _PLACEHOLDER_STEP.fullmatch(line):
            steps.append(line)
    return list(dict.fromkeys(steps))


def _project_detail(project_id):
    from app.backend.research_projects import ProjectStorageError, ProjectStore, identifier
    from app.backend.tasks import TaskStore
    from workflows.history import RunHistory

    identifier(project_id)
    store = ProjectStore()
    with read_only(store.path) as conn:
        project = store.read(conn, project_id)
        links = [dict(row) for row in conn.execute(
            "SELECT * FROM project_tasks WHERE project_id = ? ORDER BY linked_at, task_id", (project_id,),
        )]
    tasks = TaskStore(read_only=True)
    history = RunHistory(read_only=True)
    for link in links:
        try:
            task_id = identifier(link["task_id"])
            title, linked_at = link["title_at_link"], link["linked_at"]
            if (not isinstance(title, str) or not 1 <= len(title) <= 300
                    or type(linked_at) not in (int, float) or not math.isfinite(linked_at)):
                raise ValueError("关联内容无法判读")
        except (KeyError, ValueError) as exc:
            raise ProjectStorageError("项目的任务关联损坏") from exc
        link.update(state="available", task=None, run_state="not_checked", latest_run=None)
        try:
            task = tasks.get(task_id)
            if task["source_status"] == "unavailable" or task.get("plan_status") == "unavailable":
                raise ProjectStorageError("任务的已登记论文来源损坏")
            link["task"] = task
        except KeyError:
            link.update(state="missing", reason="原任务已不存在；保留关联时的标题。")
            continue
        except Exception as exc:
            link.update(state="unavailable", reason=f"任务读取失败：{exc}")
            continue
        try:
            page = history.for_task(task_id, limit=1)
            link.update(run_state="ok", run_count=page["total"], latest_run=next(iter(page["runs"]), None))
        except Exception as exc:
            link.update(run_state="unavailable", run_reason=f"运行账本读取失败：{exc}")
    return dict(project, tasks=links)


def _approved_plans(project_id):
    from app.backend.research_plans import _row
    from app.backend.research_projects import ProjectStore

    with read_only(ProjectStore().path) as conn:
        return [_row(row) for row in conn.execute(
            "SELECT * FROM research_plans WHERE project_id = ? AND state = 'approved' ORDER BY created_at DESC, id",
            (project_id,),
        )]


def _matrices(project_id):
    from core.paths import data_path
    from reading.matrix import _decode_snapshot, _matrix_mode, _synthesis_points

    with read_only(data_path("assistant_state.db")) as conn:
        rows = conn.execute("""
            SELECT matrix_id, project_id, title, paper_ids_json, dimensions_json, model, created_at,
                   CAST(matrix_json AS BLOB)
            FROM paper_matrices WHERE project_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 3
        """, (project_id,))
        summaries = []
        for mid, pid, title, ids, dimensions, model, created_at, raw in rows:
            paper_ids, keys = json.loads(ids), json.loads(dimensions)
            if not text(mid) or not isinstance(paper_ids, list) or not isinstance(keys, list):
                raise ValueError("论文矩阵摘要结构损坏")
            snapshot = _decode_snapshot(raw)
            points = _synthesis_points(snapshot)
            summaries.append(dict(matrix_id=mid, project_id=pid, title=title, paper_ids=paper_ids,
                                  dimensions=keys, model=model, created_at=created_at,
                                  mode=_matrix_mode(snapshot.get("mode"), model, points),
                                  has_synthesis=bool(points), synthesis_count=len(points)))
        return summaries


def _validations(project_id):
    from core.paths import data_path

    with read_only(data_path("assistant_state.db")) as conn:
        # 当前历史列表仅按全库时间排序，课题 ID 保存在完整报告中。
        rows = conn.execute("""
            SELECT id, summary, report FROM idea_validations
            WHERE CASE WHEN json_valid(report) THEN json_extract(report, '$.project_id') END = ?
            ORDER BY created_at DESC, id DESC LIMIT 3
        """, (project_id,))
        validations = []
        for row in rows:
            summary, report = json.loads(row["summary"]), json.loads(row["report"])
            if (not isinstance(summary, dict) or not text(summary.get("validation_id"))
                    or summary["validation_id"] != row["id"] or not isinstance(report, dict)):
                raise ValueError("Idea 验证摘要结构损坏")
            validations.append(dict(summary, project_id=project_id, kill_test=report.get("kill_test")))
        return validations


def _project_snapshot(project_id):
    snapshot = dict(project_id=project_id or None, state="not_requested", project=None,
                    shelf_papers=[], approved_plans=[], latest_matrices=[], latest_validations=[],
                    unavailable_sources=[])
    if not project_id:
        return snapshot
    try:
        snapshot["project"] = _project_detail(project_id)
        snapshot["state"] = "available"
    except (KeyError, LookupError, ValueError):
        snapshot["state"] = "missing"
    except Exception:
        snapshot["state"] = "unavailable"
    if snapshot["state"] != "available":
        return snapshot

    for name, loader in (("shelf_papers", project_shelf), ("approved_plans", _approved_plans),
                         ("latest_matrices", _matrices), ("latest_validations", _validations)):
        try:
            snapshot[name] = loader(project_id)
        except Exception:
            snapshot["unavailable_sources"].append(name)
    return snapshot


def _metric_declared(specs, notes, plans):
    evidence = [*specs, notes]
    for plan in plans:
        body = plan.get("body") or {}
        evidence.extend([text(body.get("rationale")), *_steps(body.get("steps"))])
    return any(_METRIC_FREEZE.search(_UNFROZEN.sub(" ", value)) for value in evidence)


def _audit(title, objective, workspace, specs, next_steps, notes, snapshot):
    plan = bool(snapshot["approved_plans"])
    checks = (
        ("project_identity", "课题身份", bool(title and objective), "补全课题标题与研究目标。"),
        ("literature_base", "文献底座", bool(snapshot["shelf_papers"] or _CITATION.search(notes)),
         "在课题文献架纳入相关论文，或在备注中记录可定位的论文引用。"),
        ("approved_plan_or_spec", "计划或冻结规格", plan or bool(specs), "提供已批准的计划或冻结规格。"),
        ("metric_freeze_declared", "指标冻结", _metric_declared(specs, notes, snapshot["approved_plans"]),
         "记录指标冻结契约、版本与哈希。"),
        ("workspace_and_compute_target", "工作区与算力", bool(workspace), "指定执行工作区路径。"),
        ("next_actionable_steps", "下一步动作", bool(next_steps), "列出下一步的具体操作与验收产出。"),
    )
    checklist = {key: dict(label=label, passed=passed, message=message if not passed else "已满足")
                 for key, label, passed, message in checks}
    score = round(100 * sum(item["passed"] for item in checklist.values()) / len(checklist))
    blockers = []
    if not checklist["project_identity"]["passed"]:
        blockers.append(checklist["project_identity"]["message"])
    if score < 40:
        blockers.append("交接完备度低于 40/100，须补齐执行前置条件。")
    warnings = [item["message"] for key, item in checklist.items() if key != "project_identity" and not item["passed"]]
    if snapshot["state"] in {"missing", "unavailable"}:
        warnings.append("指定课题无法读取，交接内容依据本次提供的信息。")
    if snapshot["unavailable_sources"]:
        sources = "、".join(_SOURCE_LABELS[key] for key in snapshot["unavailable_sources"])
        warnings.append(f"以下快照无法读取或已损坏：{sources}。")
    status = "fail" if blockers else "warn" if warnings else "pass"
    return checklist, score, blockers, warnings, status


def _render(manifest, snapshot, checklist, score, blockers, warnings, notes, status):
    lines = [
        "# 工作区交接文档（Handoff Pack）", "",
        "## 1. 课题定位与越界红线", "",
        f"- 课题 **{manifest['project_title'] or '待补充'}**",
        f"- 目标 {manifest['objective'] or '待补充'}",
        f"- 范围红线 {manifest['split_boundary'] or '尚未声明'}",
        "", "## 2. 文献底座与前期分析快照", "",
    ]
    lines.append(f"- 课题文献架 {len(snapshot['shelf_papers'])} 篇")
    for paper in snapshot["shelf_papers"]:
        lines.append(f"  - {paper.get('title') or paper.get('title_at_add')}（`{paper['paper_id']}`）")
    lines.append(f"- 论文矩阵 {len(snapshot['latest_matrices'])} 份")
    for matrix in snapshot["latest_matrices"]:
        lines.append(f"  - {matrix.get('title') or '论文矩阵'}（`{matrix.get('matrix_id', '')}`）")
    lines.append(f"- Idea 验证 {len(snapshot['latest_validations'])} 份")
    for validation in snapshot["latest_validations"]:
        lines.append(f"  - {validation.get('title') or 'Idea 验证'}（`{validation.get('validation_id', '')}`）"
                     f" {validation.get('verdict') or ''}")
    if notes:
        lines.extend(["", notes])
    lines.extend(["", "## 3. 冻结规格与已批计划", ""])
    lines.extend(f"- 冻结规格 {spec}" for spec in manifest["frozen_specs"])
    for plan in snapshot["approved_plans"]:
        lines.append(f"- 已批计划 `{plan['id']}` · 修订 {plan['revision']}")
    if not (manifest["frozen_specs"] or snapshot["approved_plans"]):
        lines.append("- 待提供冻结规格或已批准计划。")
    lines.extend(["", "## 4. 完备性体检与未闭环提醒", "", f"**{status} · {score}/100**", ""])
    lines.extend(table(["关卡", "状态", "说明"],
                       ([item["label"], "通过" if item["passed"] else "待补齐", item["message"]]
                        for item in checklist.values())))
    lines.extend(["", *(f"- **阻断** {message}" for message in blockers),
                  *(f"- **提醒** {message}" for message in warnings)])
    lines.extend([
        "", "## 5. 目标工作区与算力环境", "",
        f"- 工作区 `{manifest['target_workspace'] or '待指定'}`",
        f"- 算力环境 `{manifest['compute_target']}`",
        "", "## 6. 下一工作区立刻执行的 3 步验收动作", "",
    ])
    actions = manifest["next_steps"]
    templates = ("确认目标路径和运行环境可用，记录依赖与算力信息。",
                 "在工作区定位冻结规格和评估脚本，记录版本或哈希。",
                 "运行最小验收样例，保存输出、日志和通过条件。")
    lines.extend(f"{index + 1}. {actions[index] if index < len(actions) else '建议验收 · ' + template}"
                 for index, template in enumerate(templates))
    if len(actions) > 3:
        lines.extend(["", "### 后续已登记动作", "", *(f"- {step}" for step in actions[3:])])
    return "\n".join(lines) + "\n"


def run(*, project_id=None, project_title=None, objective=None, target_workspace=None,
        compute_target="local", frozen_specs=None, split_boundary=None, next_steps=None, notes=None):
    """用现有课题快照与调用方信息生成交接内容。"""
    snapshot = _project_snapshot(text(project_id))
    project = snapshot["project"] or {}
    title = text(project_title) or text(project.get("title"))
    goal = text(objective) or text(project.get("objective"))
    workspace, notes = text(target_workspace), text(notes)
    specs = _strings(frozen_specs)
    steps = _steps(next_steps)
    if not steps and snapshot["approved_plans"]:
        plan = snapshot["approved_plans"][0]
        steps = _steps((plan.get("body") or {}).get("steps"))
    checklist, score, blockers, warnings, status = _audit(title, goal, workspace, specs, steps, notes, snapshot)
    manifest = dict(
        schema_version=1, filename="HANDOFF.md", project_id=snapshot["project_id"],
        project_title=title, objective=goal, split_boundary=text(split_boundary),
        target_workspace=workspace, compute_target=text(compute_target) or "local",
        frozen_specs=specs, next_steps=steps, notes=notes,
        approved_plan_ids=[plan["id"] for plan in snapshot["approved_plans"]],
        shelf_paper_ids=[paper["paper_id"] for paper in snapshot["shelf_papers"]],
        matrix_ids=[matrix["matrix_id"] for matrix in snapshot["latest_matrices"]],
        validation_ids=[validation["validation_id"] for validation in snapshot["latest_validations"]],
        status=status, readiness_score=score,
    )
    summary = f"**工作区交接 · {status} · {score}/100**"
    if blockers or warnings:
        summary += "\n\n" + "\n".join(f"- {message}" for message in [*blockers, *warnings])
    signal = {"hint": (blockers or warnings)[0]} if status != "pass" else {}
    return dict(status=status, readiness_score=score, blockers=blockers, warnings=warnings, checklist=checklist,
                project_snapshot=snapshot, handoff_manifest=manifest,
                handoff_markdown=_render(manifest, snapshot, checklist, score, blockers, warnings, notes, status),
                summary_markdown=summary, **signal)


METADATA = {
    "description": "审计课题交接条件，并生成 HANDOFF.md 文本与结构化清单。",
    "version": SKILL_VERSION,
    "inputs": {
        key: {"type": kind, "required": False, "description": description}
        for key, kind, description in (
            ("project_id", "str", "当前科研课题 ID"), ("project_title", "str", "课题标题"),
            ("objective", "str", "本轮研究目标"), ("target_workspace", "str", "执行工作区路径"),
            ("compute_target", "str", "执行算力环境，默认 local"),
            ("frozen_specs", "list", "已冻结规格的路径或标题"), ("split_boundary", "str", "课题范围红线"),
            ("next_steps", "list", "有明确产出或验收条件的下一步操作"), ("notes", "str", "论文引用及补充备注"),
        )
    },
    "outputs": {"type": "dict", "description": "完备度门槛、项目快照、清单和交接 Markdown"},
    "notes": "本地课题数据不可读时保留本次提供的信息。",
}


def _dispatch(**kwargs):
    return dispatch(SKILL_NAME, run, METADATA["inputs"], kwargs)


def register(router):
    router.register(SKILL_NAME, _dispatch, METADATA)
