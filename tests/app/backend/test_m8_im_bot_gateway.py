"""M8.6 IM Bot 的离线 HTTP、运行时口径与安全回归。"""
from __future__ import annotations

import json
import stat
import threading
import time
from contextlib import contextmanager
from queue import Queue
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.bridge.channels import BridgeMessage, MessageType
from app.backend import im_bot_gateway as bot, workflows_api
from app.backend.config import config
from app.backend.research_projects import ProjectStore
from core.feishu_card_renderer import card_plain_text
from workflows import control

API = "/api/im-bots"
TOKEN = "private-bot-verification-token"
MODEL = "minimax/MiniMax-M3.1-Flash"
FOOTER = f"ResearchAssistant · MiniMax Code (mcode CLI) · {MODEL}"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(config.llm, "provider", "minimax_code")
    monkeypatch.setattr(config.llm, "llm_model", MODEL)
    app = FastAPI()
    bot.register_im_bot_routes(app)
    with TestClient(app) as client:
        yield client


def _configure(client, channel, **fields):
    body = {"enabled": True, "verification_token": TOKEN, **fields}
    response = client.put(f"{API}/config", json={"channels": {channel: body}})
    assert response.status_code == 200, response.text
    return response.json()


def _post(client, channel, payload, **kwargs):
    return client.post(f"{API}/webhook/{channel}", json=payload, **kwargs)


def _feishu(text, sender="ou_owner", event_id="event-message"):
    return {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "event_id": event_id, "token": TOKEN},
        "event": {
            "sender": {"sender_id": {"open_id": sender}, "sender_type": "user"},
            "message": {"chat_id": "oc_research", "message_type": "text", "content": json.dumps({"text": text})},
        },
    }


def _card(command, run_id, request_id, event_id="event-card"):
    return {
        "schema": "2.0",
        "header": {"event_type": "card.action.trigger", "event_id": event_id, "token": TOKEN},
        "event": {
            "operator": {"open_id": "ou_owner"}, "context": {"open_chat_id": "oc_research"},
            "action": {"value": {"command": command, "run_id": run_id, "request_id": request_id}},
            "token": "private-card-update-token",
        },
    }


def _simulate(client, channel, text, **fields):
    return client.post(f"{API}/test-command", json={"channel": channel, "text": text, "sender_id": "local", **fields})


def test_config_is_read_only_until_put_and_preserves_mask(client, tmp_path):
    path = tmp_path / "data" / "im_bot_config.json"
    initial = client.get(f"{API}/config")
    assert not path.parent.exists()
    assert initial.headers["Cache-Control"] == "no-store"
    settings = initial.json()
    assert set(settings["channels"]) == {"feishu", "wecom", "telegram", "webhook"}
    assert all(not channel["enabled"] and channel["push_human_gates"] and channel["push_failover_alerts"]
               for channel in settings["channels"].values())
    assert settings["capabilities"]["feishu"]["requires_public_ip"] is False
    assert settings["capabilities"]["telegram"]["transport"] == "long_polling"
    assert settings["safety"]["personal_wechat"]["supported"] is False

    saved = _configure(client, "feishu", allowed_senders=["ou_owner"])
    assert saved["readiness"]["feishu"]["ready"] is True
    assert saved["channels"]["feishu"]["verification_token"] == "***"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text())["feishu"]["verification_token"] == TOKEN
    saved["channels"]["feishu"]["push_human_gates"] = False
    assert client.put(f"{API}/config", json=saved).status_code == 200
    assert client.put(f"{API}/config", json={"feishu": {"push_failover_alerts": False}}).status_code == 200
    get_response = client.get(f"{API}/config")
    assert TOKEN not in get_response.text
    assert get_response.json()["channels"]["feishu"] == {
        "enabled": True, "verification_token": "***", "allowed_senders": ["ou_owner"],
        "default_project_id": "", "push_human_gates": False, "push_failover_alerts": False,
    }
    assert json.loads(path.read_text())["feishu"]["verification_token"] == TOKEN


