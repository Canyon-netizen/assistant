"""真实 SQLite 和 OOXML 的组会 PPT 本机 API 回归。"""
from contextlib import closing
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pptx import Presentation

from app.backend.meeting_pptx_api import register_meeting_pptx_routes
from app.backend.research_projects import ProjectStore
from db import connect
from mcp_server.state import add_feedback, connect_state
from tests.reading.test_meeting_pptx import ZJU_OUTLINE, ZJU_PROGRESS, mock_progress_template, mock_template


API = "/api/group-meeting/pptx"
PAPER = "2611.26516v1"
PROJECT = "a" * 32
SAME_ORIGIN = {"Origin": "http://127.0.0.1:7860", "Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    with closing(connect(str(tmp_path / "papers.db"))) as papers, papers:
        papers.execute("INSERT INTO papers(id,title,abstract,year) VALUES (?,?,?,2026)",
                       (PAPER, "Graph Encoders", "We use graph encoders for sparse prediction."))
        papers.execute("INSERT INTO chunks(id,paper_id,seq,section,text) VALUES (811,?,0,'Results',?)",
                       (PAPER, "The encoder reached 91.5% accuracy on GraphBench."))
    with closing(connect_state()) as state:
        add_feedback(state, PAPER, "meeting")
    ProjectStore().create({"request_id": PROJECT, "title": "课题", "objective": "实验"})
    app = FastAPI()
    register_meeting_pptx_routes(app)
    with TestClient(app, base_url=SAME_ORIGIN["Origin"], client=("127.0.0.1", 50000)) as client:
        yield client, mock_template(tmp_path / "template.pptx")


def test_all_six_endpoints(api):
    client, template = api
    assert client.get(API).json() == {"items": []}
    inspected = client.post(API + "/inspect", json={"template_path": str(template)}, headers=SAME_ORIGIN)
    assert inspected.status_code == 200
    assert inspected.json()["slide_count"] == 2
    response = client.post(API + "/generate", json={
        "template_path": str(template), "use_llm": False, "project_id": PROJECT,
        "title": "图编码组会", "presenter": "陈同学",
    }, headers=SAME_ORIGIN)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    first = response.json()["deck"]
    assert response.json()["qa_report"] == first["qa_report"]
    assert first["paper_ids"] == [PAPER] and first["qa_report"]["passed"]
    path = API + "/" + first["deck_id"]
    assert client.get(path).json() == first
    revised = client.post(path + "/revise", json={"instructions": "删掉第 2 页", "use_llm": False})
    assert revised.status_code == 200, revised.text
    second = revised.json()["deck"]
    assert second["parent_deck_id"] == first["deck_id"] and second["revision"] == 2
    history = client.get(API, params={"project_id": PROJECT, "limit": 1}).json()["items"]
    assert [item["deck_id"] for item in history] == [second["deck_id"]]
    assert client.get(API, params={"project_id": "b" * 32}).json() == {"items": []}
    download_path = f"{API}/{second['deck_id']}/download"
    download = client.get(download_path)
    assert download.headers["content-type"] == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    assert "attachment" in download.headers["content-disposition"]
    assert download.content.startswith(b"PK")
    assert len(Presentation(BytesIO(download.content)).slides) == 3
    assert client.get(path + "/download").status_code == 200
    Path(second["output_path"]).unlink()
    assert client.get(download_path).status_code == 404


@pytest.mark.parametrize("headers", [{"Origin": "https://outside.test"}, {"Sec-Fetch-Site": "same-site"},
                                    {"Origin": "http://localhost:7860"}, {"Host": "outside.test"}])
def test_guard_covers_every_route(api, headers):
    client, template = api
    path = API + "/unknown"
    for method, endpoint, body in (
        ("POST", API + "/inspect", {"template_path": str(template)}),
        ("POST", API + "/generate", {"template_path": str(template)}),
        ("POST", path + "/revise", {"instructions": "删除第 2 页"}),
        ("GET", API, None), ("GET", path, None), ("GET", path + "/download", None),
    ):
        assert client.request(method, endpoint, json=body, headers=headers).status_code == 403
    assert client.get(API).json() == {"items": []}


def test_validation_errors_do_not_create_versions(api):
    client, template = api
    assert client.post(API + "/inspect", json={"template_path": str(template.with_suffix(".zip"))}).status_code == 422
    assert client.post(API + "/inspect", json={"template_path": str(template.with_name("missing.pptx"))}).status_code == 404
    assert client.post(API + "/generate", json={"template_path": str(template), "use_llm": "false"}).status_code == 422
    assert client.post(API + "/generate", json={
        "template_path": str(template), "output_path": str(template), "use_llm": False,
    }).status_code == 422
    assert client.get(API + "/missing").status_code == 404
    assert client.post(API + "/missing/revise", json={"instructions": "删除第 2 页"}).status_code == 404
    assert client.get(API).json() == {"items": []}


@pytest.mark.parametrize("use_file", [False, True])
def test_progress_generate_and_revise(api, use_file):
    client, template = api
    template = mock_progress_template(template.with_name("sectioned.pptx"))
    inspected = client.post(API + "/inspect", json={"template_path": str(template)})
    assert inspected.json()["template_outline"] == ZJU_OUTLINE
    request = dict(template_path=str(template), use_llm=False, project_id=PROJECT)
    if use_file:
        path = template.with_name("本周进展.md")
        path.write_text("## 实验结果\n- 延迟降至 14.25 ms", encoding="utf-8")
        request["progress_path"] = str(path)
    else:
        request["progress"] = {"results": "延迟降至 14.25 ms"}
    response = client.post(API + "/generate", json=request)
    assert response.status_code == 200, response.text
    deck = response.json()["deck"]
    assert deck["qa_report"]["passed"]
    assert [slide["section"] for slide in deck["slides_summary"]] == [None, "agenda", "papers", "papers"] + ["progress"] * 4
    assert [slide["title"] for slide in deck["slides_summary"][-4:]] == ZJU_PROGRESS
    assert deck["deck_plan"]["slides"][-2]["bullets"] == ["延迟降至 14.25 ms"]
    invalid = client.post(API + "/generate", json=dict(request, progress="本文", progress_path=str(template)))
    assert invalid.status_code == 422 and "二选一" in invalid.json()["detail"]
    revised = client.post(f"{API}/{deck['deck_id']}/revise", json={
        "instructions": "2.4 TODO 改为：在手机端复测", "use_llm": False,
    })
    assert revised.status_code == 200, revised.text
    result = revised.json()["deck"]
    assert result["slides_summary"] == deck["slides_summary"]
    assert result["deck_plan"]["slides"][-1]["bullets"] == ["在手机端复测"]
