"""M32 飞书历史补拉、实时消息去重与后台服务路由的离线回归。"""
import asyncio
import json
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import im_bot_gateway as bot
from core import feishu_catchup as catchup


API = "/api/im-bot"
CHAT = "oc_research"
OWNER = "ou_owner"
NOW = 1796219639696


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(bot, "runtime_footer", lambda: "Offline")


def history_item(message_id, when, *, text="/help", sender=OWNER,
                 sender_type="user", id_type="open_id", msg_type="text", deleted=False):
    return {"message_id": message_id, "create_time": str(when), "msg_type": msg_type, "deleted": deleted,
            "sender": {"id": sender, "sender_type": sender_type, "id_type": id_type},
            "body": {"content": json.dumps({"text": text})}}


def select(items, **kwargs):
    return catchup.select_missed_messages(items, chat_id=CHAT, allowed_senders=[OWNER], now_ms=NOW, **kwargs)


def event_ids(events):
    return [event["header"]["event_id"] for event in events]


def test_select_filters_and_replays_latest_in_stable_order():
    items = [
        history_item("before", NOW - 1001),
        history_item("latest", NOW - 1),
        history_item("answer", NOW - 1000, sender="cli_bot", sender_type="app", msg_type="interactive"),
        history_item("at-answer", NOW - 1000),
        history_item("first", NOW - 999),
        {**history_item("tie-1", NOW - 10, text="@_user_1 /help"), "mentions": [{"key": "@_user_1"}]},
        history_item("withdrawn", NOW, deleted=True),
        history_item("withdrawn-app", NOW, sender_type="app", deleted=True),
        history_item("card", NOW, msg_type="interactive"),
        history_item("system", NOW, sender_type="system"),
        history_item("wrong-id-type", NOW, id_type="user_id"),
        history_item("stranger", NOW, sender="ou_stranger"),
        history_item("malformed", "not-time"),
        history_item("", NOW),
        history_item("processed", NOW),
        history_item("tie-2", NOW - 10),
        history_item("tie-2", NOW - 10),
    ]
    events = select(items, processed_ids=["processed"], max_batch=3)
    assert event_ids(events) == ["tie-1", "tie-2", "latest"]
    event = bot.parse_inbound_event("feishu", events[0])
    assert event.target == CHAT and event.content == "/help"
    assert event.metadata["sender_id"] == OWNER and event.metadata["platform_event_id"] == "tie-1"
    assert events[0]["_catchup_meta"] == {"chat_id": CHAT, "message_id": "tie-1", "create_time_ms": NOW - 10}
    assert events[1]["event"]["message"]["mentions"] == []
    assert event_ids(select(items, processed_ids=["processed"])) == ["first", "tie-1", "tie-2", "latest"]
    assert select(items, max_batch=0) == []


def test_select_enforces_window_and_cursor():
    start = NOW - catchup.DEFAULT_CATCHUP_WINDOW_SEC * 1000
    items = [history_item("old", start - 1), history_item("edge", start), history_item("new", start + 1)]
    assert event_ids(select(items)) == ["edge", "new"]
    assert event_ids(select(items, last_create_time_ms=start)) == ["new"]


def test_store_claim_retry_and_persist(tmp_path):
    store = catchup.FeishuCatchupStore()
    gate = threading.Barrier(8)

    def claim():
        gate.wait(timeout=2)
        return store.claim_message(CHAT, "om_one")

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(lambda _: claim(), range(8))) == 1
    store.release_message(CHAT, "om_one")
    assert store.claim_message(CHAT, "om_one")
    store.commit_message(CHAT, "om_one", NOW)
    store.record_chat_cursor(CHAT, NOW - 1)
    assert not store.claim_message(CHAT, "om_one")
    assert store.claim_message(CHAT, "")
    assert store.claim_message("", "om_one")
    path = tmp_path / "im_bot_feishu_cursor.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(tmp_path.glob("*.tmp"))
    restarted = catchup.FeishuCatchupStore()
    state = restarted.get_chat_state(CHAT)
    assert state == {"last_create_time_ms": NOW, "processed_ids": ["om_one"]}
    state["processed_ids"].clear()
    assert not restarted.claim_message(CHAT, "om_one")


