"""投稿自查与 Rebuttal 的真实存储、路由和任务关联。"""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat
from app.backend.project_chat import project_context
from app.backend.research_projects import STAGES, ProjectStore, register_research_project_routes
from app.backend.submission_rebuttal import register_submission_rebuttal_routes
from app.backend.tasks import TaskStore
from workflows.definitions import validate_source
from workflows.engine import load_workflow
from workflows.library import TemplateLibrary

PID = "a" * 32
OTHER_PID = "b" * 32
API = "/api/research-projects"
SUBMISSIONS = f"{API}/{PID}/submission-checks"
REBUTTALS = f"{API}/{PID}/rebuttals"
MANUSCRIPT = "# Abstract\nAn overview.\n## 1. Method\nTODO add detail.\n## Results\nSee Fig. 2 and Table 1. ???"
COMMENTS = """Reviewer 1:
W1. Please add an ablation and a baseline.
Explain the experimental setup.
Q1: Why use this architecture?
## R2: 1. Discuss limitations.
2) Cite related work.
- 补充复现实验。"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    app = FastAPI()
    register_research_project_routes(app)
    register_submission_rebuttal_routes(app)
    ProjectStore().create({"request_id": PID, "title": "研究项目", "objective": "核实实验证据"})
    with TestClient(app) as http:
        yield http


def create_rebuttal(client, **fields):
    body = {"reviewer_comments": COMMENTS, "use_llm": False, **fields}
    response = client.post(REBUTTALS, json=body)
    assert response.status_code == 200, response.text
    return response.json()["rebuttal"]


def item_path(rebuttal, entry=0):
    return f"{REBUTTALS}/{rebuttal['id']}/items/{rebuttal['items'][entry]['id']}"


def test_stage_store_patch_and_chat(client):
    store = ProjectStore()
    assert STAGES[STAGES.index("paper_review") + 1] == "rebuttal"
    p = store.create({"request_id": OTHER_PID, "title": "审稿阶段", "objective": "回复意见", "stage": "rebuttal"})
    assert p["stage"] == "rebuttal"
    response = client.patch(f"{API}/{PID}", json={"revision": 1, "stage": "rebuttal"})
    assert response.status_code == 200
    assert store.get(PID)["stage"] == "rebuttal"
    context, state = project_context({"research_project": {"id": PID, "title_at_bind": "研究项目"}})
    assert state["stage"] == "rebuttal" and state["state"] == "used"
    assert "审稿回复 (Rebuttal)" in context


@pytest.mark.parametrize("name,step_ids", [
    ("paper_submission_prep", ["rule_check", "venue_audit"]),
    ("paper_rebuttal", ["triage", "draft_rebuttal"]),
])
def test_builtin_workflows(name, step_ids):
    templates = Path(__file__).resolve().parents[2] / "workflows" / "templates"
    path = templates / f"{name}.yaml"
    lib = TemplateLibrary()
    assert lib.load_from_directory(str(templates), path.name) == 1
    spec = load_workflow(str(path))
    assert spec == validate_source(path.read_text(encoding="utf-8"), name)
    assert lib.get(name).category == "writing"
    assert [step["id"] for step in spec["steps"]] == step_ids
    assert spec["steps"][1]["depends_on"] == [step_ids[0]]


def test_deterministic_checks_and_history(client):
    response = client.post(SUBMISSIONS, json={"manuscript_text": MANUSCRIPT, "use_llm": False})
    assert response.status_code == 200, response.text
    check = response.json()["check"]
    assert check["mode"] == "deterministic"
    assert check["report"]["venue_review"] is None
    entries = {entry["key"]: entry for entry in check["report"]["checklist"]}
    assert entries["placeholders"]["status"] == "fail"
    assert "TODO" in entries["placeholders"]["detail"] and "???" in entries["placeholders"]["detail"]
    assert entries["limitations_ethics"]["status"] == "warn"
    assert entries["introduction_method"]["status"] == "pass"
    assert entries["citation_check"]["status"] == "warn"
    assert check["report"]["counts"]["figure_references"] == 1
    assert check["report"]["counts"]["table_references"] == 1
    assert "本地检查清单" in check["markdown"]
    newer = client.post(SUBMISSIONS, json={"manuscript_text": "Abstract: Copy.", "use_llm": False}).json()["check"]
    assert client.get(SUBMISSIONS).json() == {"status": "ok", "items": [newer, check]}


def test_submission_local_file_and_validation(client, tmp_path):
    path = tmp_path / "draft.tex"
    path.write_text(r"\begin{abstract}Overview\end{abstract}" "\n" r"\section{Ethics} TBD", encoding="utf-8")
    response = client.post(SUBMISSIONS, json={"manuscript_path": str(path), "use_llm": False})
    assert response.status_code == 200, response.text
    entries = {entry["key"]: entry["status"] for entry in response.json()["check"]["report"]["checklist"]}
    assert entries["abstract"] == entries["limitations_ethics"] == "pass"
    assert entries["placeholders"] == "fail"
    assert client.post(SUBMISSIONS, json={"manuscript_text": " \n "}).status_code == 422
    assert client.post(SUBMISSIONS, json={"manuscript_text": MANUSCRIPT, "manuscript_path": "/nonexistent",
                                          "use_llm": False}).status_code == 200
    invalid = tmp_path / "invalid.md"
    invalid.write_bytes(b"\xff")
    large = tmp_path / "large.txt"
    large.write_bytes(b"a" * (500 * 1024 + 1))
    directory = tmp_path / "folder.md"
    directory.mkdir()
    symlink = tmp_path / "link.md"
    symlink.symlink_to(path)
    for rejected in (invalid, large, directory, symlink, tmp_path / "missing.md"):
        assert client.post(SUBMISSIONS, json={"manuscript_path": str(rejected)}).status_code == 422


@pytest.mark.parametrize("collection,data", [
    ("submission-checks", {"manuscript_text": MANUSCRIPT}),
    ("rebuttals", {"reviewer_comments": COMMENTS}),
])
def test_missing_and_invalid_projects(client, collection, data):
    for method in ("GET", "POST"):
        options = {"json": data} if method == "POST" else {}
        assert client.request(method, f"{API}/{OTHER_PID}/{collection}", **options).status_code == 404
        assert client.request(method, f"{API}/invalid/{collection}", **options).status_code == 422


def test_llm_submission_review_and_degradation(client, monkeypatch):
    review = {
        "overall_readiness": "major_revision", "strengths": ["实验设置可读"], "weaknesses": ["缺少消融"],
        "must_fix": ["补消融"], "nice_to_have": ["调整图例"], "venue_notes": "请核对匿名要求",
    }

    class Model:
        def chat_full(self, system, user, temperature):
            assert "严禁编造" in system
            assert json.loads(user)["experiment_notes"] == "基线已运行"
            return {"text": f"```json\n{json.dumps(review, ensure_ascii=False)}\n```"}

    monkeypatch.setattr(chat, "build_llm_client", lambda: (Model(), ""))
    body = {"manuscript_text": MANUSCRIPT, "experiment_notes": "基线已运行"}
    response = client.post(SUBMISSIONS, json=body)
    assert response.status_code == 200, response.text
    check = response.json()["check"]
    assert check["mode"] == "llm"
    assert check["report"]["venue_review"] == review
    assert "投稿前必改" in check["markdown"]

    review["overall_readiness"] = "made_up"
    for unavailable in (False, True):
        if unavailable:
            monkeypatch.setattr(chat, "build_llm_client", lambda: (None, "未配置"))
        degraded = client.post(SUBMISSIONS, json=body).json()["check"]
        assert degraded["mode"] == "deterministic"
        assert degraded["report"]["venue_review"] is None
        assert degraded["report"]["degradation_note"]
        assert degraded["report"]["checklist"] == check["report"]["checklist"]


def test_deterministic_rebuttal_has_ordered_reviewers_and_experiments(client):
    assert client.post(REBUTTALS, json={"reviewer_comments": "\n "}).status_code == 422
    rebuttal = create_rebuttal(client)
    assert rebuttal["mode"] == "deterministic"
    items = rebuttal["items"]
    assert [item["reviewer"] for item in items] == ["R1", "R1", "R2", "R2", "R2"]
    assert [item["category"] for item in items] == [
        "experiment", "clarification", "limitation", "related_work", "experiment",
    ]
    assert [item["needs_experiment"] for item in items] == [True, False, False, False, True]
    assert items[1]["severity"] == "question"
    assert "Explain the experimental setup." in items[0]["concern"]
    assert "[待补实验结果]" in items[0]["response_draft"]
    assert "Rebuttal 补实验跟踪表" in rebuttal["markdown"]
    newer = create_rebuttal(client, reviewer_comments="Clarify the method.")
    assert client.get(REBUTTALS).json() == {"status": "ok", "items": [newer, rebuttal]}


def test_llm_rebuttal_uses_evidence_and_marks_missing_results(client, monkeypatch):
    draft = dict(reviewer="R1", severity="major", category="experiment", concern="补充消融",
                 needs_experiment=True, suggested_experiment="保留相同训练预算",
                 response_draft="感谢审稿人。我们将补充消融。", evidence_note="")

    class Model:
        def chat(self, system, user, temperature):
            assert "严禁编造" in system
            assert json.loads(user)["manuscript_summary"] == "方法与现有结果"
            return json.dumps({"items": [draft]}, ensure_ascii=False)

    monkeypatch.setattr(chat, "build_llm_client", lambda: (Model(), ""))
    parameters = {"use_llm": True, "manuscript_summary": "方法与现有结果"}
    result = create_rebuttal(client, **parameters)
    assert result["mode"] == "llm"
    assert result["items"][0]["response_draft"].endswith("[待补实验结果]")
    draft["response_draft"] = "补充消融准确率为 91.2%。"
    result = create_rebuttal(client, **parameters, new_evidence="消融准确率 91.2%。")
    assert result["mode"] == "llm"
    assert result["items"][0]["status"] == "drafted"
    assert "91.2%" in result["markdown"]
    result = create_rebuttal(client, **parameters)
    assert result["mode"] == "deterministic"
    assert "91.2%" not in result["markdown"]


def test_patch_updates_item_and_markdown(client):
    rebuttal = create_rebuttal(client)
    path = item_path(rebuttal)
    update = {"status": "done", "response_draft": "已补充所需对照。", "evidence_note": "请见补充材料。"}
    response = client.patch(path, json=update)
    assert response.status_code == 200, response.text
    result = response.json()
    assert all(result["item"][key] == value for key, value in update.items())
    current = result["rebuttal"]
    assert current["updated_at"] > rebuttal["updated_at"]
    assert current["items"][1:] == rebuttal["items"][1:]
    assert update["response_draft"] in current["markdown"]
    assert update["evidence_note"] in current["markdown"]
    assert client.get(REBUTTALS).json()["items"] == [current]
    assert client.patch(path, json={"status": "other"}).status_code == 422
    assert client.patch(path.rsplit("/", 1)[0] + "/" + "c" * 32, json=update).status_code == 404

    ProjectStore().create({"request_id": OTHER_PID, "title": "另一项目", "objective": "其他目标"})
    assert client.patch(path.replace(PID, OTHER_PID, 1), json=update).status_code == 404


def test_create_task_concurrent_idempotency_and_native_task_description(client):
    rebuttal = create_rebuttal(client)
    path = item_path(rebuttal) + "/create-task"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: client.post(path), range(2)))
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    result = first.json()
    assert second.json() == result
    task = result["task"]
    assert task["title"].startswith("[Rebuttal · R1] ")
    assert rebuttal["items"][0]["concern"] in task["description"]
    assert rebuttal["items"][0]["suggested_experiment"] in task["description"]
    assert TaskStore().get(task["id"])["description"] == task["description"]
    assert [entry["id"] for entry in TaskStore().list()] == [task["id"]]
    assert [link["task_id"] for link in ProjectStore().get(PID)["tasks"]] == [task["id"]]
    assert result["item"]["linked_task_id"] == task["id"]
    assert result["item"]["status"] == "running_exp"
    assert task["id"] in result["rebuttal"]["markdown"]
    assert client.get(REBUTTALS).json()["items"] == [result["rebuttal"]]


def test_retry_recovers_after_project_link_failure(client, monkeypatch):
    rebuttal = create_rebuttal(client)
    path = item_path(rebuttal) + "/create-task"
    with monkeypatch.context() as patch:
        def fail_link(*args, **kwargs):
            raise sqlite3.OperationalError("暂时无法关联")
        patch.setattr(ProjectStore, "link", fail_link)
        assert client.post(path).status_code == 503
    tasks = TaskStore().list()
    assert len(tasks) == 1
    assert not ProjectStore().get(PID)["tasks"]
    assert client.get(REBUTTALS).json()["items"] == [rebuttal]
    response = client.post(path)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["id"] == tasks[0]["id"]
    assert len(TaskStore().list()) == 1


def test_submission_exposes_top_level_fields_for_frontend_contract(client, monkeypatch):
    review = {
        "overall_readiness": "minor_revision", "strengths": ["复现链路完整"], "weaknesses": ["缺分辨率消融"],
        "must_fix": ["补 1080p 对照"], "nice_to_have": ["补图表说明"], "venue_notes": "注意匿名化",
    }

    class Model:
        def chat_full(self, system, user, temperature, thinking=None, max_tokens=None):
            assert thinking is False
            assert max_tokens == 4096
            return {"text": json.dumps(review, ensure_ascii=False)}

    monkeypatch.setattr(chat, "build_llm_client", lambda: (Model(), ""))
    created = client.post(SUBMISSIONS, json={"manuscript_text": MANUSCRIPT, "use_llm": True}).json()["check"]
    assert created["checklist"] == created["report"]["checklist"]
    assert created["llm_review"] == review
    assert created["degradation_note"] == ""
    listed = client.get(SUBMISSIONS).json()["items"]
    assert listed == [created]


def test_rebuttal_header_rating_and_reviewer_quoted_specs(client, monkeypatch):
    comments = """Reviewer 1 (Score: 5 / Borderline Reject):
