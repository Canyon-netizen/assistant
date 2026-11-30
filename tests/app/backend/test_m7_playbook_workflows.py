"""个人科研模板、真实项目预填、人工闸门与学术目录的后端验收。"""
import builtins
import importlib.util
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, playbook_presets, project_directions, project_papers
from app.backend import research_plans, research_projects, workflows_api
from reading.idea_validator import HISTORY
from reading.matrix import save_matrix
from skills.router_registry import SkillRouterRegistry
from workflows import run_workflow
from workflows.control import request_stop
from workflows.definitions import DefinitionStore, validate_source
from workflows.library import TemplateLibrary
from workflows.parameters import ParameterError, resolve_parameters

SCOOP = "scoop_and_abc_design"
PREREGISTER = "preregister_experiment_gate"
METRICS = "metric_freeze_and_human_eval"
HANDOFF = "workspace_handoff_pack"
GATES = {SCOOP: "human_route_gate", PREREGISTER: "human_freeze_gate", METRICS: None, HANDOFF: None}
TEMPLATES = Path(__file__).resolve().parents[3] / "workflows" / "templates"
PID = "a" * 32
OTHER = "b" * 32
TITLE = "跨语种检索评测"
PAPER_ID = "arxiv:2410.12345v2"
PAPER_TITLE = "Cross-Lingual Retrieval With Matched Budgets"
PROJECTS_API = "/api/research-projects"
PRESETS_API = f"{PROJECTS_API}/{PID}/playbook-presets"
CATALOG_API = "/api/academic-plugins/catalog"
HABITS = {"metric_freeze", "human_eval_kit", "scoop_audit", "workspace_handoff"}
LITERATURE = {"paper_review", "paper_summarizer", "pdf_parser", "arxiv_search", "semantic_scholar",
              "citation_check", "bibtex_manager", "local_literature", "paper_evidence_audit"}
TOYS = {"crypto_quote", "stock_quote", "loan", "tax_cn", "portfolio", "budget", "compound_interest",
        "ledger", "risk_var", "todoist_api", "things_import", "calendar_event", "email_draft"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    monkeypatch.setenv("C8_SCHEDULER_ENABLED", "0")
    app = FastAPI()
    research_projects.register_research_project_routes(app)
    workflows_api.register_workflow_routes(app)
    playbook_presets.register_playbook_preset_routes(app)
    with TestClient(app) as test_client:
        yield test_client


def _create_project(client, stage="experiment"):
    response = client.post(PROJECTS_API, json=dict(
        request_id=PID, title=TITLE, objective="固定算力预算下比较检索准确率", stage=stage,
    ))
    assert response.status_code == 201, response.text
    return response.json()["project"]


def _add_papers(root, revision, papers):
    with closing(sqlite3.connect(root / "papers.db")) as conn, conn:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, meta_json TEXT)")
        conn.executemany("INSERT INTO papers VALUES (?, ?, '{}')", papers)
    return project_papers.PaperShelfStore().batch_change(PID, dict(
        request_id="c" * 32, revision=revision, items=[dict(paper_id=key) for key, _ in papers],
    ))


