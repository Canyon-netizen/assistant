"""OpenAI 官方认证与连接预设的 HTTP 契约。"""
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import openai_auth_api as api

BINARY = "/fixtures/codex"
ROOT = "/api/auth/openai"
EMAIL = "user@example.test"


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    api.register_openai_auth_routes(app)
    monkeypatch.setattr(api, "find_agent_binary", lambda provider: BINARY if provider == "codex_cli" else None)
    with TestClient(app) as instance:
        yield instance


def test_unavailable_when_codex_is_not_installed(client, monkeypatch):
    monkeypatch.setattr(api, "find_agent_binary", lambda _: None)
    status = client.get(f"{ROOT}/status").json()
    assert status == {
        "status": "unavailable", "installed": False, "signed_in": False,
        "email": "", "plan_type": "", "auth_type": "", "models": [], "message": "本机未安装 Codex CLI",
    }
    assert client.post(f"{ROOT}/login/start", json={"mode": "browser"}).json()["status"] == "unavailable"
    assert client.post(f"{ROOT}/logout").json() == status


def test_status_refresh_and_model_list(client, monkeypatch):
    account = {"type": "chatgpt", "email": EMAIL, "planType": "pro"}
    read = Mock(return_value={"account": account})
    models = Mock(return_value=["codex-model"])
    monkeypatch.setattr(api.codex, "read_openai_account", read)
    monkeypatch.setattr(api.codex, "list_openai_models", models)
    response = client.get(f"{ROOT}/status?refresh=1")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "status": "ok", "installed": True, "signed_in": True, "auth_type": "chatgpt",
        "email": EMAIL, "plan_type": "pro", "models": ["codex-model"], "message": "",
    }
    read.assert_called_once_with(BINARY, refresh=True)
    models.assert_called_once_with(BINARY)
    models.side_effect = TimeoutError("private")
    degraded = client.get(f"{ROOT}/status").json()
    assert degraded["signed_in"] and degraded["models"] == [] and "private" not in degraded["message"]
    read.assert_called_with(BINARY, refresh=False)
    read.return_value = {"account": None}
    assert client.get(f"{ROOT}/status").json()["signed_in"] is False


def test_status_rpc_failure_is_safe(client, monkeypatch):
    failure = Mock(side_effect=api.codex.CodexAppServerError(f"{EMAIL} PRIVATE_TOKEN"))
    monkeypatch.setattr(api.codex, "read_openai_account", failure)
    response = client.get(f"{ROOT}/status")
    assert response.json()["status"] == "error"
    assert response.json()["installed"] is True
    assert EMAIL not in response.text and "PRIVATE_TOKEN" not in response.text


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"}, {"X-Forwarded-For": "127.0.0.1"},
    {"Forwarded": "for=127.0.0.1"}, {"Host": "evil.example"},
])
def test_all_account_routes_reject_nonlocal_requests_before_backend(client, monkeypatch, headers):
    backend = Mock(side_effect=AssertionError("非同源请求不得调用 Codex"))
    monkeypatch.setattr(api, "find_agent_binary", backend)
    for method in ("read_openai_account", "list_openai_models", "start_openai_login", "poll_openai_login",
                   "cancel_openai_login", "logout_openai_account"):
        monkeypatch.setattr(api.codex, method, backend)
    for method, path, body in (("GET", "/status", None), ("POST", "/login/start", {}),
                               ("GET", "/login/poll/opaque-id", None),
                               ("POST", "/login/cancel", {"login_id": "opaque-id"}),
                               ("POST", "/logout", None)):
        response = client.request(method, f"{ROOT}{path}", json=body, headers=headers)
        assert response.status_code == 403 and response.headers["cache-control"] == "no-store"
    backend.assert_not_called()


