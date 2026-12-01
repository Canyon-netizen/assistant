import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def production_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))

    def create():
        from app.backend.server import create_app

        return TestClient(
            create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
        )

    return create


@pytest.mark.parametrize("path", [
    "/api/efficiency/summary",
    "/api/efficiency/recommendations",
    "/api/proposals/presets",
    "/api/proposals/history",
])
def test_production_app_serves_m16_routes(production_client, path):
    response = production_client().get(path)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"


def test_proposal_selection_updates_project_efficiency_summary(production_client, monkeypatch):
    from core import multi_option

    class ProposalModel:
        provider = "ollama"
        model = "m16-test-model"

        def chat_full(self, system, user):
            options = [
                {"title": angle, "draft_content": f"验证步骤：{angle}"}
                for angle in json.loads(user)["angles"]
            ]
            return {
                "text": json.dumps({"options": options}, ensure_ascii=False),
                "usage": {
                    "prompt_tokens": 60,
                    "completion_tokens": 90,
                    "completion_tokens_details": {"reasoning_tokens": 10},
                },
            }

    monkeypatch.setattr(multi_option, "_build_client", ProposalModel)
    client = production_client()
    project = {"project_id": "proj-m16"}
    summary_path = "/api/efficiency/summary"

    generated = client.post("/api/proposals/generate", json={
        **project, "session_id": "chat-m16", "preset": "experiment",
        "prompt": "怎样验证新模块的性能收益？", "num_options": 3,
    })
    assert generated.status_code == 200, generated.text
    proposal = generated.json()
    assert len(proposal["options"]) == 3
    assert proposal["total_tokens"] == 150
    assert all(option["usage_source"] == "exact_api" for option in proposal["options"])

    before_selection = client.get(summary_path, params=project)
    assert before_selection.status_code == 200, before_selection.text
    assert before_selection.json()["adoption"]["proposal_selections"] == 0

    second_option = proposal["options"][1]
    selected = client.post(f"/api/proposals/{proposal['proposal_id']}/select", json={
        "option_id": second_option["option_id"],
    })
    assert selected.status_code == 200, selected.text
    assert selected.json()["selected_option"] == second_option

    summary = client.get(summary_path, params=project)
    assert summary.status_code == 200, summary.text
    result = summary.json()
    assert result["overview"]["calls_total"] == 1
    assert result["overview"]["effective_tokens"] == 150
    assert result["adoption"]["proposal_selections"] == 1
    assert result["adoption"]["adoption_rate_pct"] == 100.0
    score = result["efficiency_score"]["score"]
    assert type(score) is int and 0 <= score <= 100