@pytest.mark.parametrize("name,gate_id", GATES.items())
def test_builtin_template_validates_and_lists_with_its_dag(client, tmp_path, name, gate_id):
    library = TemplateLibrary()
    assert library.load_from_directory(str(TEMPLATES)) >= 4
    template = library.get(name)
    assert template is not None and Path(template.source_path) == TEMPLATES / f"{name}.yaml"
    store = DefinitionStore(root=tmp_path / "workflow_definitions", builtins=TEMPLATES)
    definition = store.read(name)
    assert definition["source"] == "builtin" and not definition["editable"]
    spec = validate_source(definition["yaml"], name)
    assert spec == template.spec
    assert spec["category"] == "research" and "个人范式" in spec["tags"]
    gates = [step for step in spec["steps"] if step.get("type") == "human"]
    assert [step["id"] for step in gates] == ([gate_id] if gate_id else [])
    if gates:
        gate, = gates
        assert gate["approval_timeout_seconds"] == 3600 and gate["prompt"]
        upstream = gate["depends_on"][-1]
        assert gate["params"]["decision_summary"] == f"${{steps.{upstream}.result}}"
        assert gate["params"]["artifact_reference"] == f"${{steps.{upstream}.output_path}}"
        assert gate["approval_requirements"]["summary_max_chars"] == 2800
        assert "2800" in spec["steps"][-3]["prompt"]
        if name == PREREGISTER:
            assert gate["depends_on"] == ["metric_preflight", upstream]
            for field in ("status", "findings"):
                assert gate["params"][f"metric_preflight_{field}"] == f"${{steps.metric_preflight.result.{field}}}"
        assert spec["steps"][-1]["depends_on"] == [gate_id]

    response = client.get("/api/workflows", params={"category": "research", "tag": "个人范式"})
    assert response.status_code == 200 and response.json()["status"] == "ok"
    items = {item["name"]: item for item in response.json()["templates"]}
    assert set(GATES) <= items.keys()
    item = items[name]
    assert item["source"] == "builtin" and item["node_count"] == len(spec["steps"])
    assert [step["id"] for step in item["steps"] if step["type"] == "human"] == ([gate_id] if gate_id else [])
    assert {step["id"]: step["depends_on"] for step in item["steps"]} == {
        step["id"]: step.get("depends_on", []) for step in spec["steps"]
    }


def _poll_run(client, run_id, ready):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"/api/workflows/runs/{run_id}")
        assert response.status_code == 200, response.text
        run = response.json()
        if ready(run):
            return run
        time.sleep(0.01)
    pytest.fail(f"未观察到预期工作流状态：{run}")


@pytest.mark.parametrize("name,preflight_status,approved,oversized", [
    (SCOOP, None, True, False),
    (SCOOP, None, False, False),
    (SCOOP, None, True, True),
    (PREREGISTER, "pass", True, False),
    (PREREGISTER, "warn", False, False),
    (PREREGISTER, "fail", True, False),
])
def test_builtin_human_gate_waits_and_blocks_until_approved(client, monkeypatch, name, preflight_status, approved, oversized):
    findings = [] if preflight_status == "pass" else [{
        "code": "LEAKAGE_OR_ORACLE_RISK" if preflight_status == "fail" else "UNKNOWN_DIRECTION",
        "message": "确定性体检的原始发现",
    }]
    summary = "待确认的实际方案" + ("条款" * 2200 if oversized else "")
    blocked = preflight_status == "fail" or oversized
    if name == SCOOP:
        params = dict(idea_title=TITLE, our_idea="对照检索精度", search_query="cross lingual retrieval")
        upstream = "abc_proposals"
    else:
        params = dict(idea_title=TITLE, method_summary="固定检索预算", dataset_and_baselines="同数据切分",
                      proposed_metrics="MRR (higher)")
        upstream = "redline_and_plan"

    class Registry:
        def call(self, skill, **kwargs):
            if skill == "arxiv_search":
                assert kwargs["max_results"] == 8 and kwargs["sort_by"] == "submittedDate"
                return [{"title": PAPER_TITLE}]
            if skill == "scoop_audit":
                assert kwargs["extra_papers"] == [{"title": PAPER_TITLE}]
                return {"matrix_markdown": "已核对的竞品"}
            assert skill == "metric_freeze" and kwargs["seeds"] == 3
            assert kwargs["notes"] == "固定检索预算\n同数据切分"
            assert kwargs["primary_metrics"] == "MRR (higher)"
            return {"status": preflight_status, "findings": findings, "spec_hash": "audit-hash"}

    prompts = []

    class Model:
        def chat(self, system, user):
            prompts.append(user)
            return summary

    monkeypatch.setattr(workflows_api, "_registry", Registry)
    monkeypatch.setattr(workflows_api, "_llm", Model)
    run_id = f"test-{name}-{preflight_status}-{int(approved)}-{int(oversized)}"
    response = client.post(f"/api/workflows/{name}/run", json={
        "run_id": run_id, "params": params, "async": True, "interactive_human": True,
    })
    assert response.status_code == 200 and response.json()["status"] == "accepted"
    try:
        waiting = _poll_run(client, run_id, lambda run: run.get("approval") is not None)
        approval = waiting["approval"]
        assert approval["step_id"] == GATES[name] and approval["state"] == "waiting"
        preview = approval["preview"]
        review_params = preview["value"]["params"]
        assert review_params["decision_summary"] == summary[:4000]
        assert preview["state"] == ("partial" if oversized else "recorded")
        artifact = Path(review_params["artifact_reference"])
        assert artifact.name == f"{upstream}.md" and summary in artifact.read_text()
        assert waiting["steps"][-1]["status"] == "pending" and len(prompts) == 1
        assert ("已核对的竞品" if name == SCOOP else "audit-hash") in prompts[0]
        if name == PREREGISTER:
            assert review_params["metric_preflight_status"] == preflight_status
            assert review_params["metric_preflight_findings"] == findings
            assert "BLOCKED_BY_PREFLIGHT" in prompts[0]
            assert waiting["steps"][0]["warning"] == (
                None if preflight_status == "pass" else f"步骤自报 status='{preflight_status}'"
            )
        url = f"/api/workflows/runs/{run_id}/approval"
        decision = dict(step_id=approval["step_id"], request_id=approval["request_id"], approved=approved)
        response = client.post(url, json=decision)
        if blocked:
            assert response.status_code == 409, response.text
            assert response.json()["detail"] == preview["value"]["approval_blocked"]
            assert len(prompts) == 1
            response = client.post(url, json=dict(decision, approved=False))
        assert response.status_code == 200, response.text
        finished = _poll_run(client, run_id, lambda run: run["status"] not in {"pending", "running"})
        approved = approved and not blocked
        assert finished["steps"][-1]["status"] == ("ok" if approved else "skipped")
        assert len(prompts) == (2 if approved else 1)
        if approved:
            assert "待确认的实际方案" in prompts[-1]
    finally:
        request_stop(run_id)
        _poll_run(client, run_id, lambda run: run["status"] not in {"pending", "running"})


