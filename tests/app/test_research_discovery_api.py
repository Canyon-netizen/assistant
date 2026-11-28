"""同源接口使用真实快照和项目库，外部检索固定走离线替身。"""
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import research_discovery_api as api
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