def test_store_atomic_replace_failure_keeps_disk_and_in_memory_dedupe(tmp_path, monkeypatch):
    store = catchup.FeishuCatchupStore()
    store.commit_message(CHAT, "om_one", NOW)
    path = tmp_path / "im_bot_feishu_cursor.json"
    previous = path.read_bytes()

    def fail_replace(*args):
        raise OSError("offline write failure")

    monkeypatch.setattr("core.file_io.os.replace", fail_replace)
    store.commit_message(CHAT, "om_two", NOW + 1)
    assert path.read_bytes() == previous
    assert not list(tmp_path.glob("*.tmp"))
    assert not store.claim_message(CHAT, "om_two")


def test_store_merges_chat_sources(tmp_path):
    store = catchup.FeishuCatchupStore()
    store.record_chat_cursor(CHAT, NOW)
    (tmp_path / "im_bot_sessions.json").write_text(json.dumps({
        f"feishu:{CHAT}": {}, "feishu:oc_second": {}, "feishu:ou_user": {}, "telegram:oc_other": {},
    }), encoding="utf-8")
    assert store.known_chat_ids([CHAT, "oc_alert", "ou_ignore"]) == [CHAT, "oc_second", "oc_alert"]


def configure(gateway, **extra):
    gateway.update_config({"feishu": {
        "enabled": True, "app_id": "cli_offline", "app_secret": "secret", "alert_chat_id": CHAT,
        "allowed_senders": [OWNER], **extra,
    }})


def connector_run():
    return bot._ConnectorRun(credentials=("cli_offline", "secret"))


def fake_http(items, calls, *, pages=None):
    async def request(url, *, method, payload, timeout, headers=None):
        path = urlsplit(url).path
        if path == "/callback/ws/endpoint":
            calls.append("connect")
            return {"code": 0, "data": {"URL": "wss://offline.invalid"}}
        if path.endswith("/tenant_access_token/internal"):
            assert payload == {"app_id": "cli_offline", "app_secret": "secret"}
            return {"code": 0, "tenant_access_token": "offline-token"}
        assert path == "/open-apis/im/v1/messages"
        assert headers == {"Authorization": "Bearer offline-token"}
        query = parse_qs(urlsplit(url).query)
        if method == "GET":
            calls.append("history")
            assert query["container_id_type"] == ["chat"] and query["container_id"] == [CHAT]
            assert query["page_size"] == ["20"] and query["sort_type"] == ["ByCreateTimeAsc"]
            assert 0 <= int(time.time()) - int(query["start_time"][0]) <= 86407
            data = pages[query.get("page_token", [""])[0]] if pages is not None else {
                "items": items, "has_more": False,
            }
            return {"code": 0, "data": data}
        assert method == "POST" and payload["receive_id"] == CHAT
        calls.append("reply")
        return {"code": 0}

    return request


def fake_sdk(receive):
    class Client:
        def __init__(self, *_args, event_handler, **_kwargs):
            self.handler = event_handler

        async def _connect(self):
            asyncio.create_task(self._receive_message_loop())

        async def _receive_message_loop(self):
            await receive(self.handler)

        async def _ping_loop(self):
            await asyncio.Event().wait()

        async def _disconnect(self):
            pass

    return SimpleNamespace(ws=SimpleNamespace(Client=Client), LogLevel=SimpleNamespace(CRITICAL=50))