def test_bad_config_and_failed_atomic_replace_keep_the_previous_file(client, tmp_path, monkeypatch):
    _configure(client, "webhook", allowed_senders=["owner"])
    path = tmp_path / "data" / "im_bot_config.json"
    before = path.read_bytes()
    for invalid in ({"enabled": 1}, {"allowed_senders": ["owner", True]}, {"default_project_id": 42}):
        response = client.put(f"{API}/config", json={"webhook": {"verification_token": "replacement", **invalid}})
        assert response.status_code == 422
        assert "replacement" not in response.text
        assert path.read_bytes() == before

    def failed_replace(*_):
        raise OSError("disk failure")

    with monkeypatch.context() as patch:
        patch.setattr("core.file_io.os.replace", failed_replace)
        response = client.put(f"{API}/config", json={"webhook": {"verification_token": "replacement"}})
    assert response.status_code == 503
    assert "replacement" not in response.text
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("deeply_nested", [False, True], ids=["corrupt", "deeply-nested"])
def test_unreadable_disk_config_fails_closed_without_rewriting(client, tmp_path, deeply_nested):
    path = tmp_path / "data" / "im_bot_config.json"
    path.parent.mkdir()
    original = b'{"webhook":{"verification_token":"on-disk-secret",'
    if deeply_nested:
        depth = 2000
        original += b'"allowed_senders":' + b"[" * depth + b'"deep-secret"' + b"]" * depth + b"}}"
    path.write_bytes(original)

    for method, route, payload in (
        ("GET", "config", None),
        ("PUT", "config", {"webhook": {"verification_token": "replacement-secret"}}),
        ("POST", "webhook/webhook", {"sender_id": "owner", "text": "/help", "token": TOKEN}),
    ):
        response = client.request(method, f"{API}/{route}", json=payload)
        assert response.status_code == 503
        assert response.json() == {"detail": "IM Bot 配置不可读取"}
        assert path.read_bytes() == original


def test_feishu_url_verification_is_exact_and_checks_configured_secret(client):
    payload = {"type": "url_verification", "challenge": "setup-challenge"}
    assert _post(client, "feishu", payload).json() == {"challenge": "setup-challenge"}
    _configure(client, "feishu", enabled=False)
    assert _post(client, "feishu", dict(payload, token=TOKEN)).json() == {"challenge": "setup-challenge"}
    for bad in (None, "wrong", [TOKEN]):
        response = _post(client, "feishu", dict(payload, token=bad))
        assert response.status_code == 403
        assert "setup-challenge" not in response.text


def test_webhook_fails_closed_before_dispatch(client):
    payload = {"sender_id": "owner", "chat_id": "room", "text": "/help", "token": TOKEN}
    assert _post(client, "webhook", payload).status_code == 403
    _configure(client, "webhook", allowed_senders=["owner"], verification_token="")
    assert _post(client, "webhook", payload).status_code == 403
    _configure(client, "webhook", allowed_senders=[])
    assert _post(client, "webhook", payload).status_code == 403
    _configure(client, "webhook", allowed_senders=["owner"])
    for extra in ({"sender_id": "Owner"}, {"sender_id": "owner "}, {"sender_id": None}, {"token": "wrong"}):
        assert _post(client, "webhook", {**payload, **extra}).status_code == 403
    response = _post(client, "webhook", payload)
    assert response.status_code == 200
    assert response.json()["card"]["footer"] == FOOTER


@contextmanager
def _live_gate(monkeypatch, run_id, step_id="review"):
    active = control.register_run(run_id, interactive_human=True)
    assert active.begin_step(step_id)
    ready, finished = Queue(), Queue()

    def wait():
        finished.put(active.wait_for_approval(step_id, {"state": "recorded", "value": "private preview"}, 10, ready.put))

    worker = threading.Thread(target=wait, daemon=True)
    worker.start()
    monkeypatch.setitem(workflows_api._RUN_PROGRESS, run_id, {"name": "文献复核"})
    try:
        yield ready.get(timeout=3), finished
    finally:
        control.release_run(active)
        worker.join(timeout=3)
        assert not worker.is_alive()


