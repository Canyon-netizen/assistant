"""覆盖本机 HTTP 边界、密钥脱敏和 CLI 权限隔离。"""

import asyncio
from collections import OrderedDict
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.backend import cli_agents_api, server
from app.backend import config as cfg
from app.backend.security import require_local_origin
from core import cli_agents, minimax_acp
from skills import router_registry

SECRETS = {
    key: f"test-plaintext-{key}"
    for key in (
        "llm_api_key", "web_search_bocha_key", "web_search_bing_key", "web_search_cse_key",
    )
}
FOREIGN_ORIGIN = {"Origin": "https://evil.example"}
FORWARDED = {"Forwarded": "for=127.0.0.1"}
FORWARDED_FOR = {"X-Forwarded-For": "127.0.0.1"}
FETCH_CROSS_SITE = {"Sec-Fetch-Site": "cross-site"}
ROUTE_BLOCKS = [FOREIGN_ORIGIN, FORWARDED, FORWARDED_FOR]
TASK = {"agent": "codex_cli", "task": "review a fixture"}
DANGEROUS = (
    "diff_apply", "test_runner", "lint_runner", "latex_compile", "python_sandbox",
    "code_reproduce", "benchmark_runner",
)


@pytest.fixture
def api():
    # 此处仅发 ASGI 请求，lifespan 另有独立测试。
    return TestClient(server.app)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    config = cfg.default_config()
    for key, value in SECRETS.items():
        setattr(config.llm, key, value)
    monkeypatch.setattr(cfg, "config", config)
    monkeypatch.setattr(cfg, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(cfg, "notify_change", Mock())
    return config


def assert_denied(response):
    assert response.status_code == 403, response.text
    assert response.headers["Cache-Control"] == "no-store"


def assert_masked(data, response_text):
    for key, secret in SECRETS.items():
        assert data[key] == "***"
        assert secret not in response_text


@pytest.mark.parametrize(("origin", "allowed"), [
    ("http://127.0.0.1:7860", True),
    ("http://localhost:3000", True),
    ("http://[::1]:7860", True),
    ("https://evil.example", False),
    ("http://127.0.0.1.evil.com", False),
    ("null", False),
])
def test_cors_preflight(api, origin, allowed):
    response = api.options("/api/skills/run/arxiv_search", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
    })
    if allowed:
        assert response.status_code == 200
        assert response.headers["Access-Control-Allow-Origin"] == origin
        assert response.headers["Access-Control-Allow-Credentials"] == "true"
    else:
        assert response.status_code == 400
        assert "Access-Control-Allow-Origin" not in response.headers


@pytest.fixture
def origin_app():
    app = FastAPI()

    @app.get("/", dependencies=[Depends(require_local_origin)])
    async def guarded():
        return {"ok": True}

    return app


@pytest.mark.parametrize(("peer", "host"), [
    ("testclient", "testserver"),
    ("127.0.0.1", "127.0.0.1:7860"),
    ("::1", "[::1]:7860"),
    ("127.0.0.1", "localhost:7860"),
])
@pytest.mark.parametrize("fetch_site", [None, "same-origin", "none"])
@pytest.mark.parametrize("explicit_origin", [False, True])
def test_local_origin_allows_loopback(origin_app, peer, host, fetch_site, explicit_origin):
    headers = {"Sec-Fetch-Site": fetch_site} if fetch_site else {}
    if explicit_origin:
        headers["Origin"] = f"http://{host}"
    client = TestClient(origin_app, base_url=f"http://{host}", client=(peer, 12345))
    assert client.get("/", headers=headers).json() == {"ok": True}


