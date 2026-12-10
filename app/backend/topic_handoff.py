"""将保存的探索报告交给现有行动计划及任务受理流程。"""
import re

from app.backend.research_plans import PlanStore

_ZH = {
    "report": "探索报告", "budget": "资源上限", "queries": "已有检索词",
    "search": "先确定研究对象、目标任务及可靠的检索术语。",
    "scope": "核定问题与检索范围", "scope_output": "研究问题及覆盖记录",
    "scope_check": "记录检索式、来源、同任务文献和仍缺的资料。",
    "survey": "先核对同任务证据、数据和基线，再决定是否起草预实验。",
    "default_gap": "找到可获得的同任务数据或对象、可复现基线及原始评测协议。",
    "gap": "补证据", "gap_output": "来源定位与核对结果",
    "gap_check": "给出可复核出处，记录不适用的条件与尚未解决的缺口。",
    "split": "核对数据与切分", "split_output": "数据清单、许可与冻结的划分",
    "split_check": "划分符合任务条件，预处理与调参使用的范围已核对，泄漏风险有记录。",
    "baseline": "冻结对照与评价口径", "baseline_output": "基线、控制变量和指标定义",
    "step": "预实验步骤", "step_output": "参数、原始日志与观察",
    "step_check": "保留实际运行条件、资源消耗和偏差，记录无法完成的项。",
}
_EN = {
    "report": "Exploration report", "budget": "Resource limit", "queries": "Search phrases used",
    "search": "Define the research object, task, and suitable search terms.",
    "scope": "Verify the question and search coverage", "scope_output": "Research question and search record",
    "scope_check": "Record the queries, sources, same-task literature, and missing material.",
    "survey": "Verify same-task evidence, data, and baselines before drafting a pilot.",
    "default_gap": "Locate accessible data or objects, reproducible baselines, and the original evaluation protocol.",
    "gap": "Fill evidence gap", "gap_output": "Source references and verification notes",
    "gap_check": "Give reproducible references and record inapplicable conditions and unresolved gaps.",
    "split": "Verify data and splits", "split_output": "Data inventory, permissions, and frozen splits",
    "split_check": "Check the split, preprocessing, and tuning scope against the task and record leakage risks.",
    "baseline": "Freeze controls and evaluation", "baseline_output": "Baselines, controls, and metric definitions",
    "step": "Pilot step", "step_output": "Parameters, raw logs, and observations",
    "step_check": "Record run conditions, resources used, deviations, and any steps left incomplete.",
}


def _step(title, instructions, output, acceptance):
    return dict(title=title, instructions=instructions, output=output,
                acceptance=acceptance, workflow="manual")


def _survey_steps(question, report, labels):
    queries = " / ".join(report["queries"])
    scope = f"{labels['queries']} · {queries}" if queries else labels["search"]
    steps = [_step(labels["scope"], f"{question}\n{scope}"[:1200], labels["scope_output"], labels["scope_check"])]
    gaps = report["gaps"] or [labels["default_gap"]]
    steps.extend(_step(f"{labels['gap']} {index}", gap, labels["gap_output"], labels["gap_check"])
                 for index, gap in enumerate(gaps, 1))
    return steps


def _pilot_steps(pilot, labels):
    steps = [
        _step(labels["split"], pilot["data_and_split"], labels["split_output"], labels["split_check"]),
        _step(labels["baseline"], pilot["baseline_and_controls"], labels["baseline_output"], pilot["primary_metric"]),
    ]
    steps.extend(_step(f"{labels['step']} {index}", instruction, labels["step_output"], labels["step_check"])
                 for index, instruction in enumerate(pilot["steps"], 1))
    return steps


def adopt_report(report, *, direction_index=None, project_id=None, project_revision=None):
    directions = report["directions"]
    if direction_index is None and directions:
        direction_index = 0
    if direction_index is not None and not 0 <= direction_index < len(directions):
        raise ValueError("所选方向不存在")
    direction = directions[direction_index] if direction_index is not None else None
    question = direction["question"] if direction else report["topic"]
    labels = _ZH if re.search(r"[\u3400-\u9fff]", question) else _EN
    direct = {item["evidence_id"] for item in report["findings"] if item["scope"] == "direct"}
    pilot = (report["experiment"] if report["status"] == "pilot" and direction_index == 0
             and direct.intersection(direction["evidence_ids"]) else None)
    title = " ".join(question.split())[:120].rstrip()
    objective = "\n".join([question, *(direction[key] for key in ("hypothesis", "competing_explanation")
                                       if direction)])[:3000]
    trace = f"{labels['report']} · {report['title']}"
    if direction and direction["evidence_ids"]:
        trace += " · " + "、".join(direction["evidence_ids"])
    rationale = trace
    if direction:
        rationale += "\n" + direction["why_now"][:400]
    if pilot:
        rationale += f"\n{labels['budget']}\n" + pilot["budget"]
    else:
        rationale += "\n" + labels["survey"]
    source = dict(id=report["exploration_id"], direction_index=direction_index,
                  title=title, phase="pilot" if pilot else "survey")
    return PlanStore().adopt_exploration(
        source, dict(rationale=rationale, steps=_pilot_steps(pilot, labels) if pilot else _survey_steps(question, report, labels)),
        objective=objective, project_id=project_id, project_revision=project_revision,
    )