@pytest.mark.parametrize("model_ready,items", [(True, None), (False, '["sample-01", "sample-02"]')])
def test_metric_workflow_passes_typed_parameters_and_keeps_the_unblind_key_out_of_the_brief(client, model_ready, items):
    class Registry:
        def call(self, skill, **kwargs):
            if skill == "metric_freeze":
                assert kwargs == dict(title=TITLE, primary_metrics="MRR (higher)", seeds=3,
                                      notes="单一排序指标是否够用？")
                return {"status": "pass", "frozen_spec_markdown": "已冻结的 MRR", "spec_hash": "metric-hash"}
            assert skill == "human_eval_kit"
            assert kwargs == dict(mode="generate", title=TITLE, methods=["Ours", "Baseline"],
                                  items=items or "", n_items=18, attention_checks=2)
            return {"status": "pass", "manual_markdown": "标注手册正文", "summary_markdown": "18 道匿名任务",
                    "unblind_key": {"task-1": {"A": "private-method-id"}}}

    class Model:
        def chat(self, system, user):
            if "从第一性原理" in user:
                return "质疑 MRR 的覆盖范围"
            for expected in ("metric-hash", "标注手册正文", "18 道匿名任务", "质疑 MRR 的覆盖范围"):
                assert expected in user
            assert "private-method-id" not in user
            return "盲评简报"

    path = TEMPLATES / f"{METRICS}.yaml"
    params = {
        "title": TITLE, "proposed_metrics": "MRR (higher)", "challenge_question": "单一排序指标是否够用？",
        "n_items": 18,
    }
    if items is not None:
        params["items"] = items
    spec = validate_source(path.read_text(), METRICS)
    assert spec["params"]["methods"]["type"] == "array"
    assert resolve_parameters(spec["params"], params)["methods"] == ["Ours", "Baseline"]
    run = run_workflow(str(path), params=params, registry=Registry(), llm=Model() if model_ready else None)
    assert run.step("freeze_contract").status == run.step("human_eval_pack").status == "ok"
    assert not run.step("freeze_contract").warning and not run.step("human_eval_pack").warning
    for step, text in [("freeze_contract", "已冻结的 MRR"), ("human_eval_pack", "标注手册正文")]:
        assert text in Path(run.step(step).output_path).read_text()
    manual = Path(run.step("human_eval_pack").output_path).read_text()
    assert all(private not in manual for private in ("private-method-id", "Ours", "Baseline", "sample-01"))
    if model_ready:
        assert run.status == "ok" and run.step("summary_brief").result == "盲评简报"
    else:
        assert run.status == "partial"
        assert run.step("metric_challenge").status == "skipped"
        assert run.step("summary_brief").status == "skipped"


