"""首次配置的真实持久化、通道选择、失败回滚与同源模型列表；全部隔离数据。"""
import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.backend import config as cfg, onboarding, first_use
from app.backend.server import create_app
from core import file_io


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cfg, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(cfg, "config", cfg.AppConfig())
    monkeypatch.setattr(onboarding, "STATE_FILE", tmp_path / "onboarding.json")
    monkeypatch.setattr(onboarding, "DEFAULT_DB", tmp_path / "papers.db")
    return TestClient(create_app())


def payload(provider="openai", **changes):
    body = {"provider": provider, "llm_model": "test-model", "llm_base_url": "http://127.0.0.1:11111/v1"}
    if provider == "openai": body["llm_api_key"] = "test-secret-key"
    body.update(changes)
    return body


@pytest.mark.parametrize("outcome", ["completed", "skipped"])
def test_outcome_survives_new_app_and_empty_library(client, outcome):
    assert client.get("/onboarding/status").json()["setup"]["should_open"] is True
    assert client.post("/onboarding/complete", json={"outcome": outcome}).json()["setup_status"] == outcome
    reloaded = TestClient(create_app())
    setup = reloaded.get("/onboarding/status").json()["setup"]
    assert setup["status"] == outcome and setup["should_open"] is False
    assert cfg.config.llm.provider == "ollama"  # 跳过不改模型配置。
    assert not cfg.CONFIG_PATH.exists()


def test_completion_preserves_import_state_and_concurrent_fields(client):
    onboarding.set_state(step="indexing", import_folder="独立导入记录")
    client.post("/onboarding/complete", json={"outcome": "skipped"})
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: onboarding.set_state(**{f"field_{i}": i}), range(8)))
    state = onboarding.read_state()
    assert state["step"] == "indexing" and state["setup_status"] == "skipped"
    assert all(state[f"field_{i}"] == i for i in range(8))


def test_corrupt_state_is_unknown_and_never_overwritten(client):
    onboarding.STATE_FILE.write_text("{broken", encoding="utf-8")
    setup = client.get("/onboarding/status").json()["setup"]
    assert setup["status"] == "unavailable" and setup["should_open"] is False
    assert client.post("/onboarding/complete", json={"outcome": "skipped"}).status_code == 503
    assert onboarding.STATE_FILE.read_text() == "{broken"


def test_failed_state_replace_keeps_previous_file(client, monkeypatch):
    onboarding.set_state(step="import", indexed=4)
    original = onboarding.STATE_FILE.read_bytes()
    monkeypatch.setattr(file_io.os, "replace", lambda *args: (_ for _ in ()).throw(OSError("模拟磁盘写入失败")))
    assert client.post("/onboarding/complete", json={"outcome": "completed"}).status_code == 503
    assert onboarding.STATE_FILE.read_bytes() == original
    assert list(onboarding.STATE_FILE.parent.glob('.*.tmp')) == []


@pytest.mark.parametrize("legacy", ["papers", "manual", "broken_db"])
def test_old_installations_and_unreadable_library_are_not_treated_as_new(client, legacy):
    if legacy == "manual":
        cfg.config.llm.llm_model = "用户手动配置"
    elif legacy == "papers":
        with sqlite3.connect(onboarding.DEFAULT_DB) as conn:
            conn.execute("CREATE TABLE papers(id INTEGER)")
            conn.execute("INSERT INTO papers VALUES (1)")
    else:
        onboarding.DEFAULT_DB.write_text("损坏的库")
    setup = client.get("/onboarding/status").json()["setup"]
    assert setup["should_open"] is False
    assert setup["status"] == ("unavailable" if legacy == "broken_db" else "legacy")


def test_cloud_then_local_save_selects_actual_chat_and_workflow_clients(client, monkeypatch):
    from app.backend.chat import build_llm_client
    from app.backend.workflows_api import _llm
    requests = []
    def response(request, **kwargs):
        requests.append((request.full_url, json.loads(request.data)))
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": "来自配置的真实测试通道"}}]}).encode())
    monkeypatch.setattr('urllib.request.urlopen', response)
    saved = client.post("/onboarding/configure", json=payload()).json()
    assert saved["applied"] == 4 and saved["settings"]["provider"] == "openai"
    assert saved["settings"]["llm_api_key"] == "***" and "test-secret-key" not in json.dumps(saved)
    chat, reason = build_llm_client()
    assert not reason
    assert chat.chat("system", "question") == "来自配置的真实测试通道"
    assert _llm().chat("system", "question") == "来自配置的真实测试通道"
    assert all(url.endswith('/v1/chat/completions') and data["model"] == "test-model" for url, data in requests)
    body = payload("ollama", llm_model="qwen-test", llm_base_url="http://127.0.0.1:11112")
    assert client.post("/onboarding/configure", json=body).status_code == 200
    local = _llm()
    assert local.model == "qwen-test" and local.base_url == "http://127.0.0.1:11112/v1"
    reloaded = cfg.load_config()
    assert reloaded.llm.provider == "ollama" and reloaded.llm.ollama_model == "qwen-test"
    assert cfg.CONFIG_PATH.stat().st_mode & 0o777 == 0o600


