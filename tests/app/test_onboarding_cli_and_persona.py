"""验证首启 CLI 配置、连接测试与欢迎页身份的持久化。"""
import json
import stat
from collections import OrderedDict
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.backend import config as cfg, llm, llm_runtime, onboarding
from app.backend.server import create_app
from core import cli_agents, file_io
from core.academic_prompts import ACADEMIC_TASK_PROFILES


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(cfg, "config", cfg.AppConfig())
    monkeypatch.setattr(cfg, "_loaded_llm_keys", frozenset())
    monkeypatch.setattr(onboarding, "STATE_FILE", tmp_path / "onboarding.json")
    monkeypatch.setattr(onboarding, "DEFAULT_DB", tmp_path / "papers.db")
    monkeypatch.setattr(llm, "_status_cache", None)
    monkeypatch.setattr(llm_runtime, "_observations", OrderedDict())
    return TestClient(create_app())


@pytest.mark.parametrize("provider,fields,model", [
    ("minimax_code", {}, ""),
    ("minimax_code", {"llm_model": ""}, ""),
    ("minimax_code", {"llm_model": "  MiniMax-M3.1  "}, "MiniMax-M3.1"),
    ("claude_code", {"llm_model": None}, ""),
    ("codex_cli", {"llm_model": "custom-model"}, "custom-model"),
])
def test_cli_config_is_atomic_and_recognized_on_reopen(client, monkeypatch, provider, fields, model):
    assert client.get("/onboarding/status").json()["setup"]["status"] == "new"
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/opt/bin/fake-cli")
    llm._status_cache = object()
    old_target = llm_runtime.LLMTarget("openai", "previous", "https://example.test/v1", "key")
    llm_runtime.record_client_result(SimpleNamespace(_runtime_status_key=old_target.identity), True)
    assert llm_runtime.runtime_status(old_target)["status"] == "ok"

    response = client.post("/onboarding/configure", json={
        "provider": provider, "llm_base_url": "unused", "llm_api_key": None, **fields,
    })
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "ok" and result["applied"] == 2
    assert result["settings"]["provider"] == provider and result["settings"]["llm_model"] == model
    assert stat.S_IMODE(cfg.CONFIG_PATH.stat().st_mode) == 0o600
    assert llm._status_cache is None
    assert llm_runtime.runtime_status(old_target)["status"] == "unknown"

    disk = json.loads(cfg.CONFIG_PATH.read_text(encoding="utf-8"))["llm"]
    assert (disk["provider"], disk["llm_model"], disk["llm_base_url"], disk["llm_api_key"]) == (provider, model, "", "")
    assert cfg.config.llm.provider == provider and cfg.config.llm.llm_model == model
    reloaded = cfg.load_config()
    target = llm_runtime.LLMTarget.from_settings(reloaded.llm)
    assert target.provider == provider and target.base_url == f"cli://{provider}" and not target.reason
    assert target.model == (model or cli_agents.CLI_AGENT_SPECS[provider]["default_model"])
    monkeypatch.setattr(cfg, "config", reloaded)
    setup = TestClient(create_app()).get("/onboarding/status").json()["setup"]
    assert setup["status"] == "legacy" and setup["should_open"] is False


@pytest.mark.parametrize("model", ["m" * 501, "\nMiniMax-M3.1", "MiniMax\x00M3.1", 123])
def test_cli_model_validation(client, model):
    response = client.post("/onboarding/configure", json={"provider": "minimax_code", "llm_model": model})
    assert response.status_code == 422
    assert not cfg.CONFIG_PATH.exists()
    assert cfg.config.llm.provider == "ollama"


def test_cli_config_write_failure_keeps_config_and_cache(client, monkeypatch):
    old_cache = llm._status_cache = object()
    monkeypatch.setattr(cfg, "save_config", lambda candidate: False)
    response = client.post("/onboarding/configure", json={"provider": "minimax_code"})
    assert response.status_code == 503
    assert not cfg.CONFIG_PATH.exists()
    assert cfg.config.llm.provider == "ollama"
    assert llm._status_cache is old_cache


