"""实际 HTTP 草稿入口，以及引擎、画布和运行账本的只读接线。"""
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import workflow_ai_author as author
from skills import router_registry
from workflows.history import RunHistory

GENERATED = """
name: review_literature
params:
  topic: {type: string, required: true}
steps:
  - id: search
    skill: arxiv_search
    params: {query: '${topic}', max_results: 5}
  - id: approve
    type: human
    prompt: 核对候选证据后确认
    depends_on: [search]
"""
DISTILLED = """
name: freeze_reusable_metrics
tags: [个人范式]
params:
  title: {type: string, required: true}
  metrics: {type: string, required: true}
steps:
  - id: freeze
    skill: metric_freeze
    params: {title: '${title}', primary_metrics: '${metrics}'}
  - id: approve
    type: human
    prompt: 请确认冻结规格
    depends_on: [freeze]
"""


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(router_registry, "init_router_registry", lambda: SimpleNamespace(
        list_skills=lambda: ["arxiv_search", "metric_freeze", "scoop_audit", "citation_check", "human_eval_kit",
                             "workspace_handoff"]
    ))
    app = FastAPI()
    author.register_workflow_ai_author_routes(app)
    with TestClient(app) as client:
        yield client


def model(monkeypatch, *replies):
    calls = []
    answers = iter(replies)

    def chat(*, system, user):
        calls.append((system, user))
        reply = next(answers)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(author, "build_llm_client", lambda: (SimpleNamespace(chat=chat), ""))
    return calls


def post(api, action, **body):
    return api.post(f"/api/workflows/ai-{action}", json=body)


def assert_valid(data, mode):
    assert data["status"] == "ok" and data["mode"] == mode and data["note"]
    spec, canvas = author.validate_generated_workflow(data["yaml"])
    assert data["name"] == spec["name"]
    assert data["spec"] == canvas["spec"]
    assert data["node_count"] == len(spec["steps"])
    return spec


def test_generate_reads_configured_model_returns_validated_canvas(api, monkeypatch, tmp_path):
    calls = model(monkeypatch, "工作流草稿\n```yaml\n" + GENERATED + "```")
    response = post(api, "generate", goal="查文献并人工筛选", name="review_literature",
                    preferred_skills=["arxiv_search"])
    assert response.status_code == 200, response.text
    spec = assert_valid(response.json(), "llm")
    assert spec["steps"][0]["params"]["query"] == "${topic}"
    system, user = calls[0]
    assert "arxiv_search" in system and "depends_on" in system and "on_error" in system
    assert json.loads(user)["优先技能"] == ["arxiv_search"]
    assert not (tmp_path / "workflow_definitions").exists()
    assert not (tmp_path / "workflow_history.db").exists()


def test_generate_repairs_unregistered_skill_with_exact_error(api, monkeypatch):
    source = GENERATED.replace("skill: arxiv_search", "skill: imaginary_search")
    with pytest.raises(ValueError, match="节点 search 使用未注册的技能：imaginary_search") as error:
        author.validate_generated_workflow(source)
    calls = model(monkeypatch, source, GENERATED)
    response = post(api, "generate", goal="查文献并人工筛选")
    assert response.status_code == 200, response.text
    assert_valid(response.json(), "llm_repaired")
    assert len(calls) == 2
    assert str(error.value) in calls[1][1] and source.strip() in calls[1][1]


def test_model_unavailable_builds_valid_academic_template_without_gate(api, monkeypatch):
    monkeypatch.setattr(author, "build_llm_client", lambda: (None, "模型未配置"))
    response = post(api, "generate", goal="冻结主指标", include_human_gate=False)
    assert response.status_code == 200, response.text
    spec = assert_valid(response.json(), "deterministic_fallback")
    assert spec["steps"][0]["skill"] == "metric_freeze"
    assert [step.get("type") for step in spec["steps"]] == [None, "prompt"]
    assert spec["params"]["research_input"]["default"] == "冻结主指标"


def test_second_invalid_reply_falls_back_without_third_model_call(api, monkeypatch):
    invalid = GENERATED.replace("depends_on: [search]", "depends_on: [missing]")
    calls = model(monkeypatch, invalid, invalid)
    response = post(api, "generate", goal="查文献")
    assert response.status_code == 200, response.text
    spec = assert_valid(response.json(), "deterministic_fallback")
    assert spec["steps"][-1]["type"] == "human"
    assert "修正后仍未通过校验" in response.json()["note"]
    assert len(calls) == 2 and "依赖不存在的 missing" in calls[1][1]


@pytest.mark.parametrize(("extra", "error"), [
    ("a: &a [text, text]\nb: &b [*a, *a]\nc: [*b, *b]\n", "不允许使用 YAML 别名引用"),
    ("extra: " + "[" * 24 + "0" + "]" * 24 + "\n", "不能超过 24 层"),
    ("extra: [" + "0," * 4000 + "]\n", "不能超过 4000 个 YAML 事件"),
])
def test_yaml_preflight_rejects_alias_graphs_and_limits_before_construction(monkeypatch, extra, error):
    def unexpected(*args, **kwargs):
        pytest.fail("预检失败时不应构造或转换 YAML")

    monkeypatch.setattr(author, "validate_source", unexpected)
    monkeypatch.setattr(author, "canvas_definition", unexpected)
    with pytest.raises(ValueError, match=error):
        author.validate_generated_workflow(GENERATED + extra)