@pytest.mark.parametrize(("peer", "headers"), [
    ("192.0.2.9", {}),
    ("127.0.0.1", {"Host": "evil.example"}),
    ("127.0.0.1", FOREIGN_ORIGIN),
    ("127.0.0.1", {"Origin": "http://127.0.0.1:9999"}),
    ("127.0.0.1", {"Origin": "null"}),
    ("127.0.0.1", FETCH_CROSS_SITE),
    ("127.0.0.1", {"Sec-Fetch-Site": "same-site"}),
    ("127.0.0.1", FORWARDED),
    ("127.0.0.1", FORWARDED_FOR),
    ("127.0.0.1", {"X-Forwarded-Host": "localhost"}),
    ("127.0.0.1", {"X-Forwarded-Proto": "http"}),
])
def test_local_origin_denies_foreign_requests(origin_app, peer, headers):
    client = TestClient(origin_app, base_url="http://127.0.0.1:7860", client=(peer, 12345))
    assert_denied(client.get("/", headers=headers))


def test_secret_helpers_mask_copies(settings):
    assert cfg._SECRET_FIELDS == set(SECRETS)
    source = {**SECRETS, "provider": "openai"}
    masked = cfg.mask_secrets(source)
    assert masked == {**dict.fromkeys(SECRETS, "***"), "provider": "openai"}
    assert source == {**SECRETS, "provider": "openai"}
    snapshot = cfg._config_snapshot()
    assert_masked(snapshot["llm"], str(snapshot))
    assert cfg.is_masked("***")
    assert not cfg.is_masked(SECRETS["llm_api_key"])


@pytest.mark.parametrize(("path", "wrapper"), [("/api/settings/llm", None), ("/settings", "settings")])
def test_settings_reads_mask_all_secrets(api, settings, path, wrapper):
    response = api.get(path)
    assert response.status_code == 200
    body = response.json()
    assert_masked(body[wrapper] if wrapper else body, response.text)


def test_import_masks_all_saved_secrets(api, settings):
    incoming = {key: f"{value}-imported" for key, value in SECRETS.items()}
    response = api.post("/api/settings/import", json={"llm": incoming})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["applied"] == len(SECRETS)
    assert_masked(body["config"]["llm"], response.text)
    for key, value in incoming.items():
        assert getattr(settings.llm, key) == value
        assert value not in response.text


@pytest.mark.parametrize("headers", ROUTE_BLOCKS)
def test_export_rejects_foreign_requests(api, settings, headers):
    assert_denied(api.get("/api/settings/export?include_secrets=1", headers=headers))


@pytest.mark.parametrize("query", ["", "?include_secrets=0", "?include_secrets=1"])
def test_export_requires_local_opt_in_for_plaintext(api, settings, query):
    response = api.get(f"/api/settings/export{query}")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    fields = response.json()["llm"]
    if query == "?include_secrets=1":
        assert {key: fields[key] for key in SECRETS} == SECRETS
    else:
        assert_masked(fields, response.text)


@pytest.mark.parametrize("key", SECRETS)
def test_single_setting_preserves_placeholders_and_masks_both_echoes(api, settings, key):
    path = f"/api/settings/llm/{key}"
    response = api.put(path, json={"value": "***"})
    assert response.status_code == 200, response.text
    assert response.json()["changed"] is False
    assert response.json()["value"] == "***"
    assert getattr(settings.llm, key) == SECRETS[key]
    assert not cfg.CONFIG_PATH.exists()

    replacement = f"new-{SECRETS[key]}"
    response = api.put(path, json={"value": replacement})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["changed"] is True
    assert body["value"] == body["previous"] == "***"
    assert SECRETS[key] not in response.text
    assert replacement not in response.text
    assert getattr(settings.llm, key) == replacement


@pytest.fixture
def agent_calls(monkeypatch):
    run = Mock(return_value={"ok": True})
    probe = Mock(return_value={"installed": True})
    monkeypatch.setattr(cli_agents_api, "run_agent_task", run)
    monkeypatch.setattr(cli_agents_api, "probe_agent", probe)
    return run, probe


