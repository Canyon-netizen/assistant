"""同源接口使用真实快照和项目库，外部检索固定走离线替身。"""
import json
from contextlib import closing
from threading import Event
from time import monotonic, sleep
from urllib.error import HTTPError

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import research_discovery_api as api, research_plans, research_projects
from app.backend.project_papers import PaperShelfStore
from app.backend.research_projects import ProjectStore
from app.backend.tasks import TaskStore
from db import connect
from reading import literature_expand
from reading.llm import Caller
from tests.reading.fakes import FakeCaller, discovery_arxiv, insert_discovery_paper

IDEA_JOBS = "/api/discovery/idea-validate/jobs"
IDEA_HISTORY = "/api/discovery/idea-validations"
IDEA_BODY = {"idea": "Adaptive graph retrieval", "online_search": False, "use_llm": False}
TOPIC_JOBS = "/api/discovery/topic-explore/jobs"
TOPIC_HISTORY = "/api/discovery/topic-explorations"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    path = tmp_path / "papers.db"
    monkeypatch.setenv("PAPERS_DB", str(path))
    monkeypatch.setattr(literature_expand, "_http_get", lambda url: {"results": []})
    monkeypatch.setattr(literature_expand.arxiv_search, "run", lambda *args, **kwargs: [])
    with closing(connect(str(path))) as conn:
        insert_discovery_paper(conn, "2501.00001", "Adaptive Graph Retrieval", "We test adaptive graph retrieval.")
        insert_discovery_paper(conn, "2501.00002", "Graph Retrieval Routing", "Sparse routing in graph retrieval.")
    app = FastAPI()
    api.register_research_discovery_routes(app)
    research_projects.register_research_project_routes(app)
    research_plans.register_research_plan_routes(app)
    with TestClient(app, base_url="http://127.0.0.1:7860") as fixture:
        yield fixture


def test_seed_http_expands_lists_reads_and_builds(client):
    response = client.post("/api/discovery/seed-expand", json={"paper_id": "2501.00001", "use_llm": False})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store", response.text
    report = response.json()
    path = "/api/discovery/seed-expansions"
    key = report["expansion_id"]
    listed, = client.get(path).json()["items"]
    assert listed["expansion_id"] == key
    assert client.get(f"{path}/{key}").json() == report
    response = client.post(f"{path}/{key}/build-project", json={"direction_index": 1, "activate_direction": True})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["project"]["stage"] == "framing"
    assert result["direction_status"] == "active"
    assert len(result["added_papers"]) == 2
    assert client.get(f"{path}/{'f' * 32}").status_code == 404


def test_idea_http_saves_report_and_guards_pivot_conversion(client):
    response = client.post("/api/discovery/idea-validate", json={
        "idea": "Adaptive graph retrieval with sparse routing",
        "use_llm": False, "online_search": False, "compute_budget": "单卡 4090",
    })
    assert response.status_code == 200, response.text
    report = response.json()
    key = report["validation_id"]
    path = "/api/discovery/idea-validations"
    assert client.get(path).json()["items"][0]["validation_id"] == key
    assert client.get(f"{path}/{key}").json() == report
    assert client.post(f"{path}/{key}/build-project", json={}).status_code == 409
    assert "最小证伪实验" in report["markdown"]