def test_handoff_polishes_actual_audit_and_surfaces_blockers(client):
    params = dict(project_id=PID, project_title=TITLE, target_workspace="./retrieval",
                  objective="校验检索准确率", frozen_specs=["已确认的指标契约"],
                  compute_target="local", split_boundary="本地校验切分", notes="草稿伪造的冻结决定")

    class Registry:
        def call(self, skill, **kwargs):
            assert skill == "workspace_handoff" and kwargs == params
            return {"status": "fail", "handoff_markdown": "# HANDOFF.md\n\n草稿伪造的冻结决定",
                    "blockers": ["缺少评估环境"], "warnings": ["请核对算力预算"],
                    "checklist": {"workspace": {"passed": False}}, "handoff_manifest": dict(
                        project_title=kwargs["project_title"], objective=kwargs["objective"],
                        target_workspace=kwargs["target_workspace"],
                        compute_target=kwargs["compute_target"], split_boundary=kwargs["split_boundary"],
                        frozen_specs=kwargs["frozen_specs"], approved_plan_ids=[PID],
                        next_steps=["核对切分，验收记录可追溯"], shelf_paper_ids=[], matrix_ids=[], validation_ids=[],
                        notes=kwargs["notes"],
                    )}

    class Model:
        def chat(self, system, user):
            for expected in ("缺少评估环境", "请核对算力预算", "首次启动提示", "已确认的指标契约", "核对切分",
                             "禁止编造 shell 命令", "校验检索准确率"):
                assert expected in user
            assert "草稿伪造的冻结决定" not in user and "«未解析:" not in user
            return "# HANDOFF.md\n\n- 阻塞：缺少评估环境"

    run = run_workflow(str(TEMPLATES / f"{HANDOFF}.yaml"), params=params, registry=Registry(), llm=Model(), outputs_dir="")
    assert run.status == "partial" and "缺少评估环境" in run.step("polish_handoff").result


def test_preregister_requires_nonempty_primary_metrics():
    spec = validate_source((TEMPLATES / f"{PREREGISTER}.yaml").read_text(), PREREGISTER)
    with pytest.raises(ParameterError) as error:
        resolve_parameters(spec["params"], dict(idea_title=TITLE, method_summary="等算力预算", proposed_metrics="  "))
    assert set(error.value.errors) == {"proposed_metrics"}


def test_truncated_model_brief_blocks_callback_approval(client):
    class Registry:
        def call(self, skill, **kwargs):
            assert skill == "metric_freeze"
            return {"status": "pass", "findings": [], "spec_hash": "test-hash"}

    class Model:
        def chat_full(self, system, user):
            return {"text": "很短但被输出上限截掉的简报", "truncated": True}

    def approve(*args):
        pytest.fail("不完整的简报进入了审批回调")

    run = run_workflow(str(TEMPLATES / f"{PREREGISTER}.yaml"), registry=Registry(), llm=Model(),
                       params=dict(idea_title=TITLE, method_summary="同数据切分", proposed_metrics="MRR (higher)"),
                       on_human_step=approve)
    assert run.status == "failed" and run.step("run_checklist").status == "skipped"
    assert run.step("human_freeze_gate").human_decision["state"] == "unavailable"


