"""课题工作流预设与精选学术插件目录。"""
from __future__ import annotations

import importlib.util
import json
import re
import sqlite3

from fastapi import HTTPException

from app.backend import research_projects
from core.paths import data_path

_SCOOP = "scoop_and_abc_design"
_PREREGISTER = "preregister_experiment_gate"
_METRICS = "metric_freeze_and_human_eval"
_HANDOFF = "workspace_handoff_pack"

_STAGE_WORKFLOWS = {
    "idea_review": _SCOOP, "scoping": _SCOOP, "discovery": _SCOOP, "literature": _SCOOP,
    "design": _PREREGISTER, "plan": _PREREGISTER, "experiment": _PREREGISTER,
    "evaluation": _METRICS, "analysis": _METRICS,
    "writing": _HANDOFF, "submission": _HANDOFF, "rebuttal": _HANDOFF, "handoff": _HANDOFF,
}

# 名称、标题、按钮、图标、习惯、产物、人工闸门、课题聊天起句。
_PLAYBOOKS = (
    (_SCOOP, "竞品防撞车与 A/B/C 路线", "防撞车与路线", "🛡️",
     "立项前先核对最接近的先行研究，再由研究者拍板主路线。",
     "产出防撞车红线、三条候选路线和审批后的技术规格骨架。", True,
     "请先和我核对先行研究的重叠证据，再讨论 A/B/C 路线和论文拆分边界。"),
    (_PREREGISTER, "实验预注册与红线冻结", "预注册实验", "📋",
     "先确认零真值泄漏、切分隔离和公平基线，再开跑。",
     "产出实验矩阵、消融与止损方案，人工冻结后生成本地和 GPU 运行清单。", True,
     "请帮我审查真值泄漏、数据切分和基线预算，并列出冻结前需要我确认的实验设置。"),
    (_METRICS, "指标冻结与人工盲评", "冻结指标与盲评", "📏",
     "用失败反例质疑代理指标，再配合平衡盲评验证主张。",
     "产出带哈希的指标规格、A/B 盲评任务包和论文方法段落。", False,
     "请先质疑单一代理指标，建议一组精简主指标，并与我确认盲评方法和质检规则。"),
    (_HANDOFF, "跨工作区工程交接", "生成交接包", "📦",
     "研究决策与算力执行分开，交接时随附证据和验收条件。",
     "汇总已知材料、冻结决策及阻塞项，生成交接文档和首次启动提示。", False,
     "请和我核对交接材料、未解决阻塞项，以及本地与远程 GPU 的工作边界。"),
)

_PLUGIN_GROUPS = (
    ("habit_gates", "🧭 个人科研习惯插件", (
        ("metric_freeze", "指标冻结", "审计候选指标并生成带哈希的冻结规格。",
         "title=鲁棒性对照 primary_metrics=准确率 seeds=3"),
        ("human_eval_kit", "人工盲评", "生成平衡盲评任务和质检题，或分析已收评分的一致性。",
         'mode=generate title=对照盲评 methods=["Ours","Baseline"] n_items=20'),
        ("scoop_audit", "竞品防撞车", "核对已知竞品与课题构想的重叠，整理差异化风险。",
         "idea_title=跨域检索 our_idea=稀疏与稠密检索结合"),
        ("workspace_handoff", "工作区交接", "汇总课题材料并检查交接完整性。",
         "project_title=跨域检索 target_workspace=./repo compute_target=local"),
    )),
    ("verification_math", "🔬 确定性校验与计算", (
        ("sympy_solve", "符号方程求解", "求方程或方程组的精确解及 LaTeX 表示。", "equation=x**2-4"),
        ("sympy_calculus", "符号微积分", "求导、积分或计算极限。", "expression=x**3 operation=diff"),
        ("statsmodels_analysis", "统计建模", "执行回归或时间序列分析，提取模型统计量。",
         "mode=ols y=[1,3,4,6] x=[0,1,2,3]"),
        ("python_sandbox", "Python 沙箱", "运行小型计算或复现实验代码。", "code=print(sum(range(10)))"),
        ("citation_check", "引用规则核查", "检查文本中的引文、数字和链接是否自洽。",
         "text=参见https://arxiv.org/abs/1706.03762"),
        ("paper_evidence_audit", "论文证据审计", "核对论文宣称、证据和待复核项。", "path=./draft.md"),
    )),
    ("literature_artifacts", "📚 文献与论文制品", (
        ("arxiv_search", "arXiv 检索", "按研究主题检索 arXiv 预印本。", "retrieval augmented generation"),
        ("semantic_scholar", "Semantic Scholar", "检索论文元数据或读取引文与参考文献。",
         "action=get paper_id=arxiv:1706.03762"),
        ("citation_network", "引用网络", "从种子论文追踪参考文献和引用关系。",
         'seeds=["arxiv:1706.03762"] depth=1'),
        ("bibtex_manager", "BibTeX 管理", "合并、去重及规范化参考文献条目。", "input=./refs.bib dedupe=true"),
        ("experiment_compare", "实验结果对比", "抽取并对齐论文实验表格与指标。", 'papers=["a.pdf","b.pdf"]'),
        ("experiment_viz", "实验可视化", "将实验数据绘成图表。", "input=./metrics.csv x=epoch y=accuracy"),
        ("latex_compile", "LaTeX 编译", "编译论文源文件并返回诊断。", "source=./paper.tex"),
    )),
)
_PLUGIN_DEPENDENCIES = {
    "statsmodels_analysis": (("statsmodels",), ("numpy",), ("pandas",)),
    "sympy_solve": (("sympy",),),
    "sympy_calculus": (("sympy",),),
    "experiment_viz": (("matplotlib", "PIL"),),
}