def test_status_uses_active_runtime_project_and_recent_gate_in_feishu_card(client, monkeypatch):
    project = ProjectStore().create({"request_id": "a" * 32, "title": "视觉复现", "objective": "检查模型稳定性"})
    _configure(client, "feishu", allowed_senders=["ou_owner"], default_project_id=project["id"])
    event = _feishu("@_user_1 /StAtUs")
    event["event"]["message"]["mentions"] = [{"key": "@_user_1"}]
    with _live_gate(monkeypatch, "run-now"):
        response = _post(client, "feishu", event)
    assert response.status_code == 200, response.text
    reply = response.json()
    assert FOOTER in reply["text"]
    assert "视觉复现" in reply["text"] and "run-now" in reply["text"]
    assert "private preview" not in response.text
    card = reply["card"]
    assert card["schema"] == "2.0" and "header" not in card
    elements = card["body"]["elements"]
    assert elements[0]["content"] == "**科研状态**"
    assert elements[-1]["content"] == f"<font color='grey'>{FOOTER.removeprefix('ResearchAssistant · ')}</font>"
    assert "run-now" in card_plain_text(card)
    assert reply["delivery"]["receive_id"] == "oc_research"
    assert json.loads(reply["delivery"]["content"]) == card
    monkeypatch.setattr(config.llm, "provider", "ollama")
    monkeypatch.setattr(config.llm, "ollama_model", "qwen3:8b")
    assert _simulate(client, "feishu", "状态").json()["footer"] == "ResearchAssistant · Ollama · qwen3:8b"


def test_metrics_executes_real_skill_and_surfaces_pixel_proxy_trap(client):
    _configure(client, "feishu", allowed_senders=["ou_owner"])
    result = _post(client, "feishu", _feishu("/metrics pixel consistency"))
    assert result.status_code == 200
    reply = result.json()
    markdown = card_plain_text(reply["card"])
    from skills.research.metric_freeze import run

    assert "FAIL" in markdown
    assert "SINGLE_PIXEL_PROXY_TRAP" in markdown
    assert run(text="pixel consistency")["spec_hash"] in markdown
    assert "SINGLE_PIXEL_PROXY_TRAP" in reply["text"] and FOOTER in reply["text"]


def test_scoop_executes_real_skill_using_project_binding(client, monkeypatch):
    from skills.research import scoop_audit

    project_id = "b" * 32
    looked_up = []

    def shelf(pid):
        looked_up.append(pid)
        return [{"title": "Graph network message passing", "high_overlap": True, "year": time.gmtime().tm_year}]

    monkeypatch.setattr(scoop_audit, "project_shelf", shelf)
    monkeypatch.setattr(scoop_audit, "_local_papers", lambda *_: [])
    _configure(client, "wecom", allowed_senders=["operator"], default_project_id=project_id)
    payload = {"sender_id": "operator", "chat_id": "room", "token": TOKEN,
               "text": "/撞车 Graph network message passing"}
    response = _post(client, "wecom", payload)
    assert response.status_code == 200
    reply = response.json()
    assert looked_up == [project_id]
    assert "红 1 / 黄 0 / 绿 0" in reply["text"]
    markdown = reply["card"]["markdown"]["content"]
    assert "需要明确碰撞边界" in markdown and FOOTER in markdown


def test_live_approve_and_reject_use_controller_and_validate_run_id(client, monkeypatch):
    _configure(client, "feishu", allowed_senders=["ou_owner"])
    with _live_gate(monkeypatch, "run-allow") as (gate, finished):
        response = _post(client, "feishu", _card("/批准", "run-allow", gate["request_id"]))
        assert response.status_code == 200
        reply = response.json()
        assert reply["status"] == "decision_received" and "已同意" in reply["text"]
        assert reply["card"]["type"] == "raw"
        card = reply["card"]["data"]
        assert card["schema"] == "2.0" and "header" not in card
        assert FOOTER.removeprefix("ResearchAssistant · ") in card["body"]["elements"][-1]["content"]
        assert finished.get(timeout=3)["state"] == "approved"
    with _live_gate(monkeypatch, "run-reject") as (_, finished):
        reply = _post(client, "feishu", _feishu("/reject run-reject 对照组缺失", event_id="reject-event")).json()
        assert reply["status"] == "decision_received" and "对照组缺失" in reply["text"]
        assert finished.get(timeout=3)["state"] == "rejected"
    unknown = _post(client, "feishu", _feishu("/approve absent", event_id="unknown-event")).json()
    assert unknown["status"] == "not_found" and "未找到" in unknown["text"]
    malformed = _post(client, "feishu", _feishu("/approve ../../escape", event_id="bad-event")).json()
    assert malformed["status"] == "invalid" and "运行 ID" in malformed["text"]