def test_idea_http_prioritizes_active_project_shelf_and_validates_project(client):
    path = "/api/discovery/idea-validate"
    project_id = "a" * 32
    ProjectStore().create({"request_id": project_id, "title": "课题", "objective": "检索审计"})
    with closing(connect(api.current_db_path(), ensure_schema=False)) as conn:
        insert_discovery_paper(conn, "2401.00003", "Algebraic Geometry", "A separate study of elliptic curves.")
        insert_discovery_paper(conn, "2401.00004", "Solar Wind", "A study of solar plasma.")
    with PaperShelfStore().connection() as conn:
        conn.executemany("INSERT INTO project_papers VALUES (?,?,?,?,?,?,?,?)", [
            (project_id, "2501.00001", "Adaptive Graph Retrieval", "", "unread", "active", 10, 10),
            (project_id, "2401.00003", "Algebraic Geometry", "", "unread", "active", 20, 20),
            (project_id, "2401.00004", "Solar Wind", "", "unread", "removed", 30, 30),
        ])
    payload = {"idea": "Adaptive graph retrieval", "online_search": False, "use_llm": False}
    base = client.post(path, json=payload).json()
    assert base["project_id"] is None and len(base["prior_art"]) == 2
    response = client.post(path, json=dict(payload, project_id=project_id, max_prior_art=3))
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["project_id"] == project_id
    assert [paper["paper_id"] for paper in report["prior_art"]] == ["2501.00001", "2501.00002", "2401.00003"]
    assert [paper["paper_id"] for paper in report["closest_prior_art"]] == ["2501.00001", "2501.00002"]
    assert "project_shelf" in report["prior_art"][0]["sources"]
    assert report["prior_art"][-1]["matched_terms"] == []
    tight = client.post(path, json=dict(payload, project_id=project_id, max_prior_art=2)).json()
    assert [paper["paper_id"] for paper in tight["prior_art"]] == ["2501.00001", "2501.00002"]
    assert client.post(path, json=dict(payload, project_id="invalid")).status_code == 422
    assert client.post(path, json=dict(payload, project_id=123)).status_code == 422
    assert client.post(path, json=dict(payload, project_id="b" * 32)).status_code == 404


def _wait_job(client, path, *, status):
    deadline = monotonic() + 5
    while True:
        data = client.get(path).json()
        if data["status"] == status or monotonic() >= deadline:
            assert data["status"] == status, data
            return data
        sleep(0.01)


def test_idea_job_publishes_four_stages_and_persists_full_report(client, monkeypatch):
    stages = {"decompose": 15, "search": 45, "red_team": 75, "saving": 95}
    entered = {stage: Event() for stage in stages}
    release = {stage: Event() for stage in stages}
    original = api.idea_validator.validate_idea

    def gated(*args, on_progress, **kwargs):
        def progress(update):
            stage = update["stage"]
            on_progress(update)
            entered[stage].set()
            assert release[stage].wait(5)

        return original(*args, on_progress=progress, **kwargs)

    project_id = "a" * 32
    ProjectStore().create({"request_id": project_id, "title": "课题", "objective": "检索审计"})
    monkeypatch.setattr(api.idea_validator, "validate_idea", gated)
    try:
        created = client.post(IDEA_JOBS, json=dict(IDEA_BODY, project_id=project_id))
        assert created.status_code == 202 and created.headers["cache-control"] == "no-store", created.text
        queued = created.json()
        assert (queued["status"], queued["project_id"], queued["stage"], queued["progress"], queued["elapsed_s"]) == (
            "running", project_id, "queued", 5, 0.0,
        )
        path = f'{IDEA_JOBS}/{queued["job_id"]}'
        assert queued["created_at"] and queued["stage_label"]
        for stage, percent in stages.items():
            assert entered[stage].wait(5), stage
            response = client.get(path)
            assert response.headers["cache-control"] == "no-store"
            job = response.json()
            assert (job["status"], job["stage"], job["progress"]) == ("running", stage, percent)
            if stage == "red_team":
                assert job["prior_art_count"] == 2
            release[stage].set()
        done = _wait_job(client, path, status="done")
        assert done["progress"] == 100
        history = client.get(f'{IDEA_HISTORY}/{done["validation_id"]}')
        assert history.status_code == 200 and history.json() == done["report"]
        assert done["report"]["project_id"] == project_id
        assert done["report"]["kill_test"]["goal"]
        listing = client.get(IDEA_JOBS, params={"project_id": project_id})
        assert listing.headers["cache-control"] == "no-store"
        summary, = listing.json()["items"]
        assert summary["validation_id"] == done["validation_id"] and "report" not in summary
        assert client.get(IDEA_JOBS, params={"active_only": True}).json() == {"items": []}
        assert client.get(IDEA_JOBS, params={"project_id": "b" * 32}).json() == {"items": []}
        assert client.post(path + "/cancel").json()["status"] == "done"
    finally:
        for event in release.values():
            event.set()