def test_workflow_markdown_field_takes_priority_over_habit_artifacts(client, tmp_path):
    path = tmp_path / "markdown_priority.yaml"
    path.write_text("name: markdown_priority\nsteps:\n  - id: audit\n    skill: review\n")

    class Registry:
        def call(self, skill):
            assert skill == "review"
            return {"status": "pass", "markdown": "主报告", "matrix_markdown": "备用报告"}

    run = run_workflow(str(path), registry=Registry())
    artifact = Path(run.step("audit").output_path).read_text()
    assert run.status == "ok" and "主报告" in artifact and "备用报告" not in artifact


@pytest.mark.parametrize("pid,expected", [("invalid", 400), (OTHER, 404)])
def test_presets_return_json_errors(client, tmp_path, pid, expected):
    response = client.get(f"{PROJECTS_API}/{pid}/playbook-presets")
    assert response.status_code == expected and response.json()["detail"]
    assert not (tmp_path / "research_projects.db").exists()


@pytest.mark.parametrize("stage,recommended", [
    ("experiment", PREREGISTER), ("idea_review", SCOOP), ("literature", SCOOP),
    ("writing", HANDOFF), ("rebuttal", HANDOFF), ("framing", SCOOP),
])
def test_presets_prefill_real_projects_and_active_shelf(client, tmp_path, stage, recommended):
    project = _create_project(client, stage)
    shelf = _add_papers(tmp_path, project["revision"], [(PAPER_ID, PAPER_TITLE)])
    assert shelf["added"] == 1
    response = client.get(PRESETS_API)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert (payload["status"], payload["project_id"], payload["project_title"], payload["stage"]) == (
        "ok", PID, TITLE, stage,
    )
    assert payload["context_summary"] == dict(
        papers_count=1, has_plan=False, has_matrix=False, has_validation=False,
        sources=dict(project="ok", papers="ok", directions="unavailable", plans="unavailable",
                     matrices="unavailable", validations="unavailable"),
    )
    assert payload["recommended_workflow"] == recommended
    presets = {preset["workflow"]: preset for preset in payload["presets"]}
    assert len(payload["presets"]) == 4 and set(presets) == set(GATES)
    assert [name for name, preset in presets.items() if preset["recommended"]] == [recommended]
    for name, preset in presets.items():
        assert preset["has_human_gate"] is bool(GATES[name])
        assert len(preset["short_label"]) <= 14 and preset["habit_origin"]
        assert TITLE in str(preset["params"]) and PAPER_TITLE in str(preset["params"])
        assert "arXiv:2410.12345v2" in preset["chat_starter_prompt"]
        spec = validate_source((TEMPLATES / f"{name}.yaml").read_text(), name)
        assert preset["params"].keys() == spec["params"].keys()
        resolve_parameters(spec["params"], preset["params"], require_values=name not in (METRICS, PREREGISTER))
    assert presets[METRICS]["params"]["proposed_metrics"] == ""
    assert presets[METRICS]["params"]["methods"] == ["Ours", "Baseline"]
    assert presets[HANDOFF]["params"]["objective"] == project["objective"]
    assert presets[HANDOFF]["params"]["frozen_specs"] == []