def test_websocket_catchup_and_live_delivery_share_claim(monkeypatch):
    gateway = bot.IMBotGateway()
    configure(gateway)
    now = int(time.time() * 1000)
    item = history_item("om_duplicate", now - 5)
    calls = []
    manager = bot.IMConnectorManager(gateway, http_fn=fake_http([item], calls))

    async def exercise():
        replying = asyncio.Event()
        live_sent = asyncio.Event()
        original = manager._feishu_reply

        async def send(run, delivery):
            replying.set()
            await live_sent.wait()
            return await original(run, delivery)

        async def receive(handler):
            await replying.wait()
            event, = catchup.select_missed_messages([item], chat_id=CHAT, allowed_senders=[OWNER])
            event.pop("_catchup_meta")
            event["header"]["event_id"] = "websocket-envelope-id"
            handler._do_without_validation(json.dumps(event))
            live_sent.set()
            while run.last_catchup_at is None:
                await asyncio.sleep(0)
            handler._do_without_validation(json.dumps(event))

        monkeypatch.setattr(manager, "_feishu_reply", send)
        run = connector_run()
        assert await asyncio.wait_for(manager._feishu_session(run, fake_sdk(receive), SimpleNamespace()), 3)
        assert live_sent.is_set()
        assert run.last_catchup_count == run.messages_handled == 1
        assert calls == ["connect", "history", "reply"]
        assert manager._catchup_store.get_chat_state(CHAT)["processed_ids"] == ["om_duplicate"]

    asyncio.run(exercise())


def test_failed_reply_releases_claim_and_retries(monkeypatch):
    gateway = bot.IMBotGateway()
    configure(gateway)
    now = int(time.time() * 1000)
    manager = bot.IMConnectorManager(gateway, http_fn=fake_http([
        history_item("om_retry", now - 50), history_item("om_next", now - 40),
    ], []))

    async def exercise():
        async def fail_send(*args):
            return False

        with monkeypatch.context() as patches:
            patches.setattr(manager, "_feishu_reply", fail_send)
            assert (await manager.catchup_feishu_now())["replayed"] == 0
        assert manager._catchup_store.get_chat_state(CHAT)["processed_ids"] == []
        assert (await manager.catchup_feishu_now())["replayed"] == 2
        assert manager._catchup_store.get_chat_state(CHAT)["processed_ids"] == ["om_retry", "om_next"]

    asyncio.run(exercise())


def test_cancelled_research_releases_claim_after_worker_exits():
    running = threading.Event()
    can_exit = threading.Event()
    cancelled = threading.Event()

    def runner(_question, *, cancel_event, **kwargs):
        running.set()
        assert cancel_event.wait(2)
        cancelled.set()
        assert can_exit.wait(2)
        return {"status": "cancelled", "reply": "已停止"}

    gateway = bot.IMBotGateway(chat_runner=runner)
    configure(gateway)
    manager = bot.IMConnectorManager(gateway)
    item = history_item("om_interrupted", NOW, text="请帮我分析论文")
    payload, = select([item])
    payload.pop("_catchup_meta")

    async def exercise():
        task = asyncio.create_task(manager._process_feishu_message(connector_run(), payload, threading.Event()))
        try:
            assert await asyncio.to_thread(running.wait, 2)
            task.cancel()
            assert await asyncio.to_thread(cancelled.wait, 2)
            assert not manager._catchup_store.claim_message(CHAT, "om_interrupted")
        finally:
            can_exit.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert manager._catchup_store.claim_message(CHAT, "om_interrupted")
        assert manager._catchup_store.get_chat_state(CHAT)["processed_ids"] == []

    asyncio.run(exercise())