@pytest.mark.parametrize(("reference", "upstream", "error"), [
    ("${missing_param}", True, "未声明的参数：missing_param"),
    ("${ steps.missing.result }", True, "不存在的节点：missing"),
    ("${ steps.search.result }", False, "须通过 depends_on 声明为上游"),
    ("${steps.approve.result}", True, "须通过 depends_on 声明为上游"),
    ("${steps.search.unknown}", True, "无效的节点输出字段"),
    ("${steps.search.status.detail}", True, "无效的节点输出字段"),
])
def test_validation_rejects_invalid_nested_references(reference, upstream, error):
    source = GENERATED if upstream else GENERATED.replace("    depends_on: [search]\n", "")
    source += f"    extension: [{{'nested': '读取 {reference}'}}]\n"
    with pytest.raises(ValueError, match=error):
        author.validate_generated_workflow(source, registered_skills={"arxiv_search"})


def test_validation_accepts_transitive_references_and_supported_output_fields():
    source = GENERATED + """
  - id: synthesize
    type: prompt
    depends_on: [approve]
    prompt: >-
      ${ topic } ${ steps.search } ${ steps.search.result.evidence.title }
      ${steps.search.result} ${steps.search.output} ${steps.search.text}
      ${steps.search.markdown} ${steps.search.status} ${steps.search.output_path}
"""
    spec, _ = author.validate_generated_workflow(source, registered_skills={"arxiv_search"})
    assert spec["steps"][-1]["depends_on"] == ["approve"]


@pytest.mark.parametrize("include_human_gate", [True, False])
def test_unavailable_registry_is_resolved_once_and_fallback_is_skill_free(api, monkeypatch, include_human_gate):
    lookups = []

    def registry():
        lookups.append(True)
        raise OSError("无法读取注册表")

    monkeypatch.setattr(router_registry, "init_router_registry", registry)
    calls = model(monkeypatch, GENERATED, GENERATED)
    response = post(api, "generate", goal="查文献", include_human_gate=include_human_gate)
    assert response.status_code == 200, response.text
    assert lookups == [True]
    assert len(calls) == 2 and "技能注册表不可用，无法验证节点 search" in calls[1][1]
    spec = assert_valid(response.json(), "deterministic_fallback")
    assert [step.get("type") for step in spec["steps"]] == (["prompt", "human"] if include_human_gate else ["prompt"])
    assert all("skill" not in step for step in spec["steps"])


@pytest.mark.parametrize("body", [{}, {"goal": ""}, {"goal": " \t\n "}])
def test_empty_goal_is_rejected_before_model(api, monkeypatch, body):
    def unexpected():
        pytest.fail("空目标不应调用模型")

    monkeypatch.setattr(author, "build_llm_client", unexpected)
    assert post(api, "generate", **body).status_code == 422


def test_distill_from_trace_parameterizes_titles(api, monkeypatch):
    calls = model(monkeypatch, DISTILLED)
    trace = "一次性课题甲：先核对对照组，再请研究者确认待冻结指标"
    response = post(api, "distill", source_type="task_summary", title="一次性课题甲", trace_text=trace)
    assert response.status_code == 200, response.text
    data = response.json()
    spec = assert_valid(data, "llm")
    assert "个人范式" in spec["tags"]
    assert data["extracted_params"] == ["title", "metrics"]
    assert "一次性课题甲" not in data["yaml"]
    assert "工作流" in calls[0][0] and "论文 ID" in calls[0][0]
    assert json.loads(calls[0][1])["轨迹补充"] == trace


def test_distill_reads_real_saved_run_and_falls_back_without_mutating_it(api, monkeypatch, tmp_path):
    history = RunHistory()
    record = history.start("previous_metric_review", run_id="metric-run")
    summary = {"name": "previous_metric_review", "status": "partial", "steps": [
        {"id": "metric_freeze", "status": "ok", "accept": "failed", "accept_detail": "缺少公平预算",
         "output_path": "/private/not-for-the-prompt.md"},
        {"id": "approve", "status": "skipped", "human_decision": {"state": "rejected"}},
    ]}
    record.update(run=SimpleNamespace(summary=lambda: summary))
    db = tmp_path / "workflow_history.db"
    before = db.read_bytes()
    calls = model(monkeypatch, TimeoutError())
    response = post(api, "distill", source_type="run", run_id="metric-run", trace_text="补充随机种子")
    assert response.status_code == 200, response.text
    data = response.json()
    spec = assert_valid(data, "deterministic_fallback")
    assert data["extracted_params"] == ["topic", "research_input"]
    assert spec["steps"][0]["skill"] == "metric_freeze"
    assert all("default" not in schema for schema in spec["params"].values())
    evidence = json.loads(calls[0][1])
    assert evidence["运行"]["节点"][0]["accept_detail"] == "缺少公平预算"
    assert evidence["运行"]["节点"][1]["human_decision"] == "rejected"
    assert evidence["轨迹补充"] == "补充随机种子"
    assert "not-for-the-prompt" not in calls[0][1]
    assert db.read_bytes() == before