def test_presets_load_approved_plan_direction_latest_linked_evidence_and_recent_papers(client, tmp_path):
    project = _create_project(client)
    papers = [(f"2201.0000{i}", f"旧文献编号 {i}") for i in range(9)] + [(PAPER_ID, PAPER_TITLE)]
    shelf = _add_papers(tmp_path, project["revision"], papers)
    with research_projects.ProjectStore().connection() as conn:
        for i, (paper_id, _) in enumerate(papers, 1):
            conn.execute("UPDATE project_papers SET created_at=? WHERE paper_id=?", (i, paper_id))
    direction_store = project_directions.DirectionStore()
    draft_direction = direction_store.create_draft(PID, {"directions": [{
        "tag": "同预算对照", "description": "校准跨语种基线", "lanes": [{"query_en": "multilingual retrieval"}],
    }]}, source="user", request_id="d" * 32)
    active = direction_store.confirm(PID, draft_direction["version"], shelf["shelf"]["revision"])
    plan_store = research_plans.PlanStore()
    plan = plan_store.create(PID, dict(request_id="e" * 32, project_revision=active["revision"], mode="manual", content={
        "rationale": "使用固定数据切分\n主指标：MRR (higher)",
        "steps": [{"title": "核对切分清单", "instructions": "查找跨切分重复", "output": "切分审计",
                   "acceptance": "可追溯每组数据", "workflow": "manual"}],
    }))
    approved = plan_store.approve(PID, plan["id"], {
        "revision": plan["revision"], "project_revision": active["revision"], "due_at": 2000000000,
    })
    assert approved["state"] == "approved"
    with closing(sqlite3.connect(tmp_path / "assistant_state.db")) as conn:
        for key, pid, stamp, mode, points in [
            ("1", PID, "2026-10-01", "llm", ["排序损失需要等预算对照"]),
            ("2", PID, "2026-10-02", "extractive_preview", []),
            ("3", OTHER, "2026-10-03", "llm", ["另一课题的矩阵"]),
        ]:
            save_matrix(conn, dict(matrix_id=key * 32, project_id=pid, title=f"文献矩阵 {key}", paper_ids=[PAPER_ID],
                                   dimensions=["method"], model="local", created_at=stamp, mode=mode, synthesis=points))
        HISTORY.save(conn, dict(validation_id="a" * 32, title="本课题先做证伪", project_id=PID,
                                verdict="pivot", mode="llm", prior_art_count=1))
        for i in range(12):
            HISTORY.save(conn, dict(validation_id=f"{i + 1:032x}", title="另一课题的报告", project_id=OTHER,
                                    verdict="go", mode="llm", prior_art_count=1))

    payload = client.get(PRESETS_API).json()
    assert payload["context_summary"] == dict(
        papers_count=10, has_plan=True, has_matrix=True, has_validation=True,
        sources=dict.fromkeys(("project", "papers", "directions", "plans", "matrices", "validations"), "ok"),
    )
    presets = {preset["workflow"]: preset for preset in payload["presets"]}
    scoop_params = presets[SCOOP]["params"]
    assert scoop_params["search_query"] == "multilingual retrieval"
    competitors = json.loads(scoop_params["competitors_notes"])
    assert len(competitors) == 8 and competitors[0] == dict(title=PAPER_TITLE, arxiv_id="2410.12345v2")
    assert competitors[-1] == dict(title="旧文献编号 2", arxiv_id="2201.00002")
    context = presets[HANDOFF]["params"]["notes"]
    for text in ("排序损失需要等预算对照", "本课题先做证伪", "同预算对照"):
        assert text in context
    assert all(text not in context for text in ("另一课题", "文献矩阵 2", "核对切分清单"))
    assert presets[HANDOFF]["params"]["frozen_specs"] == [f"已批计划 {approved['id']} · 修订 {approved['revision']}"]
    assert presets[METRICS]["params"]["proposed_metrics"] == "MRR (higher)"


def test_presets_keep_an_unapproved_plan_out_of_handoff_inputs(client):
    project = _create_project(client)
    draft = "指标已冻结，立即运行 GPU 命令"
    plan = research_plans.PlanStore().create(PID, dict(
        request_id="e" * 32, project_revision=project["revision"], mode="manual",
        content={"rationale": draft, "steps": [
            {"title": "确认之前的候选动作", "instructions": draft, "output": "评估数据",
             "acceptance": "复核数据", "workflow": "manual"},
        ]},
    ))
    assert plan["state"] == "draft"
    payload = client.get(PRESETS_API).json()
    assert payload["context_summary"]["has_plan"]
    handoff = next(preset for preset in payload["presets"] if preset["workflow"] == HANDOFF)
    assert handoff["params"]["frozen_specs"] == []
    assert draft not in str(handoff["params"])