W1. Compare 704px vs 1080p resolution across 2-3 new baselines.
Reviewer 2 (评分 6):
Q1: Explain Section 3.2 design."""
    det = create_rebuttal(client, reviewer_comments=comments, use_llm=False)
    assert [(i["reviewer"], i["concern"]) for i in det["items"]] == [
        ("R1", "Compare 704px vs 1080p resolution across 2-3 new baselines."),
        ("R2", "Explain Section 3.2 design."),
    ]

    drafts = [
        dict(reviewer="R1", severity="major", category="experiment",
             concern="Compare 704px vs 1080p resolution across 2-3 new baselines.",
             needs_experiment=True, suggested_experiment="Run 1080p on 2-3 baselines",
             response_draft="感谢 R1。我们将在第 4 节表 2 中补充 704px 与 1080p 的 2 到 3 个基线消融，并在 NeurIPS 2026 相机就绪版更新。[待补实验结果]",
             evidence_note="1) 当前摘要已有 72.0% 结果；2) 1080p 补测待完成。"),
        dict(reviewer="R2", severity="question", category="clarification",
             concern="Explain Section 3.2 design.", needs_experiment=False, suggested_experiment="",
             response_draft="感谢 R2。我们在第 3.2 节中详细说明了该 3D 场景协议。",
             evidence_note="见第 3.2 节与图 1。"),
    ]

    class Model:
        def chat_full(self, system, user, temperature, thinking=None, max_tokens=None):
            assert thinking is False
            assert max_tokens == 4096
            return {"text": json.dumps({"items": drafts}, ensure_ascii=False)}

    monkeypatch.setattr(chat, "build_llm_client", lambda: (Model(), ""))
    res = create_rebuttal(
        client, use_llm=True, venue="NeurIPS 2026",
        reviewer_comments=comments, manuscript_summary="当前 VLM 准确率为 72.0%。",
    )
    assert res["mode"] == "llm"
    assert len(res["items"]) == 2
    assert "704px" in res["items"][0]["response_draft"]
    assert res["items"][1]["status"] == "drafted"
