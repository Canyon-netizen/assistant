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
