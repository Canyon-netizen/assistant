"""P3 本机连接器和 HTTP 控制面离线回归。"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.backend import im_bot_gateway as bot

API = "/api/im-bot"
TOKEN = "12345:private-telegram-token"


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    return bot.IMBotGateway()


def configure(gateway, channel, **fields):
    return gateway.update_config({channel: {"enabled": True, **fields}})


def wait_for(predicate):
    deadline = time.monotonic() + 2
    while not predicate():
        if time.monotonic() > deadline:
            pytest.fail("本机连接器未到达期望状态")
        threading.Event().wait(0.005)


def telegram_message(update_id, sender):
    return {"update_id": update_id, "message": {
        "from": {"id": sender}, "chat": {"id": 9}, "text": "/help@ResearchBot",
    }}


def test_telegram_polls_offsets_delivers_callbacks_and_preserves_allowlist(gateway):
    configure(gateway, "telegram", bot_token=TOKEN, bot_username="ResearchBot",
              webhook_secret="external-webhook", allowed_senders=["7"])
    calls = []
    pending = threading.Event()
    cancelled = threading.Event()
    callback = {"update_id": 45, "callback_query": {
        "id": "callback", "from": {"id": 7}, "message": {"chat": {"id": 9}}, "data": "/help",
    }}

    async def http(url, *, method, payload, timeout):
        parts = urlsplit(url)
        assert parts.netloc == "api.telegram.org"
        assert parts.path.startswith(f"/bot{TOKEN}/")
        action = parts.path.rsplit("/", 1)[1]
        calls.append((action, method, parse_qs(parts.query), payload, timeout))
        if action == "getUpdates" and len(calls) == 1:
            return {"ok": True, "result": [telegram_message(43, 8), telegram_message(44, 7), callback]}
        if action == "getUpdates":
            pending.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        return {"ok": True, "result": True}

    manager = bot.IMConnectorManager(gateway, http_fn=http)
    try:
        assert manager.start("telegram")["state"] == "running"
        assert pending.wait(2)
        status = manager.status()["telegram"]
        assert status["state"] == "running" and status["messages_handled"] == 2
        assert status["last_poll_at"] >= status["started_at"]
        assert manager.start("telegram")["started_at"] == status["started_at"]
        assert [call[0] for call in calls] == ["getUpdates", "sendMessage", "answerCallbackQuery", "sendMessage", "getUpdates"]
        assert calls[0][2]["offset"] == ["0"]
        assert calls[0][2]["timeout"] == ["20"]
        assert calls[-1][2]["offset"] == ["46"]
        assert calls[1][3]["chat_id"] == "9"
        assert calls[1][3]["text"].endswith(bot.runtime_footer()[:240])
        assert calls[2][3] == {"callback_query_id": "callback"}
        assert "sender_denied" in {event["status"] for event in gateway.events()}
        with pytest.raises(HTTPException) as denied:
            gateway.webhook("telegram", telegram_message(46, 7), None, None)
        assert denied.value.status_code == 403
        assert manager.stop("telegram")["state"] == "stopped"
        assert cancelled.is_set()
        manager.start("telegram")
        wait_for(lambda: len(calls) == 6)
        assert calls[-1][2]["offset"] == ["46"]
    finally:
        manager.shutdown()


def test_telegram_backoff_redacts_credentials_and_recovers(gateway, monkeypatch, caplog):
    configure(gateway, "telegram", bot_token=TOKEN)
    monkeypatch.setattr(bot, "_BACKOFF", (0.02, 0.05, 0.15, 0.3))
    attempts = []
    second = threading.Event()
    release = threading.Event()
    recovered = threading.Event()

    async def http(url, **_):
        attempts.append(time.monotonic())
        if len(attempts) == 2:
            second.set()
            while not release.is_set():
                await asyncio.sleep(0.005)
        if len(attempts) <= 2:
            raise OSError(f"Network error with {url}")
        if len(attempts) == 3:
            return {"ok": True, "result": []}
        recovered.set()
        await asyncio.Future()

    manager = bot.IMConnectorManager(gateway, http_fn=http)
    try:
        manager.start("telegram")
        assert second.wait(2)
        status = manager.status()["telegram"]
        assert status["state"] == "error" and "自动重试" in status["last_error"]
        assert TOKEN not in json.dumps(manager.status())
        release.set()
        assert recovered.wait(2)
        assert manager.status()["telegram"]["state"] == "running"
        assert manager.status()["telegram"]["last_error"] is None
        assert attempts[1] - attempts[0] >= 0.015
        assert attempts[2] - attempts[1] >= 0.04
        assert TOKEN not in caplog.text
    finally:
        manager.shutdown()


@pytest.mark.parametrize("status", [401, 502, 200, None])
def test_telegram_http_failure_hides_request_url(status, monkeypatch):
    url = f"https://api.telegram.org/bot{TOKEN}/getUpdates"

    def fail(request):
        assert str(request.url) == url
        if status is None:
            raise httpx.ReadTimeout(url, request=request)
        return httpx.Response(status, text=url)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda: httpx.MockTransport(fail))
    with pytest.raises(RuntimeError) as caught:
        asyncio.run(bot._connector_http(url, method="GET", payload=None, timeout=1))
    expected = "Telegram API request failed" if status in (None, 200) else f"Telegram API returned HTTP {status}"
    assert str(caught.value) == expected
    assert caught.value.__context__ is None


def test_telegram_stop_before_dispatch_replays_update_on_restart(gateway, monkeypatch):
    configure(gateway, "telegram", bot_token=TOKEN, allowed_senders=["7"])
    offsets = []
    sent = threading.Event()
    updates = [telegram_message(11, 8), telegram_message(12, 7)]

    async def http(url, **kwargs):
        parts = urlsplit(url)
        if parts.path.endswith("/sendMessage"):
            sent.set()
            return {"ok": True}
        offset = int(parse_qs(parts.query)["offset"][0])
        offsets.append(offset)
        if len(offsets) <= 2:
            return {"ok": True, "result": [update for update in updates if update["update_id"] >= offset]}
        await asyncio.Future()

    manager = bot.IMConnectorManager(gateway, http_fn=http)
    handle = manager._handle_update

    def stop_before_dispatch(channel, run, update):
        if update["update_id"] == 12 and len(offsets) == 1:
            manager.stop("telegram")
        return handle(channel, run, update)

    monkeypatch.setattr(manager, "_handle_update", stop_before_dispatch)
    try:
        manager.start("telegram")
        wait_for(lambda: not manager.status()["telegram"]["active"])
        assert [event["status"] for event in gateway.events()] == ["sender_denied"]
        manager.start("telegram")
        wait_for(lambda: len(offsets) >= 2)
        assert offsets[:2] == [0, 12]
        assert sent.wait(2)
        assert manager.status()["telegram"]["messages_handled"] == 1
    finally:
        manager.shutdown()


def test_lifecycle_does_not_spawn_duplicate_workers_during_stop(gateway):
    configure(gateway, "telegram", bot_token=TOKEN)
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def http(url, **_):
        calls.append(url)
        entered.set()
        assert release.wait(2)
        return {"ok": True, "result": [telegram_message(1, 7)]}

    manager = bot.IMConnectorManager(gateway, http_fn=http)
    try:
        manager.start("telegram")
        assert entered.wait(2)
        stopped = manager.stop("telegram")
        assert stopped["active"] and stopped["stopping"]
        assert manager.start("telegram")["started_at"] == stopped["started_at"]
        assert len(calls) == 1
        release.set()
        wait_for(lambda: manager.status()["telegram"]["state"] == "stopped")
        assert gateway.events() == []
    finally:
        release.set()
        manager.shutdown()


def test_feishu_sdk_websocket_dispatch_delivery_and_shutdown(gateway, monkeypatch):
    configure(gateway, "feishu", app_id="cli_test", app_secret="private-app-secret",
              allowed_senders=["ou_owner"], verification_token="webhook-only-token")
    connected = threading.Event()
    release_connect = threading.Event()
    received = threading.Event()
    disconnect = threading.Event()
    calls = []
    configured = []
    socket_url = "wss://example.invalid/ws?device_id=d&service_id=1"
    ws = SimpleNamespace(loop=object(), ClientConfig=lambda data: SimpleNamespace(**data))
    original_loop = ws.loop

    class Client:
        def __init__(self, app_id, app_secret, *, event_handler, auto_reconnect, log_level):
            assert (app_id, app_secret, auto_reconnect) == ("cli_test", "private-app-secret", False)
            self.handler = event_handler

        async def _connect(self):
            assert ws.loop is asyncio.get_running_loop()
            assert self._get_conn_url() == socket_url
            connected.set()
            while not release_connect.is_set():
                await asyncio.sleep(0.005)
            asyncio.create_task(self._receive_message_loop())

        async def _receive_message_loop(self):
            payload = {
                "header": {"event_type": "im.message.receive_v1"},
                "event": {"sender": {"sender_id": {"open_id": "ou_owner"}},
                          "message": {"chat_id": "oc_chat", "content": {"text": "/help"}}},
            }
            self.handler._do_without_validation(json.dumps(payload).encode())
            await asyncio.Future()

        async def _ping_loop(self):
            await asyncio.Future()

        async def _disconnect(self):
            disconnect.set()

        def _configure(self, options):
            configured.append(options.PingInterval)

    sdk = SimpleNamespace(ws=SimpleNamespace(Client=Client), LogLevel=SimpleNamespace(CRITICAL=50))
    monkeypatch.setattr(bot, "find_spec", lambda name: object())
    monkeypatch.setattr(bot, "import_module", {"lark_oapi": sdk, "lark_oapi.ws.client": ws}.__getitem__)

    async def http(url, *, payload, **kwargs):
        calls.append((url, payload, kwargs.get("headers")))
        if url.endswith("/callback/ws/endpoint"):
            assert kwargs["timeout"] <= bot._FEISHU_DISCOVERY_TIMEOUT
            return {"code": 0, "data": {"URL": socket_url, "ClientConfig": {"PingInterval": 90}}}
        if url.endswith("/internal"):
            return {"code": 0, "tenant_access_token": "tenant-secret"}
        received.set()
        return {"code": 0}

    manager = bot.IMConnectorManager(gateway, http_fn=http)
    try:
        assert manager.start("feishu")["connecting"]
        assert connected.wait(2)
        assert manager.status()["feishu"]["state"] != "running"
        release_connect.set()
        assert received.wait(2)
        state = manager.status()["feishu"]
        assert (state["state"], state["messages_handled"]) == ("running", 1)
        assert calls[0] == ("https://open.feishu.cn/callback/ws/endpoint",
                            {"AppID": "cli_test", "AppSecret": "private-app-secret"}, {"locale": "zh"})
        assert calls[2][1]["receive_id"] == "oc_chat"
        assert calls[2][2] == {"Authorization": "Bearer tenant-secret"}
        card = json.loads(calls[2][1]["content"])
        footer = bot.runtime_footer()[:240]
        assert footer.split(" · ", 1)[-1] in card["body"]["elements"][-1]["content"]
    finally:
        manager.shutdown()
    assert disconnect.is_set()
    assert manager.status()["feishu"]["state"] == "stopped"
    assert ws.loop is original_loop
    assert configured == [90]


@pytest.mark.parametrize("blocking_resolver", [False, True])
def test_feishu_discovery_is_cancelled_before_lifespan_teardown(gateway, monkeypatch, blocking_resolver):
    configure(gateway, "feishu", app_id="cli_test", app_secret="private-app-secret")
    discovery_started = threading.Event()
    cancelled = threading.Event()
    release_resolver = threading.Event()
    handshakes = []
    ws = SimpleNamespace(loop=object())
    original_loop = ws.loop

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def _connect(self):
            handshakes.append(True)

        async def _receive_message_loop(self):
            await asyncio.Future()

        async def _disconnect(self):
            pass

    async def http(url, **kwargs):
        assert url.endswith("/callback/ws/endpoint")
        try:
            if blocking_resolver:
                def resolve():
                    discovery_started.set()
                    release_resolver.wait(5)

                await asyncio.get_running_loop().run_in_executor(None, resolve)
            else:
                discovery_started.set()
                await asyncio.Future()
        finally:
            cancelled.set()

    sdk = SimpleNamespace(ws=SimpleNamespace(Client=Client), LogLevel=SimpleNamespace(CRITICAL=50))
    monkeypatch.setattr(bot, "find_spec", lambda name: object())
    monkeypatch.setattr(bot, "import_module", {"lark_oapi": sdk, "lark_oapi.ws.client": ws}.__getitem__)
    manager = bot.IMConnectorManager(gateway, http_fn=http)
    monkeypatch.setattr(bot, "IMConnectorManager", lambda gateway: manager)

    @asynccontextmanager
    async def lifespan(app):
        yield
        assert cancelled.is_set()
        assert not manager.status()["feishu"]["active"]
        assert ws.loop is original_loop
        assert handshakes == []

    app = FastAPI(lifespan=lifespan)
    bot.register_im_bot_routes(app)
    try:
        with TestClient(app) as client:
            assert client.post(f"{API}/connectors/feishu/start").status_code == 200
            assert discovery_started.wait(2)
            assert manager.status()["feishu"]["connecting"]
            worker = manager._runs["feishu"].thread
        assert not worker.is_alive()
    finally:
        release_resolver.set()


def test_routes_are_local_no_store_and_preserve_secrets(gateway, monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "find_spec", lambda name: None)
    app = FastAPI()
    bot.register_im_bot_routes(app)
    with TestClient(app) as client:
        get_status = lambda: client.get(f"{API}/connectors/status")
        start = lambda channel: client.post(f"{API}/connectors/{channel}/start")
        stopped = get_status()
        assert stopped.headers["cache-control"] == "no-store"
        assert stopped.json()["connectors"]["telegram"]["state"] == "stopped"
        for method, path in (("GET", "status"), ("POST", "telegram/start"), ("POST", "telegram/stop")):
            denied = client.request(method, f"{API}/connectors/{path}", headers={"Origin": "https://elsewhere.invalid"})
            assert denied.status_code == 403 and denied.headers["cache-control"] == "no-store"
        for channel, required in (("telegram", "bot_token"), ("feishu", "app_secret")):
            failure = start(channel)
            assert failure.status_code == 400 and required in failure.json()["detail"]
            assert failure.headers["cache-control"] == "no-store"
        assert start("unknown").status_code == 404
        bridge = start("wecom").json()["connector"]
        assert (bridge["state"], bridge["mode"]) == ("webhook_only", "webhook_bridge")
        assert "/webhook/wecom" in bridge["guidance"]

        secrets = {
            "telegram": {"bot_token": TOKEN, "webhook_secret": "telegram-webhook-secret"},
            "feishu": {"app_secret": "private-feishu-secret", "verification_token": "private-feishu-verification"},
            "wecom": {"bridge_token": "private-wecom-secret"},
        }
        channels = {channel: dict(fields, enabled=True) for channel, fields in secrets.items()}
        channels["feishu"]["app_id"] = "cli_test"
        channels["wecom"]["allowed_senders"] = ["owner"]
        first = client.put(f"{API}/config", json={"channels": channels})
        assert first.status_code == 200
        missing = start("feishu").json()["connector"]
        assert missing["state"] == "sdk_missing" and not missing["active"]
        assert "pip install lark-oapi" in missing["last_error"]
        assert get_status().json()["connectors"]["feishu"] == missing
        updates = {channel: {key: "" for key in fields} for channel, fields in secrets.items()}
        updates["telegram"].pop("bot_token")  # 也检查省略字段的行为。
        updates["telegram"]["push_human_gates"] = False
        saved = client.put(f"{API}/config", json=updates)
        on_disk = json.loads((tmp_path / "im_bot_config.json").read_text())
        for channel, fields in secrets.items():
            for name, secret in fields.items():
                assert on_disk[channel][name] == secret
                assert saved.json()["channels"][channel][name] == "***"
                assert secret not in saved.text
        assert client.put(f"{API}/config", json={"telegram": {"bot_token": None}}).json()["channels"]["telegram"]["bot_token"] == ""

        reply = client.post(f"{API}/test-command", json={
            "channel": "telegram", "sender_id": "local-preview", "text": "/ask 总结当前研究进度",
        }).json()
        assert "将把问题交给本机科研助手" in reply["text"]
        assert reply["text"].endswith(reply["footer"]) and reply["footer"] == bot.runtime_footer()[:240]
        events = client.get(f"{API}/events")
        assert events.headers["cache-control"] == "no-store"
        assert all(event["simulated"] for event in events.json()["events"])
        assert all(secret not in events.text for fields in secrets.values() for secret in fields.values())

        message = {"sender_id": "owner", "chat_id": "room", "text": "/help"}
        assert client.post(f"{API}/webhook/wecom", json=message).status_code == 403
        forwarded = client.post(f"{API}/webhook/wecom", json=message,
                                headers={"X-IM-Bot-Token": secrets["wecom"]["bridge_token"]})
        assert forwarded.status_code == 200 and forwarded.json()["text"].endswith(reply["footer"])


def test_app_lifespan_stops_connector_before_existing_teardown(gateway, monkeypatch):
    polling = threading.Event()
    cancelled = threading.Event()

    async def http(*args, **kwargs):
        polling.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    @asynccontextmanager
    async def lifespan(app):
        yield {"existing": True}
        assert cancelled.is_set()

    manager = bot.IMConnectorManager(gateway, http_fn=http)
    monkeypatch.setattr(bot, "IMConnectorManager", lambda gateway: manager)
    configure(gateway, "telegram", bot_token=TOKEN)
    app = FastAPI(lifespan=lifespan)
    bot.register_im_bot_routes(app)
    with TestClient(app) as client:
        assert client.post(f"{API}/connectors/telegram/start").status_code == 200
        assert polling.wait(2)
    assert manager.status()["telegram"]["state"] == "stopped"


@pytest.mark.parametrize("prefix", [API, "/api/im-bots"])
def test_local_im_validation_and_internal_errors_are_no_store(gateway, monkeypatch, prefix):
    def fail(_):
        raise RuntimeError(f"exception contains {TOKEN}")

    monkeypatch.setattr(bot.IMBotGateway, "events", fail)
    app = FastAPI()
    bot.register_im_bot_routes(app)
    with TestClient(app) as client:
        for method, path in (("PUT", "config"), ("POST", "test-command")):
            url = f"{prefix}/{path}"
            for content, code in ((f'{{"secret":"{TOKEN}",', 422), ("x" * (bot._MAX_BODY_BYTES + 1), 413)):
                rejected = client.request(method, url, content=content)
                assert rejected.status_code == code
                assert rejected.headers["cache-control"] == "no-store"
                assert TOKEN not in rejected.text
        failed = client.get(f"{prefix}/events")
        assert failed.status_code == 500
        assert failed.headers["cache-control"] == "no-store"
        assert TOKEN not in failed.text