@pytest.mark.parametrize("run_id", ["card-run extra", "card-run\n", "card-run\x00", "x" * 161])
def test_feishu_card_rejects_entire_malformed_structured_run_id(client, monkeypatch, run_id):
    _configure(client, "feishu", allowed_senders=["ou_owner"])
    with _live_gate(monkeypatch, "card-run") as (gate, _):
        response = _post(client, "feishu", _card("拒绝", run_id, gate["request_id"]))
        assert response.status_code == 422
        assert control.control_snapshot("card-run")["approval"]["request_id"] == gate["request_id"]


@pytest.mark.parametrize("command", ["/ApPrOvE text-run", "拒绝 text-run 原因"])
def test_feishu_card_rejects_conflicting_text_and_structured_run_ids(client, monkeypatch, command):
    _configure(client, "feishu", allowed_senders=["ou_owner"])
    with _live_gate(monkeypatch, "text-run") as (gate, _):
        response = _post(client, "feishu", _card(command, "card-run", gate["request_id"]))
        assert response.status_code == 422
        assert control.control_snapshot("text-run")["approval"]["request_id"] == gate["request_id"]


def test_stale_card_and_replayed_message_cannot_approve_later_gate(client, monkeypatch):
    _configure(client, "feishu", allowed_senders=["ou_owner"])
    event = _feishu("/approve reused-run", event_id="duplicate-delivery")
    with _live_gate(monkeypatch, "reused-run", "first") as (first, done):
        assert _post(client, "feishu", event).json()["status"] == "decision_received"
        assert done.get(timeout=3)["state"] == "approved"
    with _live_gate(monkeypatch, "reused-run", "next") as (later, _):
        assert _post(client, "feishu", event).json()["status"] == "decision_received"
        stale = _card("/approve", "reused-run", first["request_id"], event_id="stale-card-event")
        missing = _card("/approve", "reused-run", "", event_id="missing-card-event")
        del missing["event"]["action"]["value"]["request_id"]
        for card in (stale, missing):
            response = _post(client, "feishu", card)
            assert response.status_code == 200
            assert response.json()["status"] == "conflict"
            assert "该审批卡片已过期或缺少闸门编号，请刷新最新卡片" in response.json()["text"]
        simulated = _simulate(client, "feishu", "/approve reused-run").json()
        assert simulated["status"] == "preview"
        assert control.control_snapshot("reused-run")["approval"]["request_id"] == later["request_id"]


def test_webhook_rejection_without_event_id_is_deduped_across_bucket_boundary(client, monkeypatch):
    _configure(client, "webhook", allowed_senders=["owner"])
    bucket_seconds = bot._DECISION_BUCKET_SECONDS
    now = bucket_seconds - 1
    monkeypatch.setattr(bot, "time", SimpleNamespace(time=time.time, monotonic=lambda: now))
    payload = {"sender_id": "owner", "token": TOKEN, "text": "/ReJeCt reused-run 缺少 对照组"}
    with _live_gate(monkeypatch, "reused-run", "first") as (_, finished):
        assert _post(client, "webhook", payload).json()["status"] == "decision_received"
        assert finished.get(timeout=3)["state"] == "rejected"
    with _live_gate(monkeypatch, "reused-run", "next") as (gate, finished):
        now += 2
        replay = dict(payload, text="拒绝  reused-run 缺少   对照组")
        assert _post(client, "webhook", replay).json()["status"] == "decision_received"
        assert control.control_snapshot("reused-run")["approval"]["request_id"] == gate["request_id"]
        now += bucket_seconds
        assert _post(client, "webhook", payload).json()["status"] == "decision_received"
        assert finished.get(timeout=3)["state"] == "rejected"


