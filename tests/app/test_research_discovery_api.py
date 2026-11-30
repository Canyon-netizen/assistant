"""同源接口使用真实快照和项目库，外部检索固定走离线替身。"""
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import research_discovery_api as api
from app.backend.project_papers import PaperShelfStore
from app.backend.research_projects import ProjectStore
from db import connect
from reading import literature_expand
from tests.reading.fakes import insert_discovery_paper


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


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/seed-expansions", None),
    ("GET", "/idea-validations/" + "1" * 32, None),
    ("POST", "/seed-expand", {"paper_id": "2501.00001", "use_llm": False}),
    ("POST", "/idea-validate", {"idea": "Adaptive graph retrieval"}),
    ("POST", "/seed-expansions/" + "1" * 32 + "/build-project", {}),
    ("POST", "/idea-validations/" + "1" * 32 + "/build-project", {}),
])
def test_cross_origin_is_rejected(client, method, path, body):
    response = client.request(method, "/api/discovery" + path, json=body,
                              headers={"Origin": "https://untrusted.example", "Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403


def test_validation_and_server_registration(client):
    assert client.post("/api/discovery/seed-expand", json={
        "arxiv_id": "bad", "use_llm": False,
    }).status_code == 422
    assert client.post("/api/discovery/idea-validate", json={"idea": "test", "max_prior_art": "12"}).status_code == 422
    from app.backend.server import create_app

    routes = create_app().openapi()["paths"]
    assert "/api/discovery/seed-expand" in routes
    assert "/api/discovery/idea-validations/{validation_id}/build-project" in routes