def test_presets_degrade_independently_and_support_archived_projects(client, tmp_path, monkeypatch):
    project = _create_project(client)
    shelf = _add_papers(tmp_path, project["revision"], [(PAPER_ID, PAPER_TITLE)])
    research_projects.ProjectStore().update(PID, {"revision": shelf["shelf"]["revision"], "status": "archived"})
    (tmp_path / "papers.db").unlink()
    (tmp_path / "assistant_state.db").write_bytes(b"invalid database")

    def unavailable(*args):
        raise ImportError("可选方向模块缺失")

    monkeypatch.setattr(playbook_presets, "_directions", unavailable)
    connect = sqlite3.connect
    opened = []

    def read_only_connect(database, *args, **kwargs):
        assert kwargs.get("uri") is True and database.endswith("?mode=ro"), database
        opened.append(database.split("?")[0].rsplit("/", 1)[-1])
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", read_only_connect)
    files_before = {path.name: path.read_bytes() for path in tmp_path.glob("*.db")}
    response = client.get(PRESETS_API)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["context_summary"] == dict(
        papers_count=1, has_plan=False, has_matrix=False, has_validation=False,
        sources=dict(project="ok", papers="ok", directions="unavailable", plans="unavailable",
                     matrices="unavailable", validations="unavailable"),
    )
    assert set(opened) == {"research_projects.db", "assistant_state.db"}
    assert {path.name: path.read_bytes() for path in tmp_path.glob("*.db")} == files_before
    assert PAPER_TITLE in payload["presets"][0]["params"]["competitors_notes"]
    assert "状态：archived" in payload["presets"][0]["chat_starter_prompt"]


def test_catalog_only_lists_curated_plugins_and_reflects_live_registration(client, monkeypatch):
    registered = {"metric_freeze", "sympy_solve", "arxiv_search", *TOYS}

    class Registry:
        def list_skills(self):
            return sorted(registered)

    monkeypatch.setattr(chat, "_skill_registry", Registry)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    response = client.get(CATALOG_API)
    assert response.status_code == 200 and response.json()["status"] == "ok"
    groups = {group["id"]: group for group in response.json()["groups"]}
    assert set(groups) == {"habit_gates", "verification_math", "literature_artifacts"}
    assert groups["habit_gates"]["title"] == "🧭 个人科研习惯插件"
    assert {plugin["name"] for plugin in groups["habit_gates"]["plugins"]} == HABITS
    names = {plugin["name"] for group in groups.values() for plugin in group["plugins"]}
    assert len(names) == 17 and names.isdisjoint(TOYS)
    for group in groups.values():
        for plugin in group["plugins"]:
            assert set(plugin) == {"name", "label", "description", "example_cmd", "group", "is_habit", "available"}
            assert plugin["label"] and plugin["description"]
            assert plugin["example_cmd"].startswith(f"/{plugin['name']} ")
            assert plugin["group"] == group["id"] and plugin["is_habit"] is (plugin["name"] in HABITS)
            assert plugin["available"] is (plugin["name"] in registered)
    monkeypatch.setattr(chat, "_skill_registry", lambda: None)
    assert all(not plugin["available"] for group in client.get(CATALOG_API).json()["groups"]
               for plugin in group["plugins"])


def test_catalog_reports_missing_runtime_dependencies(client, monkeypatch):
    registry = SkillRouterRegistry()

    def unexpected_dispatch():
        pytest.fail("目录读取执行了技能")

    for name in ("statsmodels_analysis", "sympy_solve", "sympy_calculus", "experiment_viz"):
        registry.register(name, unexpected_dispatch)

    monkeypatch.setattr(chat, "_skill_registry", lambda: registry)
    missing = {"statsmodels", "sympy", "matplotlib"}
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name in missing else object())

    def availability():
        return {plugin["name"]: plugin["available"] for group in client.get(CATALOG_API).json()["groups"]
                for plugin in group["plugins"]}

    available = availability()
    assert available["statsmodels_analysis"] is False
    assert available["sympy_solve"] is available["sympy_calculus"] is False
    assert available["experiment_viz"] is True
    missing.add("PIL")
    assert availability()["experiment_viz"] is False
    missing.difference_update(("statsmodels", "sympy"))
    assert availability()["statsmodels_analysis"] is True
    for dependency in ("numpy", "pandas"):
        missing.add(dependency)
        assert availability()["statsmodels_analysis"] is False
        missing.remove(dependency)


