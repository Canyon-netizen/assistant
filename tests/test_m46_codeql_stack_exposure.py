"""客户端错误响应不得带出内部异常、路径或令牌。"""
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import designer, paper_duplicates, paper_import, research_reports
from app.backend.config import _safe_client_error

SECRET = "secret /internal/path/token=xyz"


@pytest.mark.parametrize("error", [RuntimeError, ValueError, OSError, KeyError])
def test_unknown_exceptions_have_static_messages(error):
    assert _safe_client_error(error(SECRET)) == "请求处理失败，请稍后重试"


def test_duplicate_route_hides_internal_exception(monkeypatch):
    monkeypatch.setattr(paper_duplicates, "find_duplicates", Mock(side_effect=RuntimeError(SECRET)))
    app = FastAPI()
    paper_duplicates.register_duplicate_routes(app)
    response = TestClient(app).get("/api/papers/duplicates")
    assert response.status_code == 200
    assert response.json()["status"] == "error"
    assert SECRET not in response.text
    assert "RuntimeError" not in response.text


def test_designer_history_hides_internal_exception(monkeypatch):
    monkeypatch.setattr(designer, "_store", Mock(side_effect=RuntimeError(SECRET)))
    app = FastAPI()
    designer.register_designer_routes(app)
    response = TestClient(app).get("/api/design/history")
    assert response.status_code == 200
    assert response.json()["status"] == "error"
    assert SECRET not in response.text


def test_pdf_import_hides_internal_exception(monkeypatch):
    monkeypatch.setattr(paper_import, "import_pdf_bytes", Mock(side_effect=RuntimeError(SECRET)))
    app = FastAPI()
    paper_import.register_paper_import_routes(app)
    response = TestClient(app).post("/api/papers/import?filename=paper.pdf", content=b"%PDF-test")
    assert response.status_code == 200
    assert response.json()["status"] == "error"
    assert SECRET not in response.text


def test_report_storage_hides_internal_exception(monkeypatch):
    monkeypatch.setattr(research_reports, "ReportStore", Mock(side_effect=OSError(SECRET)))
    app = FastAPI()
    research_reports.register_report_routes(app)
    response = TestClient(app).get("/api/proactive/daily-report")
    assert response.status_code == 503
    assert set(response.json()) == {"detail"}
    assert SECRET not in response.text


def test_workflow_templates_hide_internal_exception(monkeypatch):
    from app.backend import workflows_api

    monkeypatch.setattr(workflows_api, "_load_library", Mock(side_effect=RuntimeError(SECRET)))
    app = FastAPI()
    workflows_api.register_workflow_routes(app)
    response = TestClient(app).get("/api/workflows")
    assert response.status_code == 200
    assert response.json() == {"status": "degraded", "templates": [],
                               "error": "请求处理失败，请稍后重试"}


@pytest.mark.parametrize("error", [ValueError, OSError])
def test_meeting_input_errors_preserve_status_without_internal_text(monkeypatch, error):
    from app.backend import meeting_pptx_api

    monkeypatch.setattr(meeting_pptx_api.meeting_pptx, "inspect_template",
                        Mock(side_effect=error(SECRET)))
    app = FastAPI()
    meeting_pptx_api.register_meeting_pptx_routes(app)
    response = TestClient(app).post("/api/group-meeting/pptx/inspect",
                                    json={"template_path": "template.pptx"})
    assert response.status_code == (422 if error is ValueError else 503)
    assert SECRET not in response.text


def test_meeting_pptx_result_sanitizes_model_note_without_dropping_fields():
    from app.backend import meeting_pptx_api

    deck = {
        "deck_id": "d1",
        "parent_deck_id": None,
        "revision": 1,
        "project_id": "p1",
        "title": "组会",
        "presenter": "研究者",
        "date_str": "2026-12-06",
        "paper_ids": ["p-1"],
        "mode": "deterministic",
        "model": "",
        "template_path": "/tmp/t.pptx",
        "output_path": "/tmp/o.pptx",
        "created_at": "2026-12-06T00:00:00Z",
        "slide_count": 2,
        "slides_summary": [],
        "deck_plan": {
            "cover": {"title": "组会"},
            "slides": [],
            "template_outline": {},
            "progress_context": {},
            "evidence_numbers": ["91.5%"],
            "model_note": f"生成计划使用离线版式：{SECRET}",
        },
        "qa_report": {"passed": True},
    }
    res = meeting_pptx_api._result(deck)
    assert res["qa_report"] == {"passed": True}
    assert res["deck"]["deck_plan"]["evidence_numbers"] == ["91.5%"]
    note = res["deck"]["deck_plan"]["model_note"]
    assert SECRET not in note
    assert "离线" in note


def test_chat_friendly_failure_never_echoes_raw_exception():
    from app.backend import chat
    from app.backend.generation_attempts import public_exception_failure
    from core.runtime_relay_client import BudgetHardStopError, SutFailClosedError

    assert SECRET not in str(public_exception_failure(RuntimeError(SECRET)))
    budget_err = chat._friendly_llm_failure(BudgetHardStopError({"reason": SECRET}))
    sut_err = chat._friendly_llm_failure(SutFailClosedError({"reason": SECRET}))
    assert budget_err.summary["code"] == "budget_hard_stop" and SECRET not in str(budget_err)
    assert sut_err.summary["code"] == "sut_fail_closed" and SECRET not in str(sut_err)


def test_agent_hub_workspace_path_blocks_symlink_intermediate_dir(tmp_path):
    from fastapi import HTTPException
    from app.backend.agent_hub import _workspace_path

    root = tmp_path / "repo"
    (root / "a" / "b").mkdir(parents=True)
    assert _workspace_path(root, "a/b/file.py") == root / "a" / "b" / "file.py"
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(HTTPException):
        _workspace_path(root, "link/escape.py")


def test_nightly_ingest_uses_constant_limit_arg_and_shell_false(tmp_path, monkeypatch):
    from core import quota_command_center as qcc

    script = tmp_path / "nightly_paper_ingest.py"
    script.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr(qcc.paths, "is_frozen", lambda: False)
    monkeypatch.setattr(qcc, "_nightly_ingest_script", lambda: script)
    monkeypatch.setattr(qcc, "_nightly_ingest_pid", lambda _pid: False)
    captured = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return Mock(pid=43210)

    monkeypatch.setattr(qcc.subprocess, "Popen", fake_popen)
    with pytest.raises(ValueError):
        qcc.trigger_nightly_ingest(data_dir=tmp_path, quota_dir=tmp_path, max_new_papers=True)
    res = qcc.trigger_nightly_ingest(data_dir=tmp_path, quota_dir=tmp_path, max_new_papers=12)
    assert res["status"] == "ok" and res["max_new_papers"] == 12
    assert captured["cmd"][captured["cmd"].index("--max-new-papers") + 1] == "12"
    assert captured["kwargs"]["shell"] is False