def test_idea_jobs_cancel_without_saving_and_keep_capacity_until_worker_exits(client, monkeypatch):
    release = Event()
    original = api.idea_validator.render_markdown

    def gated(report):
        assert release.wait(5)
        return original(report)

    monkeypatch.setattr(api.idea_validator, "render_markdown", gated)
    try:
        first, second = [client.post(IDEA_JOBS, json=IDEA_BODY) for _ in range(2)]
        assert first.status_code == second.status_code == 202
        paths = [f'{IDEA_JOBS}/{response.json()["job_id"]}' for response in (first, second)]
        deadline = monotonic() + 5
        while {client.get(path).json()["stage"] for path in paths} != {"saving"}:
            assert monotonic() < deadline
            sleep(0.01)
        busy = client.post(IDEA_JOBS, json=IDEA_BODY)
        assert busy.status_code == 429 and busy.headers["cache-control"] == "no-store"
        cancelled = client.post(paths[0] + "/cancel")
        assert cancelled.headers["cache-control"] == "no-store"
        assert cancelled.json()["status"] == "cancelled"
        assert client.get(paths[0]).json() == cancelled.json()
        assert len(client.get(IDEA_JOBS, params={"active_only": True}).json()["items"]) == 1
        assert client.post(IDEA_JOBS, json=IDEA_BODY).status_code == 429
    finally:
        release.set()
    done = _wait_job(client, paths[1], status="done")
    assert [item["validation_id"] for item in client.get(IDEA_HISTORY).json()["items"]] == [done["validation_id"]]
    assert client.get(paths[0]).json()["status"] == "cancelled"


@pytest.mark.parametrize("fields,status", [
    ({"project_id": "invalid"}, 422), ({"project_id": "b" * 32}, 404),
    ({"idea": "  "}, 422), ({"idea": "x" * 8001}, 422), ({"max_prior_art": 51}, 422),
])
def test_invalid_idea_job_is_rejected_before_creating_task(client, fields, status):
    response = client.post(IDEA_JOBS, json=dict(IDEA_BODY, **fields))
    assert response.status_code == status and response.headers["cache-control"] == "no-store"
    assert client.get(IDEA_JOBS).json() == {"items": []}