def test_live_permanent_rejections_are_committed():
    gateway = bot.IMBotGateway()
    configure(gateway, catchup_missed_messages=False)
    calls = []
    manager = bot.IMConnectorManager(gateway, http_fn=fake_http([], calls))
    items = [
        history_item("om_forbidden", NOW, sender="ou_stranger"),
        history_item("om_invalid", NOW + 1, text=""),
    ]

    async def receive(handler):
        for item in items:
            payload, = catchup.select_missed_messages(
                [item], chat_id=CHAT, allowed_senders=[OWNER, "ou_stranger"], now_ms=NOW,
            )
            payload.pop("_catchup_meta")
            assert handler._do_without_validation(json.dumps(payload)) is None
            assert handler._do_without_validation(json.dumps(payload)) is None

    asyncio.run(manager._feishu_session(connector_run(), fake_sdk(receive), SimpleNamespace()))
    assert calls == ["connect"]
    assert manager._catchup_store.get_chat_state(CHAT)["processed_ids"] == ["om_forbidden", "om_invalid"]
    assert [event["status"] for event in gateway.events()] == ["sender_denied", "invalid_payload"]


def test_manual_route_bypasses_automatic_toggle_and_reads_all_pages(monkeypatch):
    gateway = bot.IMBotGateway()
    configure(gateway, catchup_missed_messages=False)
    now = int(time.time() * 1000)
    calls = []
    pages = {
        "": {"items": [history_item("om_answered", now - 150)], "has_more": True, "page_token": "next"},
        "next": {"items": [history_item("om_bot", now - 100, sender_type="app", msg_type="interactive"),
                           history_item("om_missed", now - 50)], "has_more": False},
    }
    manager = bot.IMConnectorManager(gateway, http_fn=fake_http([], calls, pages=pages))

    async def receive(_handler):
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(manager._feishu_session(connector_run(), fake_sdk(receive), SimpleNamespace()))
    assert calls == ["connect"]

    monkeypatch.setattr(bot, "IMConnectorManager", lambda gateway: manager)
    monkeypatch.setattr(bot, "_background_service_module", lambda: None)
    app = FastAPI()
    bot.register_im_bot_routes(app)
    client = TestClient(app)
    status_url = f"{API}/connectors/status"
    before = client.get(status_url).json()
    assert before["connectors"]["feishu"]["last_catchup_at"] is None
    assert before["connectors"]["feishu"]["last_catchup_count"] == 0
    assert before["background_service"] == {
        "supported": False, "installed": False, "running": False, "mode": "stopped", "message": "",
    }
    response = client.post(f"{API}/connectors/feishu/catchup")
    assert response.status_code == 200
    result = response.json()
    assert (result["status"], result["channel"], result["replayed"], result["chats"]) == ("ok", "feishu", 1, 1)
    assert result["connector"]["last_catchup_at"] > 0
    assert result["connector"]["last_catchup_count"] == 1
    assert client.get(status_url).json()["connectors"]["feishu"] == result["connector"]
    assert calls == ["connect", "history", "history", "reply"]
    assert manager._catchup_store.get_chat_state(CHAT)["processed_ids"] == ["om_missed"]
    legacy_keys = set(client.get("/api/im-bots/config").json()["channels"]["feishu"])
    assert legacy_keys == {
        "enabled", "verification_token", "allowed_senders", "default_project_id", "app_id", "app_secret",
        "push_human_gates", "push_failover_alerts",
    }


def test_background_service_routes(monkeypatch):
    app = FastAPI()
    bot.register_im_bot_routes(app)
    client = TestClient(app)
    service = f"{API}/background-service"
    status = {"supported": True, "installed": False, "running": False, "mode": "stopped", "message": ""}

    def toggle(enabled):
        status.update(installed=enabled, running=enabled, mode="background" if enabled else "stopped")
        return status

    module = SimpleNamespace(get_status=lambda: status, enable_background_service=lambda: toggle(True),
                             disable_background_service=lambda: toggle(False))
    monkeypatch.setattr(bot, "_background_service_module", lambda: module)
    assert client.post(f"{service}/enable").json()["running"] is True
    assert client.get(f"{API}/connectors/status").json()["background_service"] == status
    assert client.post(f"{service}/disable").json()["running"] is False
    status["supported"] = False
    assert client.post(f"{service}/enable").status_code == 501
    monkeypatch.setattr(bot, "_background_service_module", lambda: None)
    assert client.post(f"{service}/disable").status_code == 501