def test_write_failure_does_not_change_memory_file_or_claim_applied(client, monkeypatch):
    client.post("/onboarding/configure", json=payload())
    old_file = cfg.CONFIG_PATH.read_bytes()
    old_model = cfg.config.llm.llm_model
    old_reference = cfg.config.llm
    monkeypatch.setattr(file_io.os, "replace", lambda *args: (_ for _ in ()).throw(OSError("模拟写入失败")))
    for url, body in (("/settings", {"llm_model": "不应生效"}), ("/onboarding/configure", payload(llm_model="不应生效"))):
        response = client.post(url, json=body)
        assert response.status_code == 503 and "applied" not in response.json()
        assert cfg.config.llm.llm_model == old_model and cfg.config.llm is old_reference
        assert cfg.CONFIG_PATH.read_bytes() == old_file


def test_unknown_and_masked_only_updates_do_not_write_file(client, monkeypatch):
    monkeypatch.setattr(cfg, "save_config", lambda *args: pytest.fail("没有实际更新时不能落盘"))
    assert client.post("/settings", json={"bogus": 1, "llm_api_key": "***"}).json()["applied"] == 0


def test_saved_key_only_reused_for_same_provider_and_endpoint(client):
    client.post("/onboarding/configure", json=payload())
    same = payload(llm_model="other-model")
    del same["llm_api_key"]
    assert client.post("/onboarding/configure", json=same).status_code == 200
    changed = {**same, "llm_base_url": "http://127.0.0.1:11113/v1"}
    assert client.post("/onboarding/configure", json=changed).status_code == 422
    assert cfg.config.llm.llm_base_url == same["llm_base_url"]


def test_connection_test_saved_key_guard_is_enforced_on_server(client, monkeypatch):
    from app.backend.llm import LLMStatus
    calls = []
    async def probe(**kwargs):
        calls.append(kwargs)
        return {"status": "error", "message": "隔离测试探测"}
    monkeypatch.setattr(LLMStatus, "test_connection", probe)
    client.post("/onboarding/configure", json=payload())
    body = {"provider": "openai", "base_url": payload()["llm_base_url"], "model": "test-model", "api_key": "__SAVED__"}
    assert client.post("/api/llm/test", json=body).json()["message"] == "隔离测试探测"
    assert calls[0]["api_key"] == "test-secret-key"
    for changes in ({"base_url": "http://other.test/v1"}, {"provider": "anthropic"}):
        result = client.post("/api/llm/test", json={**body, **changes}).json()
        assert result["status"] == "error" and "来源已改变" in result["message"]
    assert len(calls) == 1  # 不把旧密钥发送到其他服务。


def test_compatible_protocol_on_loopback_is_not_a_configuration_error(client):
    client.post("/onboarding/configure", json=payload())
    issues = client.get("/onboarding/validate-config").json()["issues"]
    assert not issues  # llama.cpp / vLLM 等可在本机提供 OpenAI 兼容协议；地址不是失败证据。


@pytest.mark.parametrize("changes", [{"provider": "made-up"}, {"llm_model": ""}, {"llm_base_url": "file:///etc/passwd"}, {"llm_base_url": "http://user:secret@localhost"}])
def test_invalid_draft_is_not_saved(client, changes):
    assert client.post("/onboarding/configure", json=payload(**changes)).status_code == 422
    assert not cfg.CONFIG_PATH.exists()


@pytest.mark.parametrize("value,expected", [({"models": []},200), ({"models": [{"name": "qwen", "size": 1000}]},200), ({},503), ({"models": ["bad"]},503)])
def test_model_list_distinguishes_empty_and_unreadable_and_uses_expected_url(client, monkeypatch, value, expected):
    requests = []
    def response(request, **kwargs):
        requests.append(request.full_url)
        return io.BytesIO(json.dumps(value).encode())
    monkeypatch.setattr(first_use.urllib.request, "urlopen", response)
    response = client.get("/onboarding/models", params={"url": "http://127.0.0.1:11111/v1"})
    assert response.status_code == expected
    assert requests == ["http://127.0.0.1:11111/api/tags"]
    if expected == 200: assert response.json()["models"] == value["models"]


def test_model_list_has_size_and_wall_time_limits(client, monkeypatch):
    monkeypatch.setattr(first_use.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b"x" * (1024 * 1024 + 1)))
    assert client.get("/onboarding/models").status_code == 503
    ticks = iter([0, 4])
    monkeypatch.setattr(first_use, "time", SimpleNamespace(monotonic=lambda: next(ticks, 4)))
    assert client.get("/onboarding/models").status_code == 503


def test_relative_model_url_is_rejected_before_network(client, monkeypatch):
    monkeypatch.setattr(first_use.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("非法地址不应请求网络"))
    assert client.get("/onboarding/models?url=localhost:11434").status_code == 422