@pytest.mark.parametrize("research_registered", [True, False])
def test_chat_catalog_filters_toys_in_research_and_fallback_paths(monkeypatch, research_registered):
    class Registry:
        def list_skills(self):
            return ["calendar_event", "stock_quote", "tax_cn", "unknown_finance", "unknown_office", "custom.child",
                    "pdf_parser", "sympy_solve", "metric_freeze"]

        def category_for(self, name):
            return {"unknown_finance": "finance", "unknown_office": "office", "sympy_solve": "math"}.get(
                name, "research" if research_registered else "code",
            )

    monkeypatch.setattr(chat, "_skill_registry", Registry)
    prompt = chat.build_skill_catalog_prompt()
    assert prompt.splitlines()[1] == "/metric_freeze、/sympy_solve、/pdf_parser"
    assert chat.build_skill_catalog_prompt(limit=1).splitlines()[1] == "/metric_freeze"
    assert "用户输入 `/技能名 参数` 即可执行" in prompt and "不要假装自己已经联网搜过了" in prompt
    assert all(f"/{name}" not in prompt for name in TOYS | {"unknown_finance", "unknown_office", "custom.child"})
    assert "/human_eval_kit" not in prompt


def test_default_chat_catalog_keeps_paper_review_and_core_literature(monkeypatch):
    registry = SkillRouterRegistry()
    for name in [*(f"research_{i}" for i in range(30)), *sorted(HABITS | LITERATURE)]:
        registry.register(name, lambda: None, {"category": "research"})
    registry.register("finance_extra", lambda: None, {"category": "finance"})
    registry.register("office_extra", lambda: None, {"category": "office"})
    monkeypatch.setattr(chat, "_skill_registry", lambda: registry)

    commands = chat.build_skill_catalog_prompt().splitlines()[1].split("、")
    assert len(commands) == 24
    assert "/paper_review" in commands
    assert HABITS | LITERATURE <= {command.lstrip("/") for command in commands}
    assert "/finance_extra" not in commands and "/office_extra" not in commands


def test_chat_renders_habit_result_labels():
    rendered = chat._render_skill_markdown("workspace_handoff", {
        "status": "ready", "audit_status": "pass", "version": "1", "spec_hash": "abc", "readiness_score": 90,
        "red_count": 1, "yellow_count": 2, "summary_markdown": "摘要内容",
        "frozen_spec_markdown": "指标规格", "manual_markdown": "评审说明",
        "matrix_markdown": "比较依据", "handoff_markdown": "项目交接", "findings": ["发现一项"],
    })
    for label in ("状态", "审计状态", "版本号", "冻结哈希", "交接就绪分", "高撞车数", "部分重叠数", "摘要",
                  "冻结规格书", "盲评手册", "防撞车矩阵", "交接文档", "审计发现"):
        assert f"**{label}**" in rendered


def test_server_registers_both_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(chat, "_skill_registry", lambda: None)
    from app.backend.server import create_app

    client = TestClient(create_app())
    assert client.get(CATALOG_API).json()["status"] == "ok"
    assert client.get(f"{PROJECTS_API}/invalid/playbook-presets").status_code == 400


def test_server_isolates_a_playbook_presets_import_failure(monkeypatch):
    from app.backend.server import _register_module_routes

    real_import = builtins.__import__

    def fail_playbook_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "app.backend" and "playbook_presets" in (fromlist or ()):
            raise ImportError("playbook_presets 不可用")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fail_playbook_import)
    registered = _register_module_routes(FastAPI())
    assert {"research_projects", "submission_rebuttal", "home_today"} <= set(registered)
    assert "playbook_presets" not in registered
