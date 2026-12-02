"""覆盖并发凭据读取、配置发布与应用关服。"""

import os
import signal
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, cli_agents_api, degradation, monitor, paper_scans, proactive_scheduler
from app.backend import config as cfg
from app.backend import logging as backend_logging
from app.backend import profile, research_reports, server
from core import lifecycle
from skills import web_search
from workflows import control, history

CREDENTIAL_FIELDS = {
    "BOCHA_API_KEY": "web_search_bocha_key",
    "BING_SEARCH_KEY": "web_search_bing_key",
    "GOOGLE_CSE_KEY": "web_search_cse_key",
    "GOOGLE_CSE_CX": "web_search_cse_cx",
    "SEARXNG_URL": "web_search_searxng_url",
}
POOL_TYPES = {
    "core.codex_app_server": "CodexAppServerPool",
    "core.minimax_acp": "MiniMaxACPPool",
}
FOREIGN_REQUESTS = [
    {"Origin": "https://evil.example"},
    {"Forwarded": "for=127.0.0.1"},
    {"X-Forwarded-For": "127.0.0.1"},
]


@pytest.mark.parametrize("explicit", [False, True], ids=["environment-fallback", "input-precedence"])
@pytest.mark.parametrize(("provider", "keys"), [
    ("bocha", ("BOCHA_API_KEY",)),
    ("google_cse", ("GOOGLE_CSE_KEY", "GOOGLE_CSE_CX")),
    ("bing", ("BING_SEARCH_KEY",)),
    ("searxng", ("SEARXNG_URL",)),
])
def test_search_provider_credential_precedence(monkeypatch, provider, keys, explicit):
    environment = {key: f"env-{key}" for key in keys}
    supplied = {key: f"input-{key}" for key in keys}
    if provider == "searxng":
        environment["SEARXNG_URL"] = "https://environment.example"
        supplied["SEARXNG_URL"] = "https://input.example"
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    expected = supplied if explicit else environment

    # Bing 只用该值判定是否配置，记录实际解析结果以验证优先级。
    credential = web_search._credential
    read = {}

    def record(key, credentials=None):
        read[key] = credential(key, credentials)
        return read[key]

    monkeypatch.setattr(web_search, "_credential", record)
    urlopen = Mock(side_effect=lambda *a, **kw: BytesIO(b"{}"))
    http_get = Mock(return_value="{}")
    monkeypatch.setattr(web_search.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(web_search, "_http_get", http_get)
    inp = web_search.WebSearchInput(query="fixture query", provider=provider,
                                   credentials=supplied if explicit else None)
    output = web_search.run(inp)
    assert output.ok is False
    assert output.errors == [f"{provider}: empty"]
    assert read == expected
    if provider == "bocha":
        request = urlopen.call_args.args[0]
        assert request.get_header("Authorization") == f"Bearer {expected['BOCHA_API_KEY']}"
        http_get.assert_not_called()
    else:
        http_get.assert_called_once()
        urlopen.assert_not_called()
        url = urlsplit(http_get.call_args.args[0])
        if provider == "google_cse":
            params = parse_qs(url.query)
            assert params["key"] == [expected["GOOGLE_CSE_KEY"]]
            assert params["cx"] == [expected["GOOGLE_CSE_CX"]]
        elif provider == "searxng":
            assert f"{url.scheme}://{url.netloc}" == expected["SEARXNG_URL"]


@pytest.fixture
def isolated_config(monkeypatch, tmp_path):
    settings = cfg.default_config()
    monkeypatch.setattr(cfg, "config", settings)
    monkeypatch.setattr(cfg, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(cfg, "_CONFIG_LOCK", threading.RLock())
    monkeypatch.setattr(cfg, "notify_change", Mock())
    return settings


def test_parallel_search_passes_credentials_without_changing_environment(monkeypatch, isolated_config):
    credentials = {key: f"config-{key}" for key in CREDENTIAL_FIELDS}
    for key, field in CREDENTIAL_FIELDS.items():
        monkeypatch.setenv(key, f"environment-{key}")
        setattr(isolated_config.llm, field, credentials[key])
    before = dict(os.environ)
    providers = ("bocha", "google_cse", "bing", "searxng")
    inside_search = threading.Barrier(len(providers), timeout=5)
    seen = {}

    def run(inp):
        # 所有调用同时停在 skill 入口，每个线程均在返回前读取环境。
        inside_search.wait()
        seen[inp.provider] = (dict(os.environ), inp.credentials)
        inside_search.wait()
        return web_search.WebSearchOutput(
            results=[{"title": inp.query, "url": "https://result.example"}], provider_used=inp.provider,
        )

    monkeypatch.setattr(web_search, "run", run)
    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        futures = {provider: pool.submit(chat.search_web, provider, provider=provider) for provider in providers}
        for provider, future in futures.items():
            result = future.result(timeout=6)
            assert result["status"] == "ok", result
            assert result["provider"] == provider
    assert seen == {provider: (before, credentials) for provider in providers}
    assert dict(os.environ) == before


FIELDS = ("provider", "llm_base_url", "llm_api_key")
ORIGIN_A = ("openai", "https://first.example/v1", "fixture-first-key")
ORIGIN_B = ("anthropic", "https://second.example/v1", "fixture-second-key")
ROTATED_A = (*ORIGIN_A[:2], "fixture-rotated-key")


def values(settings):
    return tuple(getattr(settings, field) for field in FIELDS)


def payload(origin):
    return dict(zip(FIELDS, origin, strict=True))


@pytest.fixture
def origin_config(isolated_config):
    for field, value in payload(ORIGIN_A).items():
        setattr(isolated_config.llm, field, value)
    return isolated_config


def test_config_writers_publish_complete_snapshots_to_parallel_readers(monkeypatch, origin_config):
    app = FastAPI()
    cfg.register_config_routes(app)
    readers = 3
    phase = threading.Barrier(readers + 1, timeout=5)
    real_save = cfg.save_config
    transitions = [
        ("profile", ORIGIN_B), ("flat", ORIGIN_A), ("http", ROTATED_A),
    ] * 3

    def coordinated_save(candidate=None):
        assert cfg._CONFIG_LOCK._is_owned()
        phase.wait()
        phase.wait()
        return real_save(candidate)

    monkeypatch.setattr(cfg, "save_config", coordinated_save)

    def read_snapshots():
        snapshots = []
        for _ in transitions:
            reference = origin_config.llm
            first_field = reference.provider
            phase.wait()  # 允许写入者继续。
            phase.wait()  # 写入者已进入 save_config，锁仍在持有。
            during = values(origin_config.llm)
            phase.wait()
            phase.wait()  # 写入已返回。
            held = (first_field, reference.llm_base_url, reference.llm_api_key)
            snapshots.append((held, during, values(origin_config.llm)))
            phase.wait()  # 保证本轮读完后才进入下一次写入。
        return snapshots

    with TestClient(app) as api, ThreadPoolExecutor(max_workers=readers) as pool:
        futures = [pool.submit(read_snapshots) for _ in range(readers)]
        try:
            for mode, origin in transitions:
                phase.wait()
                if mode == "profile":
                    assert profile._apply_to_current_config({"llm": payload(origin)}, reset=False) == len(FIELDS)
                elif mode == "flat":
                    assert cfg.apply_flat_updates(payload(origin)) == len(FIELDS)
                else:
                    response = api.put("/api/settings/llm/llm_api_key", json={"value": origin[-1]})
                    assert response.status_code == 200, response.text
                    assert response.json()["changed"] is True
                phase.wait()
                phase.wait()
            results = [future.result(timeout=5) for future in futures]
        finally:
            phase.abort()

    for snapshots in results:
        previous = ORIGIN_A
        for (_, expected), (held, during, after) in zip(transitions, snapshots, strict=True):
            assert held == previous
            assert during in (previous, expected)
            assert after == expected
            previous = expected


@pytest.mark.parametrize("updates", [
    {"llm_base_url": ORIGIN_B[1]},
    {"provider": ORIGIN_B[0]},
    {"provider": ORIGIN_B[0], "llm_base_url": ORIGIN_B[1], "llm_api_key": "***"},
])
def test_profile_merge_rejects_cross_origin_secret_reuse(origin_config, updates):
    previous = origin_config.llm
    with pytest.raises(ValueError, match="API Key"):
        profile._apply_to_current_config({"llm": updates}, reset=False)
    assert origin_config.llm is previous
    assert values(previous) == ORIGIN_A
    assert not cfg.CONFIG_PATH.exists()


def test_profile_reset_publishes_fresh_settings_without_old_secret(origin_config):
    previous = origin_config.llm
    assert profile._apply_to_current_config({
        "llm": {**payload(ORIGIN_B), "llm_api_key": "***"},
    }, reset=True) == 2
    assert origin_config.llm is not previous
    assert values(previous) == ORIGIN_A
    assert values(origin_config.llm) == (*ORIGIN_B[:2], "")
    assert ORIGIN_A[-1] not in cfg.CONFIG_PATH.read_text()


def test_cli_activation_holds_config_lock_and_restores_previous_reference(monkeypatch, origin_config):
    app = FastAPI()
    cli_agents_api.register_cli_agent_routes(app)
    monkeypatch.setattr(cli_agents_api, "probe_agent", lambda provider: {"installed": True})
    previous = origin_config.llm
    observations = []

    def failed_save():
        observations.append((cfg._CONFIG_LOCK._is_owned(), origin_config.llm, values(previous)))
        return False

    monkeypatch.setattr(cfg, "save_config", failed_save)
    response = TestClient(app).post("/api/cli-agents/activate", json={"provider": "codex_cli", "model": "fixture"})
    assert response.status_code == 503, response.text
    [(owned, candidate, prior_values)] = observations
    assert owned is True
    assert candidate is not previous
    assert (candidate.provider, candidate.llm_model) == ("codex_cli", "fixture")
    assert prior_values == ORIGIN_A
    assert origin_config.llm is previous
    assert values(previous) == ORIGIN_A


@pytest.mark.parametrize("headers", FOREIGN_REQUESTS)
def test_quit_rejects_cross_origin_and_forwarded_requests(monkeypatch, headers):
    terminate = Mock()
    monkeypatch.setattr(server, "_graceful_self_terminate", terminate)
    response = TestClient(server.app).post("/app/quit", headers=headers)
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    terminate.assert_not_called()


def test_local_quit_starts_graceful_shutdown_in_daemon_thread(monkeypatch):
    started = threading.Event()
    workers = []

    def terminate():
        workers.append(threading.current_thread())
        started.set()

    monkeypatch.setattr(server, "_graceful_self_terminate", terminate)
    response = TestClient(server.app).post("/app/quit", headers={"Origin": "http://testserver"})
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert started.wait(timeout=5)
    [worker] = workers
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert worker.daemon is True
    assert worker.name == "app-graceful-quit"


@pytest.mark.parametrize(("options", "kill_fails", "expected"), [
    ({}, False, [("sleep", 0.2), ("kill", 42, signal.SIGTERM), ("sleep", 5.0), ("exit", 0)]),
    ({"delay": 0, "fallback_timeout": 0.01}, False,
     [("kill", 42, signal.SIGTERM), ("sleep", 0.01), ("exit", 0)]),
    ({"delay": 0, "fallback_timeout": 0.01}, True, [("kill", 42, signal.SIGTERM), ("exit", 0)]),
])
def test_graceful_termination_orders_signal_timeout_and_fallback(monkeypatch, options, kill_fails, expected):
    events = []

    def kill(pid, sig):
        events.append(("kill", pid, sig))
        if kill_fails:
            raise OSError("fixture signal failure")

    monkeypatch.setattr(server, "os", SimpleNamespace(
        getpid=lambda: 42, kill=kill, _exit=lambda code: events.append(("exit", code)),
    ))
    monkeypatch.setattr(server, "time", SimpleNamespace(sleep=lambda duration: events.append(("sleep", duration))))
    server._graceful_self_terminate(**options)
    assert events == expected


@pytest.fixture
def lifespan_app(monkeypatch):
    async def noop_scheduler():
        return None

    start_thread = threading.Thread.start

    def start_without_lazy_load(thread):
        target = getattr(thread, "_target", None)
        if getattr(target, "__name__", "") == "_load_lazy_modules":
            return
        start_thread(thread)

    monkeypatch.setattr(threading.Thread, "start", start_without_lazy_load)
    monkeypatch.setattr(cfg, "apply_embed_url_env", Mock(return_value=""))
    monkeypatch.setattr(backend_logging, "startup_logger", Mock())
    monkeypatch.setattr(lifecycle, "record_startup", Mock())
    monkeypatch.setattr(lifecycle, "finish_startup", Mock(return_value=0))
    monkeypatch.setattr(monitor, "get_monitor", Mock(return_value=Mock()))
    monkeypatch.setattr(history, "RunHistory", Mock())
    monkeypatch.setattr(proactive_scheduler, "run_c8_scheduler", noop_scheduler)
    monkeypatch.setattr(research_reports, "run_report_scheduler", noop_scheduler)
    monkeypatch.setattr(degradation, "background_probe", Mock())
    monkeypatch.setattr(degradation, "stop_background_probe", Mock(return_value=True))
    monkeypatch.setattr(control, "interrupt_interactive_runs", Mock(return_value=[]))
    monkeypatch.setattr(paper_scans, "interrupt_scans", Mock())
    return server.create_app()


def test_lifespan_shutdown_leaves_unimported_pools_unloaded(monkeypatch, lifespan_app):
    attempts = []

    class WatchPoolImports:
        def find_spec(self, fullname, path=None, target=None):
            if fullname in POOL_TYPES:
                attempts.append(fullname)
                raise ImportError(f"unexpected pool import: {fullname}")
            return None

    for name in POOL_TYPES:
        monkeypatch.delitem(sys.modules, name, raising=False)
        monkeypatch.delattr(sys.modules["core"], name.rsplit(".", 1)[1], raising=False)
    monkeypatch.setattr(sys, "meta_path", [WatchPoolImports(), *sys.meta_path])
    with TestClient(lifespan_app):
        assert not POOL_TYPES.keys() & sys.modules.keys()
    assert attempts == []
    assert not POOL_TYPES.keys() & sys.modules.keys()


def test_lifespan_exit_closes_live_pools(monkeypatch, lifespan_app):
    pools = {}
    for name in POOL_TYPES:
        pool = SimpleNamespace(_workers={object()}, close=Mock())
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(_POOL=pool))
        pools[name] = pool
    with TestClient(lifespan_app):
        for pool in pools.values():
            pool.close.assert_not_called()
    for pool in pools.values():
        pool.close.assert_called_once_with()


@pytest.mark.parametrize("name", POOL_TYPES)
def test_lifespan_exit_preserves_passively_initialized_real_pool(monkeypatch, lifespan_app, name):
    module = import_module(name)
    pool = getattr(module, POOL_TYPES[name])()
    monkeypatch.setattr(module, "_POOL", pool)
    assert not pool._workers and not pool._closed
    with TestClient(lifespan_app):
        assert module._POOL is pool
    assert module._POOL is pool
    assert not pool._workers
    assert not pool._closed