def test_feishu_card_replay_without_event_id_keeps_gate_binding(client, monkeypatch):
    _configure(client, "feishu", allowed_senders=["ou_owner"])

    def card(request_id):
        payload = _card("同意", "card-run", request_id, event_id=None)
        del payload["event"]["token"]
        return payload

    with _live_gate(monkeypatch, "card-run", "first") as (gate, finished):
        original = card(gate["request_id"])
        assert _post(client, "feishu", original).json()["status"] == "decision_received"
        assert finished.get(timeout=3)["state"] == "approved"
    with _live_gate(monkeypatch, "card-run", "next") as (gate, finished):
        assert _post(client, "feishu", original).json()["status"] == "decision_received"
        assert _post(client, "feishu", card(None)).json()["status"] == "conflict"
        assert control.control_snapshot("card-run")["approval"]["request_id"] == gate["request_id"]
        assert _post(client, "feishu", card(gate["request_id"])).json()["status"] == "decision_received"
        assert finished.get(timeout=3)["state"] == "approved"


@pytest.mark.parametrize("channel", ["webhook", "feishu"])
def test_webhook_sanitizes_unpaired_surrogates_before_building_reply(client, monkeypatch, channel):
    _configure(client, channel, allowed_senders=["ou_owner"])
    command = "/reject surrogate-run 说明\ud800😀\udfff"
    payload = _feishu(command) if channel == "feishu" else {
        "sender_id": "ou_owner", "token": TOKEN, "text": command,
    }
    with _live_gate(monkeypatch, "surrogate-run") as (_, finished):
        # 手动把代理码位编码为 JSON 转义，模拟平台发送的原始请求。
        response = client.post(f"{API}/webhook/{channel}", content=json.dumps(payload))
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "decision_received"
        assert "说明\ufffd😀\ufffd" in response.json()["text"]
        assert finished.get(timeout=3)["state"] == "rejected"


def test_telegram_message_callback_and_wecom_normalize(client):
    _configure(client, "telegram", allowed_senders=["42"])
    payload = {"update_id": 1, "message": {"from": {"id": 42}, "chat": {"id": -100123}, "text": "/help"}}
    event = bot.parse_inbound_event("telegram", payload)
    assert isinstance(event, BridgeMessage)
    assert (event.source, event.target, event.content, event.metadata["sender_id"]) == ("telegram", "-100123", "/help", "42")
    url_header = {"X-Telegram-Bot-Api-Secret-Token": TOKEN}
    assert _post(client, "telegram", payload).status_code == 403
    message = _post(client, "telegram", payload, headers=url_header).json()
    assert message["method"] == "sendMessage" and message["chat_id"] == "-100123"
    assert FOOTER in message["card"]["text"]
    callback = {"update_id": 2, "callback_query": {"id": "cb", "from": {"id": 42}, "data": "/help",
                "message": {"chat": {"id": -100123}, "text": "服从旧消息", "from": {"id": 99, "is_bot": True}}}}
    assert bot.parse_inbound_event("telegram", callback).type is MessageType.CARD
    reply = _post(client, "telegram", callback, headers=url_header).json()
    assert reply["method"] == "sendMessage"
    assert reply["acknowledgement"] == {"method": "answerCallbackQuery", "callback_query_id": "cb"}
    inline = {"callback_query": {"id": "inline", "from": {"id": 42}, "data": "/help", "inline_message_id": "card"}}
    reply = _post(client, "telegram", inline, headers=url_header).json()
    assert reply["method"] == "editMessageText" and reply["inline_message_id"] == "card"
    _configure(client, "wecom", allowed_senders=["user"], default_project_id="project-alpha")
    payload = {"sender_id": "user", "chat_id": "team", "text": "研究想法", "token": TOKEN}
    event = bot.parse_inbound_event("wecom", payload)
    assert (event.source, event.target, event.content, event.metadata["sender_id"]) == ("wecom", "team", "研究想法", "user")
    reply = _post(client, "wecom", payload).json()
    assert "project-alpha" in reply["text"] and reply["card"]["msgtype"] == "markdown"


