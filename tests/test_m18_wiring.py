import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def production_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    from app.backend.server import create_app

    return TestClient(
        create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
    )


def test_production_app_serves_m18_routes(production_client):
    results = {}
    for path in ("/presets", "/active", "/versions"):
        response = production_client.get("/api/harness" + path)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        results[path] = response.json()
    assert len(results["/presets"]["presets"]) == 5
    assert results["/active"]["is_factory"] is True
    assert results["/versions"]["versions"] == []


def test_preset_activation_toggle_and_reset_update_chat_context(production_client):
    from app.backend.chat import DEFAULT_SYSTEM_PROMPT, _append_domain_evolution_context
    from core.domain_evolution import active_domain_context

    prompt = DEFAULT_SYSTEM_PROMPT
    assert active_domain_context()[0] == ""
    assert _append_domain_evolution_context(prompt).encode() == prompt.encode()

    response = production_client.post("/api/harness/presets/biomed_wetlab/apply", json={"project_id": "project-1"})
    assert response.status_code == 200, response.text
    version = response.json()["version"]
    active = production_client.get("/api/harness/active").json()
    assert active["is_factory"] is False
    assert active["active"]["version_id"] == version["version_id"]
    assert active["active"]["discipline"] == "biomed_wetlab"
    domain_text, status = active_domain_context()
    assert 0 < len(domain_text) <= 2000
    assert status["redlines_used"] > 0
    assert "预先确定主要终点" in domain_text
    assert _append_domain_evolution_context(prompt) == prompt + domain_text
    assert _append_domain_evolution_context(prompt, "project-1") == prompt + domain_text
    assert _append_domain_evolution_context(prompt, "other-project") == prompt

    for enabled, expected in [(False, prompt), (True, prompt + domain_text)]:
        response = production_client.post("/api/harness/feedback", json={
            "version_id": version["version_id"], "inject_redlines_into_chat": enabled,
        })
        assert response.status_code == 200, response.text
        assert _append_domain_evolution_context(prompt).encode() == expected.encode()

    response = production_client.post("/api/harness/reset")
    assert response.status_code == 200, response.text
    assert response.json()["is_factory"] is True
    assert active_domain_context()[0] == ""
    assert _append_domain_evolution_context(prompt).encode() == prompt.encode()


def test_chat_context_preserves_prompt_if_domain_reader_fails(monkeypatch):
    from app.backend.chat import _append_domain_evolution_context
    from core import domain_evolution

    def unavailable(**kwargs):
        raise RuntimeError("领域知识读取失败")

    monkeypatch.setattr(domain_evolution, "active_domain_context", unavailable)
    assert _append_domain_evolution_context("已有提示\n", "project-1") == "已有提示\n"


def test_production_chat_paths_deliver_domain_context_after_personal_memory(
    production_client, tmp_path, monkeypatch,
):
    from app.backend import chat, personal_memory
    from app.backend.session import SessionStore
    from core.domain_evolution import active_domain_context

    seen = []

    class RecordingModel:
        def chat_full(self, system_prompt, user_text, **kwargs):
            seen.append(user_text)
            return {"text": "已收到。"}

        def iter_chat_full(self, system_prompt, user_text, **kwargs):
            yield {**self.chat_full(system_prompt, user_text, **kwargs), "done": True}

    store = SessionStore(tmp_path / "sessions")
    memory = "个人背景\n"
    evidence = "检索资料\n"
    monkeypatch.setattr(chat, "get_store", lambda: store)
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **kwargs: (RecordingModel(), ""))
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *a, **kw: ([], {"state": chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat, "build_context_text", lambda *a, **kw: evidence)
    monkeypatch.setattr(personal_memory, "personal_context", lambda: (memory, {"state": "used"}))

    response = production_client.post("/api/harness/presets/biomed_wetlab/apply")
    assert response.status_code == 200, response.text
    domain_text, _ = active_domain_context()
    assert domain_text

    message = "怎样评估研究设计中的偏倚？"
    response = production_client.post("/chat", json={"message": message})
    assert response.json()["reply"] == "已收到。"
    session_id = response.json()["session_id"]
    response = production_client.post("/api/chat/regenerate", json={
        "session_id": session_id, "index": 0, "content": message,
    })
    assert response.json()["reply"] == "已收到。"
    response = production_client.post("/api/chat/stream", json={"message": message})
    assert response.status_code == 200, response.text
    assert seen == [memory + domain_text + evidence + "用户：" + message] * 3