def test_cli_config_ignores_leftover_ollama_address(client):
    saved = client.post("/onboarding/configure", json={
        "provider": "ollama", "llm_base_url": "http://localhost:11434", "llm_model": "qwen",
    })
    assert saved.status_code == 200
    saved = client.post("/onboarding/configure", json={"provider": "minimax_code", "llm_model": "MiniMax-M3.1"})
    assert saved.status_code == 200
    assert saved.json()["settings"]["llm_base_url"] == "http://localhost:11434"
    assert client.get("/onboarding/validate-config").json() == {"ok": True, "issues": []}


def test_existing_connection_route_tests_cli_default_model(client, monkeypatch):
    binary = "/opt/bin/fake-mcode"
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: binary)
    monkeypatch.setattr(cli_agents, "probe_agent", lambda provider: {"status": "ok", "binary": binary})
    tested = []

    def chat(cli, *_args, **_kwargs):
        tested.append((cli.provider, cli.custom_model))
        return {"text": "OK"}

    monkeypatch.setattr(cli_agents.CLIAgentClient, "chat_full", chat)
    result = client.post("/api/llm/test", json={"provider": "minimax_code", "base_url": "", "model": "", "api_key": ""})
    assert result.status_code == 200
    assert result.json()["chat_path"]["status"] == "ok"
    assert tested == [("minimax_code", "")]
    assert not cfg.CONFIG_PATH.exists()


PERSONAS = {
    "casual": ("普通用户", "general_academic", "arxiv"),
    "ml_phd": ("ML 研究员", "deep_paper_read", "academic_fusion"),
    "industry_ml": ("工业界 ML 工程师", "hypothesis_ideation", "academic_fusion"),
    "student": ("学生", "literature_survey", "arxiv"),
}


@pytest.mark.parametrize("profile", PERSONAS)
def test_welcome_persona_persists_without_completing_setup(client, profile):
    label, prompt, search = PERSONAS[profile]
    default = client.get("/setup/profile").json()
    assert default["profile"] == "casual" and default["configured"] is False
    assert not onboarding.STATE_FILE.exists()
    onboarding.set_state(pdf_count=3)

    saved = client.post("/setup/profile", json={"profile": f" {profile} "})
    assert saved.status_code == 200
    persona = {"id": profile, "label": label, "academic_prompt_profile": prompt, "web_search_provider": search}
    assert saved.json() == {"status": "ok", "profile": profile, "persona": persona}
    assert prompt in ACADEMIC_TASK_PROFILES
    state = json.loads(onboarding.STATE_FILE.read_text(encoding="utf-8"))
    assert (state["user_persona"], state["persona_label"], state["recommended_prompt_profile"]) == (profile, label, prompt)
    assert state["pdf_count"] == 3 and "setup_status" not in state

    reopened = TestClient(create_app())
    current = reopened.get("/setup/profile").json()
    assert current == {**saved.json(), "configured": True, "available": default["available"]}
    assert [meta["id"] for meta in current["available"]] == list(PERSONAS)
    assert default["persona"] == default["available"][0]
    assert not cfg.CONFIG_PATH.exists()
    assert reopened.get("/onboarding/status").json()["setup"]["should_open"] is True


@pytest.mark.parametrize("body", [{}, {"profile": "unknown"}, {"profile": " "}, {"profile": ["student"]}])
def test_invalid_persona_is_rejected(client, body):
    assert client.post("/setup/profile", json=body).status_code == 422
    assert not onboarding.STATE_FILE.exists()


def test_corrupt_persona_state_is_unavailable(client):
    onboarding.STATE_FILE.write_text("{broken", encoding="utf-8")
    assert client.get("/setup/profile").status_code == 503
    assert client.post("/setup/profile", json={"profile": "student"}).status_code == 503
    assert onboarding.STATE_FILE.read_text(encoding="utf-8") == "{broken"


def test_persona_write_failure_preserves_existing_state(client, monkeypatch):
    assert client.post("/setup/profile", json={"profile": "student"}).status_code == 200

    def fail_replace(*_args):
        raise PermissionError("模拟磁盘不可写")

    monkeypatch.setattr(file_io.os, "replace", fail_replace)
    assert client.post("/setup/profile", json={"profile": "ml_phd"}).status_code == 503
    assert client.get("/setup/profile").json()["profile"] == "student"
    assert not cfg.CONFIG_PATH.exists()