_ARXIV_ID = re.compile(r"(?:arxiv:)?(\d{4}\.\d{4,5}(?:v\d+)?|[a-z][\w.-]*/\d{7}(?:v\d+)?)", re.I)
_METRIC_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?(?:候选指标|主指标|评价指标|primary metrics)[ \t]*[:：][ \t]*(\S[^\n]*)",
                          re.I | re.M)


def _read_source(sources, name, read, *args):
    try:
        value = read(*args)
    except (ImportError, OSError, sqlite3.Error, LookupError, TypeError, ValueError, AttributeError, RuntimeError):
        sources[name] = "unavailable"
        return None
    sources[name] = "ok"
    return value


def _shelf(conn, pid):
    from app.backend.project_papers import PaperShelfStore

    return [paper for paper in PaperShelfStore._rows(conn, pid) if paper["state"] == "active"]


def _directions(conn, pid):
    from app.backend.project_directions import _row

    row = conn.execute("SELECT * FROM project_directions WHERE project_id=? AND status='active'", (pid,)).fetchone()
    return _row(row)["body"]["directions"] if row is not None else []


def _plan(conn, pid):
    from app.backend.research_plans import _row

    row = conn.execute(
        """SELECT * FROM research_plans WHERE project_id=? AND state IN ('approved', 'draft')
           ORDER BY (state='approved') DESC, created_at DESC, rowid DESC LIMIT 1""", (pid,),
    ).fetchone()
    return _row(row) if row is not None else None


def _matrix(pid):
    from app.backend.research_plans import _read_only
    from reading.matrix import _decode_snapshot, _matrix_mode, _synthesis_points

    with _read_only(data_path("assistant_state.db")) as conn:
        rows = conn.execute(
            """SELECT title, model, CAST(matrix_json AS BLOB) FROM paper_matrices
               WHERE project_id=? ORDER BY created_at DESC, rowid DESC LIMIT 100""", (pid,),
        )
        invalid_snapshot = False
        for title, model, raw in rows:
            try:
                snapshot = _decode_snapshot(raw)
            except (TypeError, ValueError):
                invalid_snapshot = True
                continue
            points = _synthesis_points(snapshot)
            if points and _matrix_mode(snapshot.get("mode"), model, points) != "extractive_preview":
                return title, points
        if invalid_snapshot:
            raise ValueError("课题比较矩阵快照无法读取")
    return None


def _validation(pid):
    from app.backend.research_plans import _read_only, decode

    # 红队历史的公开列表未按课题筛选。直接读取已关联的快照，兼容旧版 JSON 关联。
    with _read_only(data_path("assistant_state.db")) as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(idea_validations)")}
        linked = "CASE WHEN json_valid(report) THEN json_extract(report, '$.project_id') END"
        if "project_id" in columns:
            linked = f"coalesce(nullif(project_id, ''), {linked})"
        row = conn.execute(
            f"SELECT report FROM idea_validations WHERE {linked}=? ORDER BY created_at DESC, id DESC LIMIT 1",
            (pid,),
        ).fetchone()
    if row is None:
        return None
    report = decode(row["report"])
    if not isinstance(report, dict):
        raise ValueError("红队报告须为对象")
    return {
        key: str(report.get(key) or "").encode("utf-8", "replace").decode()
        for key in ("title", "verdict", "verdict_summary")
    }


def _paper_reference(paper):
    reference = {"title": " ".join(paper["title_at_add"].split())[:240]}
    arxiv = _ARXIV_ID.fullmatch(paper["paper_id"])
    if arxiv:
        reference["arxiv_id"] = arxiv[1]
    return reference


