import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize(("path", "collection"), [
    ("/api/gpu-cluster/nodes", "nodes"),
    ("/api/paper-studio/manuscripts", "manuscripts"),
])
def test_production_app_serves_m14_routes(tmp_path, monkeypatch, path, collection):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))

    from app.backend.server import create_app

    client = TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
    )
    response = client.get(path)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json()[collection] == []


def test_production_app_serves_paper_figure_advice(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))

    from app.backend.server import create_app

    client = TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
    )
    response = client.post("/api/paper-studio/figures/advise", json={
        "goal": "compare_groups",
        "raw_text": "group,score\nA,0.8\nA,0.9\nB,0.7\nB,0.85",
    })

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["recommended_chart"] == "strip_dot"