def test_idea_job_failure_sanitizes_error_without_saving_report(client, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("模拟论文库故障")

    monkeypatch.setattr(literature_expand, "expand_and_rank", unavailable)
    created = client.post(IDEA_JOBS, json=IDEA_BODY)
    assert created.status_code == 202
    failed = _wait_job(client, f'{IDEA_JOBS}/{created.json()["job_id"]}', status="failed")
    assert failed["error"] == "请求处理失败，请稍后重试"
    assert "report" not in failed
    assert client.get(IDEA_HISTORY).json() == {"items": []}



@pytest.mark.parametrize(("threshold", "claim", "constraints", "sources", "verified"), [
    ("0.1°C²", "Minimum meaningful MSE change is 0.1°C.", "",
     ["The data are split into training, validation and test."], False),
    (0.5, "The minimum meaningful MSE reduction is 0.5 °C² on the original scale.",
     "The minimum meaningful MSE reduction is 0.5 °C² on the original scale.", [], True),
    ("0.5", "The minimum meaningful MSE reduction is 0.5 °C² on the original scale.", "",
     ["The minimum meaningful MSE reduction is 0.5 °C² on the original scale."], True),
    ("0.5", "The validation MSE is 0.5 on the normalized scale.", "",
     ["The validation MSE is 0.5 on the normalized scale."], False),
])
def test_pilot_metric_requires_explicit_threshold_in_an_independent_source(
        threshold, claim, constraints, sources, verified):
    metric = "Mean squared error (MSE). Minimum meaningful change 0.1°C."
    caller = FakeCaller([json.dumps({
        "metric": "Mean squared error (MSE)", "scale": "°C²", "threshold": threshold, "support": claim,
    })])
    result = api.topic_explorer._pilot_metric(caller, metric, constraints, sources)
    assert "Mean squared error (MSE)" in result
    assert "0.1" not in result
    if verified:
        assert claim in result and "Calibrate the threshold" not in result
    else:
        assert "Calibrate the threshold" in result and "repeat baseline runs" in result
        assert "°C²" not in result


def test_pilot_draft_cannot_supply_the_comparison_missing_from_the_question():
    comparison = {"factor": "forecast horizons", "options": []}
    caller = FakeCaller([json.dumps(comparison)])
    direction = {"question": "How does the error vary across forecast horizons?",
                 "hypothesis": "Informer outperforms ARIMA.", "evidence_ids": ["P1"]}
    draft = {"baseline_and_controls": "Use ARIMA as the baseline.",
             "steps": ["Compare Informer with ARIMA.", "Record the mean squared error."]}
    findings = [{"scope": "direct", "evidence_id": "P1", "quote": "We test different forecast horizons."}]
    assert api.topic_explorer._pilot_support(caller, direction, draft, findings) == []
    call, = caller.requests
    assert call[0] == "topic_pilot_question"
    assert json.loads(call[2]) == {"question": direction["question"]}

@pytest.mark.parametrize(
    ("scope", "quote", "evidence_ids", "direction_count", "expected", "analysis", "single_object", "audit_override"),
    [
        ("direct", "We test adaptive graph retrieval.", ["P1"], 2, "pilot", "complete", False, {}),
        ("adjacent", "We test adaptive graph retrieval.", ["P1"], 2, "survey", "complete", False, {}),
        ("direct", "Testing showed that adaptive graph retrieval always wins.", ["P1"], 2, "survey", "unverified", False, {}),
        ("direct", "We test adaptive graph retrieval.", ["P1", "P99"], 2, "survey", "complete", False, {}),
        ("adjacent", "We test adaptive graph retrieval.", ["P1"], 1, "survey", "complete", False, {}),
        ("direct", "We test adaptive graph retrieval.", ["P1"], 1, "survey", "complete", False, {}),
        ("direct", "We test adaptive graph retrieval.", ["P1"], 0, "survey", "unverified", False, {}),
        pytest.param("direct", "We test adaptive graph retrieval.", ["P1"], 2, "pilot", "complete", True, {},
                     id="single-finding-object"),
        pytest.param("direct", "Testing showed that adaptive graph retrieval always wins.", ["P1"], 2, "survey",
                     "unverified", True, {}, id="single-finding-object-with-fabricated-quote"),
        pytest.param(None, "We test adaptive graph retrieval.", ["P1"], 2, "survey", "unverified", True, {},
                     id="single-finding-object-without-scope"),
        pytest.param("direct", "We test adaptive graph retrieval.", ["P1"], 2, "survey", "complete", False,
                     {"pilot_options": ["small budget", "large budget"]}, id="pilot-changes-unrelated-variable"),
        pytest.param("direct", "We test adaptive graph retrieval.", ["P1"], 2, "survey", "complete", False,
                     {"supporting_findings": [2]}, id="pilot-cites-unavailable-finding"),
    ],
)
def test_topic_experiment_requires_grounded_same_task_evidence(
        client, monkeypatch, scope, quote, evidence_ids, direction_count, expected, analysis, single_object, audit_override):
    queries = ["adaptive graph retrieval", "adaptive graph retrieval datasets", "adaptive graph retrieval failures"]
    experiment = {
        "data_and_split": "Check a public graph retrieval dataset and freeze a held-out graph split.",
        "baseline_and_controls": "Use fixed retrieval and match index, data, and tuning budget.",
        "primary_metric": "Use recall at a fixed candidate budget and estimate spread in baseline repeats.",
        "steps": ["Replay the baseline on the held-out graphs.", "Change only the policy to adaptive routing and repeat."],
        "budget": "Finish the smallest split within the two-hour compute window.",
        "advance": "Proceed if the gain exceeds baseline variation in repeated runs.",
        "stop": "Stop if fixed retrieval matches the proposed approach across repeats.",
        "inconclusive": "Increase repeats if the differences change sign.",
        "follow_up": "Evaluate held-out graph families and remove the routing component for an ablation.",
    }
    direction = {
        "question": "Does adaptive routing improve recall over fixed retrieval under a fixed candidate budget?",
        "hypothesis": "Adaptation helps when graph neighborhoods differ substantially.",
        "competing_explanation": "Extra candidates explain the apparent gain.",
        "why_now": "The smallest shared graph split can distinguish routing effects from budget effects.",
        "evidence_ids": evidence_ids,
    }
    finding = {"evidence_id": "P1", "quote": quote, "observation": "The authors tested adaptive graph retrieval."}
    if scope is not None:
        finding["scope"] = scope
    synthesis = {
        "findings": finding if single_object else [finding],
        "directions": [direction, dict(direction, question="When does sparse routing lose recall?", evidence_ids=[])][:direction_count],
        "gaps": ["Check whether the data and exact train/test splits are published."],
        "experiment": experiment,
    }
    comparison = dict(factor="", options=["adaptive routing", "fixed retrieval"])
    audit = dict(
        pilot_options=["adaptive routing", "fixed retrieval"],
        variable_match=True,
        supporting_findings=[1],
    )
    audit.update(audit_override)
    caller = FakeCaller([json.dumps({"queries": queries}), json.dumps(synthesis),
                         json.dumps(comparison), json.dumps(audit)])
    monkeypatch.setattr(api.topic_explorer.shared, "discovery_caller", lambda *args: (caller, ""))
    payload = {"topic": "Adaptive graph retrieval", "constraints": "Two hours", "online_search": False}
    created = client.post(TOPIC_JOBS, json=payload)
    assert created.status_code == 202 and created.headers["cache-control"] == "no-store"
    done = _wait_job(client, f'{TOPIC_JOBS}/{created.json()["job_id"]}', status="done")
    report = done["report"]
    assert report["queries"] == queries and report["constraints"] == "Two hours"
    assert report["analysis"] == analysis and report["status"] == expected
    if expected == "pilot" or audit_override:
        extract_call, = [request for request in caller.requests if request[0] == "topic_pilot_question"]
        assert json.loads(extract_call[2]) == {"question": direction["question"]}
        audit_call, = [request for request in caller.requests if request[0] == "topic_pilot_audit"]
        audit_input = json.loads(audit_call[2])
        assert audit_input["comparison"] == comparison
        assert set(audit_input) == {"comparison", "pilot", "candidate_findings"}
    if expected == "pilot":
        assert report["experiment"] == dict(experiment, supporting_findings=[1])
        export = client.get(f'{TOPIC_HISTORY}/{report["exploration_id"]}/export')
        assert export.status_code == 200 and "预实验依据" in export.text
        assert "> We test adaptive graph retrieval." in export.text
        assert "**模型解读（待核对）** The authors tested adaptive graph retrieval." in export.text
    else:
        assert report["experiment"] is None
    if analysis == "complete":
        finding, = report["findings"]
        assert finding["quote"] == "We test adaptive graph retrieval."
        assert len(report["directions"]) == direction_count
        assert report["directions"][0]["evidence_ids"] == ["P1"]
    else:
        assert not report["findings"] and not report["directions"]
    assert client.get(f'{TOPIC_HISTORY}/{done["exploration_id"]}').json() == report
    summary, = client.get(TOPIC_HISTORY).json()["items"]
    assert summary["title"] == payload["topic"] and summary["status"] == expected
    assert client.get(IDEA_HISTORY).json() == {"items": []}
    if expected != "pilot":
        return

    handoff = f'{TOPIC_HISTORY}/{report["exploration_id"]}/project-plan'
    saved = client.post(handoff, json={"direction_index": 0}).json()
    project, plan = saved["project"], saved["plan"]
    assert project["stage"] == "experiment" and plan["state"] == "draft"
    assert plan["origin"]["exploration"]["id"] == report["exploration_id"]
    assert plan["tasks"] == [] and TaskStore().list() == []
    assert client.post(handoff, json={"direction_index": 0}).json()["plan"]["id"] == plan["id"]
    other = client.post(handoff, json={"direction_index": 1}).json()
    assert other["project"]["id"] != project["id"]
    assert other["plan"]["origin"]["exploration"]["phase"] == "survey"

    endpoint = f'/api/research-projects/{project["id"]}/plans/{plan["id"]}'
    saved = client.patch(endpoint, json={
        "revision": plan["revision"], "project_revision": project["revision"],
        "content": dict(plan["body"], rationale="Reviewed the proposed holdout before use."),
    })
    assert saved.status_code == 200
    plan = saved.json()["plan"]
    outcome = {"revision": plan["revision"], "decision": "stop", "observations": "Both arms had equal recall."}
    assert client.put(endpoint + "/outcome", json=outcome).status_code == 409
    approval = {"revision": plan["revision"], "project_revision": project["revision"], "due_at": 2000000000}
    approved = client.post(endpoint + "/approve", json=approval).json()["plan"]
    assert approved["state"] == "approved" and len(approved["task_ids"]) == len(plan["body"]["steps"])
    first_task = approved["task_ids"][0]
    result = client.patch(endpoint + f"/tasks/{first_task}", json={"status": "completed"})
    assert result.status_code == 200 and result.json()["plan"]["tasks"][0]["task"]["task_status"] == "completed"
    assert client.patch(endpoint + f'/tasks/{"b" * 32}', json={"status": "completed"}).status_code == 404
    outcome["revision"] = approved["revision"]
    recorded = client.put(endpoint + "/outcome", json=outcome)
    assert recorded.status_code == 200 and recorded.json()["plan"]["outcome"]["decision"] == "stop"
    assert client.put(endpoint + "/outcome", json=outcome).json() == recorded.json()
    assert client.put(endpoint + "/outcome", json=dict(outcome, decision="advance")).status_code == 409
    assert client.post(endpoint + "/approve", json=approval).json()["plan"]["task_ids"] == approved["task_ids"]

    caller.results.append(json.dumps(synthesis))
    next_body = dict(payload, topic=synthesis["directions"][1]["question"], search_queries=[queries[0]],
                     project_id=project["id"], parent_exploration_id=report["exploration_id"], direction_index=1,
                     observations=outcome["observations"], prior_decision="stop")
    next_job = client.post(TOPIC_JOBS, json=next_body).json()
    next_report = _wait_job(client, f'{TOPIC_JOBS}/{next_job["job_id"]}', status="done")["report"]
    synthesis_input = json.loads(caller.requests[-1][2])
    assert synthesis_input["focus_question"] == next_body["topic"]
    assert synthesis_input["prior_decision"] == next_report["prior_decision"] == "stop"
    assert synthesis_input["observations"] == outcome["observations"]
    assert next_report["parent"]["direction_index"] == 1
    assert next_report["status"] == "survey" and next_report["analysis"] == "unverified"
    assert next_report["experiment"] is None and next_report["papers"]


def test_topic_keeps_sources_when_model_and_one_online_source_are_unavailable(client, monkeypatch):
    def openalex_unavailable(url):
        raise HTTPError(url, 503, "", {}, None)

    queries = []

    def arxiv(query, **kwargs):
        queries.append(query)
        return [discovery_arxiv("2501.00123", "Sparse Graph Retrieval on Large Graphs", "We use sparse graph retrieval.")]

    monkeypatch.setattr(literature_expand, "_http_get", openalex_unavailable)
    monkeypatch.setattr(literature_expand.arxiv_search, "run", arxiv)
    response = client.post(TOPIC_JOBS, json={"topic": "如何降低图检索的能耗（graph retrieval）", "use_llm": False})
    done = _wait_job(client, f'{TOPIC_JOBS}/{response.json()["job_id"]}', status="done")
    report = done["report"]
    assert report["analysis"] == "model_unavailable" and report["experiment"] is None
    assert queries == report["queries"]
    assert queries[0] == "graph retrieval"
    assert report["source_warnings"] == ["openalex：HTTP 503"]
    assert {"library", "arxiv"} <= {source for paper in report["papers"] for source in paper["sources"]}


def test_topic_only_publishes_completed_reports_and_rejects_cross_origin(client, monkeypatch):
    entered, release = Event(), Event()

    def waiting(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return {"papers": [], "source_warnings": []}

    monkeypatch.setattr(literature_expand, "expand_and_rank", waiting)
    body = {"topic": "Building energy forecasting", "online_search": False, "use_llm": False}
    assert client.post(TOPIC_JOBS, headers={"origin": "https://example.org"}, json=body).status_code == 403
    assert client.post(TOPIC_JOBS, json=dict(body, topic=" ")).status_code == 422
    try:
        started = client.post(TOPIC_JOBS, json=body).json()
        assert entered.wait(5)
        job, = client.get(TOPIC_JOBS).json()["items"]
        assert job["job_id"] == started["job_id"] and job["stage"] == "search"
        assert client.post(f'{TOPIC_JOBS}/{job["job_id"]}/cancel').json()["status"] == "cancelled"
    finally:
        release.set()
    assert client.get(TOPIC_JOBS).json() == {"items": []}
    assert client.get(TOPIC_HISTORY).json() == {"items": []}


def test_topic_with_no_usable_excerpts_saves_a_survey_with_no_pilot(client):
    payload = {"topic": "陶釉色泽的季节变化", "online_search": False, "use_llm": False}
    created = client.post(TOPIC_JOBS, json=payload).json()
    done = _wait_job(client, f'{TOPIC_JOBS}/{created["job_id"]}', status="done")
    report = done["report"]
    assert report["status"] == "survey" and report["analysis"] == "no_excerpts"
    assert report["experiment"] is None and not report["papers"] and not report["queries"]


def test_topic_cancel_stops_a_supported_model_stream(client, monkeypatch):
    entered, stopped, closed = Event(), Event(), Event()

    class HeldModel:
        model = "test-stream"
        supports_stream_control = True

        def iter_chat_full(self, system, user, *, stream_control, **kwargs):
            stream_control._add_stop_callback(stopped.set)
            entered.set()
            try:
                assert stopped.wait(5)
                stream_control.check()
                yield {"text": "{}", "done": True}
            finally:
                closed.set()

    caller = Caller(HeldModel(), api._state_path(), "topic-stop", budget_tokens=4000)
    monkeypatch.setattr(api.topic_explorer.shared, "discovery_caller", lambda *args: (caller, ""))
    started = client.post(TOPIC_JOBS, json={"topic": "Adaptive graph retrieval", "online_search": False,
                                           "search_queries": ["adaptive graph retrieval"]}).json()
    assert entered.wait(5)
    path = f'{TOPIC_JOBS}/{started["job_id"]}'
    assert client.get(path).json()["stage"] == "synthesis"
    assert client.post(path + "/cancel").json()["status"] == "cancelled"
    assert closed.wait(5)
    assert client.get(TOPIC_HISTORY).json() == {"items": []}


def test_topic_retains_valid_model_queries_when_other_queries_fail_validation(client, monkeypatch):
    caller = FakeCaller([json.dumps({"queries": ["跨建筑能耗预测", "cross-building energy forecasting", "training: datasets"]})])
    monkeypatch.setattr(api.topic_explorer.shared, "discovery_caller", lambda *args: (caller, ""))
    payload = {"topic": "跨建筑能耗预测", "online_search": False}
    created = client.post(TOPIC_JOBS, json=payload).json()
    done = _wait_job(client, f'{TOPIC_JOBS}/{created["job_id"]}', status="done")
    assert done["report"]["queries"] == [
        "cross-building energy forecasting", "cross-building energy forecasting datasets",
        "cross-building energy forecasting limitations",
    ]
    assert done["report"]["status"] == "survey"


def test_topic_survey_can_be_saved_into_a_project_with_a_traceable_next_round(client):
    body = {"topic": "Adaptive graph retrieval", "search_queries": ["graph retrieval benchmark"],
            "online_search": False, "use_llm": False}
    started = client.post(TOPIC_JOBS, json=body).json()
    report = _wait_job(client, f'{TOPIC_JOBS}/{started["job_id"]}', status="done")["report"]
    assert report["queries"] == body["search_queries"] and report["query_source"] == "user"
    url = f'{TOPIC_HISTORY}/{report["exploration_id"]}'
    export = client.get(url + "/export")
    assert export.status_code == 200 and "Adaptive graph retrieval" in export.text
    assert export.headers["cache-control"] == "no-store" and "attachment" in export.headers["content-disposition"]
    assert client.post(url + "/project-plan", json={}, headers={"Origin": "https://example.org"}).status_code == 403

    pid = "c" * 32
    store = ProjectStore()
    store.create({"request_id": pid, "title": "Research"})
    store.update(pid, {"revision": 1, "stage": "idea"})
    save_body = {"project_id": pid, "project_revision": 1}
    assert client.post(url + "/project-plan", json=save_body).status_code == 409
    saved = client.post(url + "/project-plan", json=dict(save_body, project_revision=2)).json()
    assert saved["project"]["id"] == pid and saved["project"]["stage"] == "idea"
    assert saved["plan"]["origin"]["exploration"]["phase"] == "survey"
    followup = dict(body, project_id=pid, parent_exploration_id=report["exploration_id"], observations="Need a public baseline.")
    assert client.post(TOPIC_JOBS, json=dict(followup, direction_index=1)).status_code == 422
    job = client.post(TOPIC_JOBS, json=followup).json()
    result = _wait_job(client, f'{TOPIC_JOBS}/{job["job_id"]}', status="done")["report"]
    assert result["parent"]["exploration_id"] == report["exploration_id"]
    assert result["project_id"] == pid and result["observations"] == followup["observations"]


def test_topic_project_and_plan_creation_roll_back_together(client, monkeypatch):
    started = client.post(TOPIC_JOBS, json={"topic": "Graph retrieval", "use_llm": False, "online_search": False}).json()
    report = _wait_job(client, f'{TOPIC_JOBS}/{started["job_id"]}', status="done")["report"]

    def fail(*args):
        raise OSError("test: failed draft storage")

    monkeypatch.setattr(research_plans.PlanStore, "_insert", staticmethod(fail))
    assert client.post(f'{TOPIC_HISTORY}/{report["exploration_id"]}/project-plan', json={}).status_code == 503
    assert ProjectStore().list() == []


def test_idea_job_history_evicts_oldest_receipt_but_preserves_saved_report(client):
    oldest = None
    for _ in range(51):
        created = client.post(IDEA_JOBS, json=IDEA_BODY)
        assert created.status_code == 202
        done = _wait_job(client, f'{IDEA_JOBS}/{created.json()["job_id"]}', status="done")
        if oldest is None:
            oldest = done
    summaries = client.get(IDEA_JOBS).json()["items"]
    assert len(summaries) == 50 and summaries[0]["job_id"] == done["job_id"]
    assert client.get(f'{IDEA_JOBS}/{oldest["job_id"]}').status_code == 404
    assert client.get(f'{IDEA_HISTORY}/{oldest["validation_id"]}').json() == oldest["report"]


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/seed-expansions", None),
    ("GET", "/idea-validations/" + "1" * 32, None),
    ("POST", "/seed-expand", {"paper_id": "2501.00001", "use_llm": False}),
    ("POST", "/idea-validate", {"idea": "Adaptive graph retrieval"}),
    ("POST", "/idea-validate/jobs", IDEA_BODY),
    ("GET", "/idea-validate/jobs", None),
    ("GET", "/idea-validate/jobs/unknown", None),
    ("POST", "/idea-validate/jobs/unknown/cancel", None),
    ("POST", "/seed-expansions/" + "1" * 32 + "/build-project", {}),
    ("POST", "/idea-validations/" + "1" * 32 + "/build-project", {}),
])
def test_cross_origin_is_rejected(client, method, path, body):
    response = client.request(method, "/api/discovery" + path, json=body,
                              headers={"Origin": "https://untrusted.example", "Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403
    if "/jobs" in path:
        assert response.headers["cache-control"] == "no-store"


def test_validation_and_server_registration(client):
    assert client.post("/api/discovery/seed-expand", json={
        "arxiv_id": "bad", "use_llm": False,
    }).status_code == 422
    assert client.post("/api/discovery/idea-validate", json={"idea": "test", "max_prior_art": "12"}).status_code == 422
    from app.backend.server import create_app

    routes = create_app().openapi()["paths"]
    assert "/api/discovery/seed-expand" in routes
    assert set(routes[IDEA_JOBS]) == {"get", "post"}
    assert "get" in routes[IDEA_JOBS + "/{job_id}"]
    assert "post" in routes[IDEA_JOBS + "/{job_id}/cancel"]
    assert "/api/discovery/idea-validations/{validation_id}/build-project" in routes