@pytest.mark.parametrize("headers", ROUTE_BLOCKS)
@pytest.mark.parametrize(("action", "body"), [("run", TASK), ("activate", {"provider": "codex_cli"})])
def test_cli_routes_reject_foreign_requests(api, agent_calls, settings, action, body, headers):
    assert_denied(api.post(f"/api/cli-agents/{action}", json=body, headers=headers))
    for call in agent_calls:
        call.assert_not_called()


@pytest.mark.parametrize("kind", ["root", "home", "traversal", "relative", "system", "missing", "dir", "none"])
def test_cli_run_validates_workdir(api, agent_calls, tmp_path, kind):
    workdir = {
        "root": "/", "home": str(Path.home()), "traversal": f"{tmp_path}/../..",
        "relative": "../etc", "system": "/etc", "missing": str(tmp_path / "missing"),
        "dir": str(tmp_path), "none": None,
    }[kind]
    response = api.post("/api/cli-agents/run", json={**TASK, "workdir": workdir})
    run, _ = agent_calls
    if kind in {"dir", "none"}:
        assert response.status_code == 200, response.text
        run.assert_called_once()
        assert run.call_args.kwargs["workdir"] == (str(tmp_path.resolve()) if workdir else None)
    else:
        assert response.status_code == 422, response.text
        run.assert_not_called()


@pytest.mark.parametrize("headers", [*ROUTE_BLOCKS, FETCH_CROSS_SITE])
@pytest.mark.parametrize(("path", "body"), [
    ("/api/cli-agents/jobs", TASK),
    ("/api/cli-agents/jobs/sample/revert", {"paths": ["fixture.txt"]}),
    ("/api/cli-agents/jobs/sample/handoff", {"target_agent": "codex_cli"}),
    ("/api/cli-agents/jobs/sample/cancel", None),
    ("/api/analytics/usage/clear", None),
])
def test_agent_hub_mutations_reject_foreign_requests(api, monkeypatch, path, body, headers):
    from app.backend import agent_hub

    def unexpected(*args, **kwargs):
        pytest.fail("请求越过同源守卫")

    for method in ("start", "revert", "handoff", "cancel"):
        monkeypatch.setattr(agent_hub._AgentJobManager, method, unexpected)
    monkeypatch.setattr(agent_hub.usage_analytics, "clear_usage", unexpected)
    assert_denied(api.post(path, json=body, headers=headers))


@pytest.fixture
def skill_api(monkeypatch):
    from app.backend import logging as backend_logging
    from core import lifecycle

    calls = []
    loop_threads = []
    offloaded = []
    to_thread = asyncio.to_thread

    async def record_offload(func, *args, **kwargs):
        offloaded.append(func)
        return await to_thread(func, *args, **kwargs)

    def dispatch(name, args):
        calls.append((name, args, get_ident()))
        return {"ok": True}

    monkeypatch.setattr(router_registry, "init_router_registry", lambda: SimpleNamespace(dispatch=dispatch))
    monkeypatch.setattr(server, "asyncio", SimpleNamespace(to_thread=record_offload))
    monkeypatch.setattr(backend_logging, "startup_logger", Mock())
    monkeypatch.setattr(lifecycle, "record_startup", Mock())
    app = server.create_app()

    async def record_loop(request, call_next):
        loop_threads.append(get_ident())
        return await call_next(request)

    app.middleware("http")(record_loop)
    return TestClient(app), calls, loop_threads, offloaded


@pytest.mark.parametrize("headers", ROUTE_BLOCKS)
def test_skill_dispatch_rejects_foreign_opt_in(skill_api, headers):
    api, calls, _, offloaded = skill_api
    response = api.post("/api/skills/run/python_sandbox", json={"allow_dangerous": True}, headers=headers)
    assert_denied(response)
    assert calls == offloaded == []