def _preset_response(project, conn):
    pid, title, stage = project["id"], project["title"], project["stage"]
    objective = project.get("objective") or project.get("goal") or ""
    sources = {"project": "ok"}
    papers = _read_source(sources, "papers", _shelf, conn, pid) or []
    directions = _read_source(sources, "directions", _directions, conn, pid) or []
    plan = _read_source(sources, "plans", _plan, conn, pid)
    matrix = _read_source(sources, "matrices", _matrix, pid)
    validation = _read_source(sources, "validations", _validation, pid)

    paper_references = [_paper_reference(paper) for paper in papers[:8]]
    paper_notes = "\n".join(
        f"{paper['title']} (arXiv:{paper['arxiv_id']})" if "arxiv_id" in paper else paper["title"]
        for paper in paper_references
    )
    direction_notes = "；".join(f"{d['tag']}（{d['description'][:120]}）" for d in directions)
    plan_notes, frozen_specs, metric_sources = "", [], [objective]
    if plan:
        body = plan["body"]
        approved = plan["state"] == "approved"
        label = "已批计划" if approved else "未批准的计划草稿"
        if approved:
            frozen_specs.append(f"{label} {plan['id']} · 修订 {plan['revision']}")
        steps = body["steps"]
        plan_notes = f"{label}：{body['rationale'][:400]}\n" + "\n".join(
            f"- {step['title'][:100]}：{step['instructions'][:160]}，验收：{step['acceptance'][:100]}"
            for step in steps[:3]
        )
        metric_sources.extend([body["rationale"], *(step["instructions"] for step in steps)])
    evidence = []
    if matrix:
        matrix_title, points = matrix
        evidence.append(f"文献矩阵《{matrix_title[:120]}》：" + "；".join(point[:180] for point in points[:5]))
    if validation:
        verdict = validation.get("verdict_summary") or validation.get("verdict") or "待核对"
        evidence.append(f"红队报告《{validation['title'][:120]}》：{verdict[:320]}")
    if paper_notes:
        evidence.append("文献架（候选对照线索）\n" + paper_notes)
    if direction_notes:
        evidence.append("当前方向：" + direction_notes)

    context = "\n\n".join(filter(None, (plan_notes, *evidence)))
    project_context = f"课题：{title}\n阶段：{stage}\n状态：{project['status']}\n目标：{objective}"
    method = f"{objective}\n当前方向：{direction_notes}" if direction_notes else objective
    metric_match = next((match for source in metric_sources if (match := _METRIC_LINE.search(source))), None)
    metrics = metric_match[1].strip() if metric_match else ""
    challenge = "直接用单一像素/表面一致性指标来评价是否足够？"
    parameters = {
        _SCOOP: dict(idea_title=title, our_idea=method,
                     search_query=directions[0]["lanes"][0]["query_en"] if directions else title,
                     competitors_notes=json.dumps(paper_references, ensure_ascii=False, indent=2) if paper_references else "",
                     project_id=pid),
        _PREREGISTER: dict(idea_title=title, method_summary=method, dataset_and_baselines=context,
                           proposed_metrics=metrics, seeds=3, project_id=pid),
        _METRICS: dict(title=title, proposed_metrics=metrics,
                       challenge_question="\n\n".join(filter(None, (challenge, project_context, context))),
                       methods=["Ours", "Baseline"], items="", n_items=20, seeds=3, project_id=pid),
        _HANDOFF: dict(project_id=pid, project_title=title, objective=objective, frozen_specs=frozen_specs,
                       target_workspace="", compute_target="local", split_boundary="", notes="\n\n".join(evidence)),
    }
    recommended = _STAGE_WORKFLOWS.get(stage, _SCOOP)
    presets = [
        dict(workflow=name, title=heading, short_label=label, icon=icon, habit_origin=habit, description=description,
             has_human_gate=gate, recommended=name == recommended, params=parameters[name],
             chat_starter_prompt="\n\n".join(filter(None, (starter, project_context, context))))
        for name, heading, label, icon, habit, description, gate, starter in _PLAYBOOKS
    ]
    return dict(status="ok", project_id=pid, project_title=title, stage=stage, recommended_workflow=recommended,
                context_summary=dict(papers_count=len(papers), has_plan=bool(plan),
                                     has_matrix=bool(matrix), has_validation=bool(validation), sources=sources),
                presets=presets)


def _registered_plugins():
    from app.backend.chat import _skill_registry

    registry = _skill_registry()
    return set(registry.list_skills()) if registry is not None else set()


def _dependency_present(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, OSError, ValueError):
        return False


def _plugin_available(name, registered):
    return name in registered and all(
        any(_dependency_present(module) for module in alternatives)
        for alternatives in _PLUGIN_DEPENDENCIES.get(name, ())
    )


def register_playbook_preset_routes(app):
    @app.get("/api/research-projects/{project_id}/playbook-presets")
    def project_playbook_presets(project_id: str):
        try:
            pid = research_projects.identifier(project_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        try:
            from app.backend.research_plans import _read_only

            path = data_path("research_projects.db")
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise research_projects.ProjectStorageError("项目库须为普通文件")
            with _read_only(path) as conn:
                conn.execute("BEGIN")
                project = research_projects.ProjectStore.read(conn, pid)
                return _preset_response(project, conn)
        except FileNotFoundError as exc:
            raise HTTPException(404, "科研项目不存在") from exc
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from exc
        except (OSError, sqlite3.Error) as exc:
            raise HTTPException(503, "科研项目不可用：" + str(exc)) from exc

    @app.get("/api/academic-plugins/catalog")
    def academic_plugin_catalog():
        registered = _registered_plugins()
        groups = [
            dict(id=group, title=label, plugins=[
                dict(name=name, label=plugin_label, description=description, example_cmd=f"/{name} {args}",
                     group=group, is_habit=group == "habit_gates", available=_plugin_available(name, registered))
                for name, plugin_label, description, args in plugins
            ])
            for group, label, plugins in _PLUGIN_GROUPS
        ]
        return {"status": "ok", "groups": groups}