@pytest.mark.parametrize("peer, url, expected", [
    ("testclient", "http://testserver", 200), ("127.0.0.1", "http://127.0.0.1:7860", 200),
    ("::1", "http://[::1]:7860", 200), ("192.0.2.1", "http://localhost:7860", 403),
])
def test_account_route_checks_peer_even_when_origin_matches(monkeypatch, peer, url, expected):
    app = FastAPI()
    api.register_openai_auth_routes(app)
    find = Mock(return_value=None)
    monkeypatch.setattr(api, "find_agent_binary", find)
    client = TestClient(app, base_url=url, client=(peer, 50000))
    response = client.get(f"{ROOT}/status", headers={"Origin": url, "Sec-Fetch-Site": "same-origin"})
    assert response.status_code == expected and response.headers["cache-control"] == "no-store"
    assert find.call_count == int(expected == 200)


@pytest.mark.parametrize("mode,open_browser", [("browser", False), ("browser", True), ("device_code", True)])
def test_login_start(client, monkeypatch, mode, open_browser):
    device = mode == "device_code"
    info = {
        "login_id": "opaque-id", "type": "chatgptDeviceCode" if device else "chatgpt",
        "auth_url": "" if device else "https://auth.openai.com/oauth/authorize",
        "verification_url": "https://chatgpt.com/codex/device" if device else "",
        "user_code": "CODE-1234" if device else "",
    }
    start = Mock(return_value=info)
    browser = Mock()
    monkeypatch.setattr(api.codex, "start_openai_login", start)
    monkeypatch.setattr(api.webbrowser, "open", browser)
    params = {"mode": mode}
    if open_browser:
        params["open_browser"] = True
    response = client.post(f"{ROOT}/login/start", json=params)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == {"status": "ok", **info}
    start.assert_called_once_with(BINARY, mode=mode)
    if open_browser:
        browser.assert_called_once_with(info["auth_url"] or info["verification_url"])
    else:
        browser.assert_not_called()


def test_login_poll_and_cancel(client, monkeypatch):
    pending = {"status": "pending", "error": "", "account": None}
    completed = dict(pending, status="completed", account={"type": "chatgpt", "planType": "plus"})
    poll = Mock(side_effect=[pending, completed, dict(pending, status="not_found")])
    cancel = Mock(return_value=dict(pending, status="cancelled"))
    monkeypatch.setattr(api.codex, "poll_openai_login", poll)
    monkeypatch.setattr(api.codex, "cancel_openai_login", cancel)
    for login_id, expected in (("id-1", pending), ("id-1", completed), ("missing", dict(pending, status="not_found"))):
        response = client.get(f"{ROOT}/login/poll/{login_id}")
        assert response.json() == expected and response.headers["cache-control"] == "no-store"
        poll.assert_called_with(login_id)
    assert client.post(f"{ROOT}/login/cancel", json={"login_id": "id-2"}).json()["status"] == "cancelled"
    cancel.assert_called_once_with("id-2")
    assert client.post(f"{ROOT}/login/cancel", json={"login_id": ""}).status_code == 422
    assert client.post(f"{ROOT}/login/start", json={"mode": "password"}).status_code == 422


def test_logout_returns_refreshed_status(client, monkeypatch):
    logout = Mock(return_value={"account": None})
    monkeypatch.setattr(api.codex, "logout_openai_account", logout)
    response = client.post(f"{ROOT}/logout")
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["status"] == "ok"
    assert response.json()["installed"] is True and response.json()["signed_in"] is False
    logout.assert_called_once_with(BINARY)
    logout.side_effect = TimeoutError("private")
    assert client.post(f"{ROOT}/logout").json()["status"] == "error"


def test_api_presets(client):
    response = client.get("/api/llm/presets")
    assert response.status_code == 200 and response.json()["status"] == "ok"
    presets = {item["id"]: item for item in response.json()["presets"]}
    assert set(presets) == {"openai_official", "deepseek", "minimax_api", "anthropic", "gemini_compat", "openrouter"}
    assert presets["anthropic"]["provider"] == "anthropic"
    assert all(item["provider"] == "openai" for key, item in presets.items() if key != "anthropic")
    assert all(item["model"] in item["models"] for item in presets.values())
    assert all(item["base_url"].startswith("https://") and item["auth_note"] and item["label"] for item in presets.values())