def test_distill_reads_project_and_current_plan_read_only(api, monkeypatch, tmp_path):
    from app.backend.research_plans import PlanStore
    from app.backend.research_projects import ProjectStore

    projects = ProjectStore()
    project = projects.create({"title": "已保存课题甲", "objective": "核对实验口径",
                               "stage": "experiment", "request_id": "e" * 32})
    pid = project["id"]
    plans = PlanStore(projects)
    plan = plans.create(pid, {"request_id": "f" * 32, "project_revision": project["revision"], "mode": "manual",
                             "content": {"rationale": "排查对照组偏差", "steps": [
                                 {"title": "核对对照组", "instructions": "核对两组使用相同预算",
                                  "output": "指标规格", "acceptance": "预算与种子已登记", "workflow": "manual"},
                             ]}})
    assert plan["state"] == "draft"
    db = tmp_path / "research_projects.db"
    before = db.read_bytes()
    calls = model(monkeypatch, DISTILLED)
    response = post(api, "distill", source_type="project", project_id=pid)
    assert response.status_code == 200, response.text
    assert_valid(response.json(), "llm")
    project_context = json.loads(calls[0][1])["课题"]
    assert project_context["title"] == project["title"] and project_context["stage"] == "experiment"
    assert project_context["plan"]["steps"]
    assert db.read_bytes() == before


def test_missing_explicit_run_does_not_create_history_or_invent_evidence(api, tmp_path, monkeypatch):
    def unexpected():
        pytest.fail("缺少实际运行时不应调用模型")

    monkeypatch.setattr(author, "build_llm_client", unexpected)
    assert post(api, "distill", source_type="run", run_id="missing").status_code == 404
    assert not (tmp_path / "workflow_history.db").exists()
    assert post(api, "distill", source_type="run", run_id="../../outside").status_code == 422


def test_distill_reads_saved_session_and_scrubs_trace_credentials(api, monkeypatch, tmp_path):
    from app.backend import session

    store = session.SessionStore(tmp_path / "sessions")
    store.create("会话里的研究", "saved-session")
    store.append_message("saved-session", "user", "先冻结候选指标。api_key=example-sensitive-key")
    store.append_message("saved-session", "assistant", "已核对同等预算")
    path = store.dir / "saved-session.json"
    before = path.read_bytes()
    calls = model(monkeypatch, DISTILLED)
    response = post(api, "distill", source_type="session", session_id="saved-session")
    assert response.status_code == 200, response.text
    assert_valid(response.json(), "llm")
    context = json.loads(calls[0][1])["会话"]
    assert context["title"] == "会话里的研究"
    assert "已核对同等预算" in context["messages"][1]["content"]
    assert "[已打码]" in context["messages"][0]["content"] and "example-sensitive-key" not in calls[0][1]
    assert path.read_bytes() == before


def test_distill_reports_corrupt_run_payload_as_503(api, tmp_path, monkeypatch):
    RunHistory().start("saved_workflow", run_id="corrupt-run")
    with sqlite3.connect(tmp_path / "workflow_history.db") as conn:
        conn.execute("UPDATE workflow_runs SET payload = ? WHERE id = ?", ("{", "corrupt-run"))
    calls = model(monkeypatch)
    result = post(api, "distill", source_type="run", run_id="corrupt-run")
    assert result.status_code == 503, result.text
    assert calls == []


@pytest.mark.parametrize("payload", ["{", '{"messages": {}}', "[" * 1500 + "]" * 1500])
def test_distill_distinguishes_corrupt_session_from_missing_session(api, tmp_path, monkeypatch, payload):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "corrupt-session.json").write_text(payload, encoding="utf-8")
    calls = model(monkeypatch)
    assert post(api, "distill", source_type="session", session_id="missing").status_code == 404
    assert post(api, "distill", source_type="session", session_id="../outside").status_code == 422
    result = post(api, "distill", source_type="session", session_id="corrupt-session")
    assert result.status_code == 503, result.text
    assert calls == []


@pytest.mark.parametrize(("source_type", "args", "storage"), [
    ("run", {"run_id": "saved"}, "workflow_history.db"),
    ("project", {"project_id": "a" * 32}, "research_projects.db"),
    ("session", {"session_id": "saved"}, "sessions"),
    ("session", {"session_id": "saved"}, "sessions/saved.json"),
])
def test_distill_refuses_symlinked_storage(api, tmp_path, source_type, args, storage):
    path = tmp_path / storage
    path.parent.mkdir(exist_ok=True)
    path.symlink_to(tmp_path / "absent")
    result = post(api, "distill", source_type=source_type, **args)
    assert result.status_code == 503, result.text


def test_generate_reports_corrupt_project_database_as_503(api, tmp_path):
    (tmp_path / "research_projects.db").write_text("不可读取的项目库", encoding="utf-8")
    result = post(api, "generate", goal="梳理课题", project_id="a" * 32)
    assert result.status_code == 503, result.text