@pytest.mark.parametrize("name", DANGEROUS)
@pytest.mark.parametrize("payload", [{}, {"allow_dangerous": "true"}, {"allow_dangerous": 1}])
def test_dangerous_skills_require_boolean_opt_in(skill_api, name, payload):
    api, calls, _, offloaded = skill_api
    assert api.post(f"/api/skills/run/{name}", json=payload).status_code == 403
    assert calls == offloaded == []


@pytest.mark.parametrize("name", [*DANGEROUS, "arxiv_search"])
def test_local_skills_dispatch_outside_the_event_loop(skill_api, name):
    api, calls, loop_threads, offloaded = skill_api
    args = {"query": "fixture"}
    body = {**args, "allow_dangerous": True} if name in DANGEROUS else args
    assert api.post(f"/api/skills/run/{name}", json=body).json() == {"ok": True}
    [(dispatched_name, dispatched_args, worker)] = calls
    assert (dispatched_name, dispatched_args) == (name, args)
    assert len(loop_threads) == 1
    assert worker != loop_threads[0]
    assert [func.__name__ for func in offloaded] == ["_registry_for_skill", "dispatch"]


@pytest.mark.parametrize("enabled", [False, True])
def test_minimax_search_degrades_without_subprocess(monkeypatch, enabled):
    pool = Mock()
    pool.iter_prompt.side_effect = RuntimeError("fixture ACP failure")
    subprocess = Mock(side_effect=AssertionError("unexpected subprocess fallback"))
    monkeypatch.setattr(minimax_acp, "_POOL", pool)
    monkeypatch.setattr(minimax_acp, "_SEARCH_CACHE", OrderedDict())
    monkeypatch.setattr(cli_agents, "_minimax_acp_enabled", lambda: enabled)
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/fixture/minimax")
    monkeypatch.setattr(cli_agents, "_run_subprocess", subprocess)
    assert minimax_acp.minimax_acp_web_search("fixture search") == []
    subprocess.assert_not_called()
    if enabled:
        pool.iter_prompt.assert_called_once()
        assert "--permission" not in str(pool.iter_prompt.call_args)
        assert pool.iter_prompt.call_args.kwargs["allow_web_search"] is True
    else:
        pool.iter_prompt.assert_not_called()


PROVIDER_KEYS = {
    "claude_code": {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"},
    "minimax_code": {"MINIMAX_API_KEY"},
    "codex_cli": {"OPENAI_API_KEY", "CODEX_API_KEY"},
    "antigravity_cli": {"GEMINI_API_KEY", "GOOGLE_API_KEY"},
    "pi_cli": {"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY",
               "DEEPSEEK_API_KEY", "PI_CODING_AGENT_DIR"},
    "hermes_cli": {"OPENROUTER_API_KEY", "NOUS_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                   "GEMINI_API_KEY", "HERMES_HOME"},
    "custom_cli": set(),
}


@pytest.mark.parametrize("provider", PROVIDER_KEYS)
def test_agent_env_whitelists_only_target_credentials(monkeypatch, provider):
    safe = {
        "PATH": "/fixture/bin", "HOME": "/fixture/home", "LANG": "en_US.UTF-8",
        "LC_ALL": "C", "TMPDIR": "/fixture/tmp", "HTTP_PROXY": "http://proxy.example",
        "NO_COLOR": "1",
    }
    secret_names = set().union(*PROVIDER_KEYS.values(), {
        "BOCHA_API_KEY", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY",
        "BING_SEARCH_KEY", "GOOGLE_CSE_KEY", "CLAUDECODE", "UNLISTED_VALUE",
    })
    secrets = {name: f"fixture-{name}" for name in secret_names}
    monkeypatch.setattr(cli_agents.os, "environ", {**safe, **secrets})
    monkeypatch.setattr(cli_agents, "extra_search_paths", lambda: [])
    assert cli_agents.build_agent_env(provider) == {
        **safe, **{key: secrets[key] for key in PROVIDER_KEYS[provider]},
    }
