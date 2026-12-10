"""The startup response directs API callers to the Nexus workbench."""

import pytest
from fastapi.testclient import TestClient

from app.backend import health
from app.backend.server import create_app


def test_api_root_advertises_workbench_and_health(monkeypatch):
    checker = health.get_health_checker()
    monkeypatch.setattr(checker, "run_all_sync", lambda: [])
    with TestClient(create_app(), base_url="http://127.0.0.1:7861") as client:
        response = client.get("/")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/json")
        startup = response.json()
        assert startup["service"] == "Nexus Research API"
        assert startup["mode"] == "api-only"
        assert "Nexus desktop app" in startup["workbench"]
        assert startup["health"] == "/api/health"

        health_response = client.get(startup["health"])
        assert health_response.status_code == 200, health_response.text
        report = health_response.json()
        assert isinstance(report["checks"], list)
        assert isinstance(report["summary"], dict)


@pytest.mark.parametrize("path", ["/welcome", "/js/papers.js"])
def test_retired_web_routes_return_not_found(path):
    with TestClient(create_app()) as client:
        response = client.get(path)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