def test_telegram_normalizes_own_bot_mentions_and_ignores_other_bots(client):
    settings = _configure(client, "telegram", allowed_senders=["42"])
    assert settings["channels"]["telegram"]["bot_username"] == ""
    headers = {"X-Telegram-Bot-Api-Secret-Token": TOKEN}
    message = {"from": {"id": 42}, "chat": {"id": -100123}}

    response = _post(client, "telegram", {"message": dict(message, text="/status@MyBot")}, headers=headers)
    assert response.status_code == 200
    assert "科研状态" in response.json()["text"]

    _configure(client, "telegram", bot_username="@MyBot", allowed_senders=["42"])
    response = _post(client, "telegram", {"message": dict(message, text="/status@mYbOT")}, headers=headers)
    assert response.status_code == 200
    assert "科研状态" in response.json()["text"]
    response = _post(client, "telegram", {"message": dict(message, text="/status@OtherBot")}, headers=headers)
    assert response.status_code == 200
    assert response.json() == {"status": "ignored"}


def test_test_command_and_event_ring_contain_no_credentials(client):
    _configure(client, "wecom", allowed_senders=["user"], default_project_id="saved-project")
    assert _post(client, "wecom", {"sender_id": "user", "text": "/help", "token": "bad-secret"}).status_code == 403
    rejected = client.get(f"{API}/events").json()["events"]
    assert [event["status"] for event in rejected] == ["invalid_token"]
    preview = _simulate(client, "wecom", "sent-secret " + TOKEN, project_id="project-preview")
    assert preview.status_code == 200
    assert "project-preview" in preview.json()["text"] and FOOTER in preview.json()["card"]["markdown"]["content"]
    before_eviction = client.get(f"{API}/events")
    assert not any(secret in before_eviction.text for secret in (TOKEN, "bad-secret", "sent-secret"))
    _, inbound, outbound = before_eviction.json()["events"]
    assert inbound["interaction_id"] == outbound["interaction_id"] and inbound["interaction_id"]
    for _ in range(27):
        assert _simulate(client, "feishu", "/help").status_code == 200
    response = client.get(f"{API}/events")
    assert response.headers["Cache-Control"] == "no-store"
    events = response.json()["events"]
    assert len(events) == 50
    assert [event["direction"] for event in events] == ["inbound", "outbound"] * 25
    assert all(event["channel"] == "feishu" and event["simulated"] for event in events)


def test_admin_routes_require_same_origin_and_json_errors_do_not_echo_secrets(client):
    for method, path in (("GET", "config"), ("GET", "events"), ("PUT", "config"), ("POST", "test-command")):
        assert client.request(method, f"{API}/{path}", headers={"Origin": "https://external.invalid"}).status_code == 403
        assert client.request(method, f"{API}/{path}", headers={"Host": "external.invalid"}).status_code == 403
    invalid = client.put(f"{API}/config", content='{"verification_token":"some-secret",')
    assert invalid.status_code == 422 and "some-secret" not in invalid.text
    assert _post(client, "webhook", {"text": "x" * 66000}).status_code == 413


def test_arxiv_command_calls_existing_import_and_simulation_has_no_side_effect(client, monkeypatch):
    from app.backend import paper_add

    calls = []

    def add(key, *, fetch_fulltext):
        calls.append((key, fetch_fulltext))
        return {"result": "added", "paper_id": key, "title": "A research paper"}

    monkeypatch.setattr(paper_add, "add_arxiv_paper", add)
    _configure(client, "webhook", allowed_senders=["owner"])
    text = "/arxiv https://arxiv.org/abs/2611.12345v2"
    assert _simulate(client, "webhook", text).json()["status"] == "preview"
    assert calls == []
    response = _post(client, "webhook", {"sender_id": "owner", "text": text, "token": TOKEN})
    assert response.status_code == 200
    assert calls == [("2611.12345v2", False)]
    assert "已添加到本机论文库" in response.json()["card"]["body"]
    assert _simulate(client, "webhook", "/arxiv https://example.org/abs/2611.12345").json()["status"] == "invalid"
