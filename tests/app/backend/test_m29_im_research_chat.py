"""M29 实时 IM 对话、桌面历史与分段回复的离线回归。"""
import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, im_bot_gateway as bot, personal_memory, session
from app.backend.generation_attempts import GenerationError, ModelGenerationFailed
from app.backend.research_projects import ProjectStore
from core.feishu_card_renderer import card_plain_text
from core.im_research_chat import run_im_research_turn, split_im_reply


TOKEN = "offline-test-token"
OWNER = "ou_owner"
ROOM = "oc_research"
QUESTION = "帮我总结本地论文库里 TrackCast 的核心方法"
SOURCES = [
    {"n": 1, "paper_id": "trackcast", "title": "TrackCast", "snippet": "论文原文片段", "section": "Method"},
    {"n": 2, "paper_id": "trackcast", "title": "TrackCast", "snippet": "原文的第二段"},
]


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(session, "_store", session.SessionStore(tmp_path / "sessions"))
    monkeypatch.setattr(bot, "runtime_footer", lambda: "ResearchAssistant · OfflineModel")
    monkeypatch.setattr(chat, "resolve_web_search", lambda flag: False)
    monkeypatch.setattr(personal_memory, "personal_context", lambda: ("个人记忆测试快照\n", {"state": "used"}))
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda query, **kwargs: (SOURCES, {"state": "ok"}))

    def reject_network(*args, **kwargs):
        pytest.fail("离线测试必须使用注入的模型")

    monkeypatch.setattr(chat, "build_governed_llm_client", reject_network)
    return session.get_store()


def _reply(text="**核心方法**见论文片段 [1]。", **extra):
    return {"status": "ok", "title": "科研助手", "reply": text,
            "sources_count": 1, "tools_used": ["检索本地论文库"], **extra}


def _gateway(runner=None, *, project_id=""):
    gateway = bot.IMBotGateway(chat_runner=runner)
    gateway.update_config({
        "feishu": {"enabled": True, "allowed_senders": [OWNER], "verification_token": TOKEN,
                   "default_project_id": project_id},
        "telegram": {"enabled": True, "allowed_senders": ["42"], "bot_username": "ResearchBot"},
        "wecom": {"enabled": True, "allowed_senders": [OWNER], "bridge_token": TOKEN,
                  "default_project_id": "project-alpha"},
    })
    return gateway


def _feishu(text, *, sender=OWNER, mention=False, target=ROOM):
    message = {"chat_id": target, "message_type": "text", "content": json.dumps({"text": text})}
    if mention:
        message["mentions"] = [{"key": "@_user_1"}]
    return {"header": {"event_type": "im.message.receive_v1", "token": TOKEN},
            "event": {"sender": {"sender_id": {"open_id": sender}}, "message": message}}


def _card(delivery):
    return json.loads(delivery["content"])


async def _run_feishu(manager, run, events, ready):
    class Client:
        def __init__(self, *_args, event_handler, **_kwargs):
            self.handler = event_handler

        async def _connect(self):
            asyncio.create_task(self._receive_message_loop())

        async def _receive_message_loop(self):
            for event in events:
                assert self.handler._do_without_validation(json.dumps(event)) is None
            await ready()

        async def _ping_loop(self):
            await asyncio.Event().wait()

        async def _disconnect(self):
            pass

    async def discover(url, **kwargs):
        assert url.endswith("/callback/ws/endpoint")
        return {"code": 0, "data": {"URL": "wss://offline.invalid"}}

    manager._http_fn = discover
    sdk = SimpleNamespace(ws=SimpleNamespace(Client=Client), LogLevel=SimpleNamespace(CRITICAL=50))
    await asyncio.wait_for(
        manager._until_stopped(run.stop, manager._feishu_session(run, sdk, SimpleNamespace())), 3)


def test_feishu_websocket_research_is_async_and_serial_per_chat(offline, monkeypatch):
    seen = []
    gate = threading.Event()

    def stream(messages, **kwargs):
        seen.append([(m["role"], m["content"]) for m in messages])
        assert gate.wait(2), "模型等待期间，WebSocket 应继续投递状态回复"
        yield {"text": "**方法**见 [1]。"}

    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    gateway = _gateway()
    manager = bot.IMConnectorManager(gateway)
    run = bot._ConnectorRun(credentials=("app-id", "app-secret"))
    delivered = []

    async def exercise():
        complete = asyncio.Event()

        async def send(_run, delivery):
            card = _card(delivery)
            assert card["schema"] == "2.0" and "header" not in card
            elements = card["body"]["elements"]
            titled = elements[0].get("text_size") == "heading-4"
            title = elements[0]["content"].strip("*") if titled else "科研助手"
            content = card_plain_text({"elements": elements[int(titled):-2]})
            delivered.append((delivery["receive_id"], title, content))
            if title == "科研状态":
                gate.set()
            if len(delivered) == 5:
                complete.set()

        monkeypatch.setattr(manager, "_feishu_reply", send)
        await _run_feishu(manager, run, [
            _feishu(QUESTION, sender="ou_unlisted"),
            _feishu(QUESTION),
            _feishu("@_user_1 帮我查一下这篇论文", mention=True),
            _feishu("新对话"),
            _feishu("换一篇论文"),
            _feishu("/status"),
        ], complete.wait)
        assert complete.is_set()

    asyncio.run(exercise())
    assert delivered == [
        (ROOM, "科研状态", delivered[0][2]),
        (ROOM, "科研助手", "**方法**见 [1]。"),
        (ROOM, "科研助手", "**方法**见 [1]。"),
        (ROOM, "科研助手", "已开启新的科研对话上下文，之前的历史记录已保存在桌面端「对话历史」中。"),
        (ROOM, "科研助手", "**方法**见 [1]。"),
    ]
    assert seen == [
        [("user", QUESTION)],
        [("user", QUESTION), ("assistant", "**方法**见 [1]。"), ("user", "帮我查一下这篇论文")],
        [("user", "换一篇论文")],
    ]
    assert any(event["status"] == "sender_denied" for event in gateway.events())
    assert run.messages_handled == 5


def test_desktop_history_project_context_trace_and_reset(offline, monkeypatch, tmp_path):
    project = ProjectStore().create({"request_id": "a" * 32, "title": "视觉方法复现", "objective": "核查窗口设置"})
    queries = []
    observed = []

    def search(query, **options):
        queries.append((query, options))
        return SOURCES, {"state": "ok"}

    def stream(messages, **kwargs):
        observed.append(kwargs)
        yield {"thinking": "核对引文"}
        for i, ok in enumerate((True, False)):
            event = {"call_id": str(i), "tool": "search_local_papers", "label": "检索本地论文库",
                     "arguments_preview": "TrackCast"}
            yield {"tool_event": {"phase": "start", **event}}
            yield {"tool_event": {"phase": "end", **event, "ok": ok, "summary": "工具摘要", "duration_ms": 2}}
        yield {"text": "结论见 [1]。"}

    def web(flag):
        assert flag is None
        return True

    monkeypatch.setattr(chat, "retrieve_sources_detailed", search)
    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    monkeypatch.setattr(chat, "resolve_web_search", web)
    options = dict(channel="feishu", chat_id=ROOM, sender_id=OWNER, project_id=project["id"])
    first = run_im_research_turn(QUESTION, **options)
    followup = "把刚才那段总结改得更学术"
    second = run_im_research_turn(followup, **options)
    assert first["status"] == second["status"] == "ok"
    assert first["tools_used"] == ["检索本地论文库"] and first["sources_count"] == 1
    sid = first["session_id"]
    assert sid == second["session_id"]
    assert queries == [(QUESTION, {}), (f"{QUESTION} {followup}", {"current_request": followup})]
    for call in observed:
        assert call["enable_tools"] is True
        assert call["tool_context"]["allow_coding_delegate"] is False
        assert call["tool_context"]["allow_write"] is True
        assert {key: call["tool_context"][key] for key in ("im_channel", "im_chat_id", "im_sender_id")} == {
            "im_channel": "feishu", "im_chat_id": ROOM, "im_sender_id": OWNER,
        }
        assert call["tool_context"]["web_search_enabled"] is True
        assert call["project_id"] == project["id"]
        assert all(block in call["context_text"] for block in ("视觉方法复现", "个人记忆测试快照", "论文原文片段"))
    assert offline.load(sid)["title"] == "飞书科研对话"
    app = FastAPI()
    session.register_session_routes(app)
    response = TestClient(app).get(f"/api/chat/sessions/{sid}")
    assert response.status_code == 200
    history = response.json()["session"]["messages"]
    assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]
    assert history[3]["sources"] == SOURCES and history[3]["thinking"] == "核对引文"
    assert [(t["tool"], t["ok"]) for t in history[3]["tool_trace"]] == [
        ("search_local_papers", True), ("search_local_papers", False),
    ]

    gateway = _gateway(project_id=project["id"])
    mapping_path = tmp_path / "im_bot_sessions.json"
    for command in ("/new", "/reset", "新对话"):
        preview = gateway.dispatch_command(OWNER, command, channel="feishu", simulate=True)
        assert "离线模拟 · 将清空当前会话上下文并新建科研对话。" in preview["text"]
        before = json.loads(mapping_path.read_text())[f"feishu:{ROOM}"]["session_id"]
        result = gateway.handle_polled_update("feishu", _feishu(command))
        assert "已开启新的科研对话上下文" in result["text"]
        mapping = json.loads(mapping_path.read_text())[f"feishu:{ROOM}"]
        assert mapping["session_id"] != before and mapping["updated_at"]
        assert offline.load(mapping["session_id"])["messages"] == []
    new = run_im_research_turn("新主题", **options)
    assert new["session_id"] == mapping["session_id"]
    assert len(offline.load(new["session_id"])["messages"]) == 2
    assert offline.load(sid)["messages"] == history
    assert offline.delete(new["session_id"])
    assert run_im_research_turn("会话删除后的问题", **options)["session_id"] != new["session_id"]


def test_real_ask_and_simulated_ask_keep_webhook_routing(offline):
    calls = []

    def runner(question, **kwargs):
        calls.append((question, kwargs))
        return _reply()

    gateway = _gateway(runner)
    preview = gateway.dispatch_command(OWNER, f"/ask {QUESTION}", channel="wecom",
                                       project_id="project-preview", simulate=True)
    assert "离线模拟" in preview["text"] and "project-preview" in preview["text"]
    payload = {"sender_id": OWNER, "chat_id": ROOM, "text": QUESTION}
    plain = gateway.webhook("wecom", payload, TOKEN, None)
    assert "project-alpha" in plain["text"] and plain["card"]["msgtype"] == "markdown"
    assert not calls
    live = gateway.webhook("wecom", dict(payload, text=f"/ask {QUESTION}"), TOKEN, None)
    assert "核心方法" in live["text"]
    assert calls == [(QUESTION, {"channel": "wecom", "chat_id": ROOM, "sender_id": OWNER,
                                "project_id": "project-alpha", "cancel_event": None})]


def test_real_harness_executes_read_only_tool_and_saves_its_trace(offline, monkeypatch):
    class OfflineModel:
        supports_tool_loop = True
        supports_stream_control = True
        model = "offline"

        def iter_turn_with_tools(self, _system, messages, tools, **options):
            names = {tool["function"]["name"] for tool in tools}
            assert "get_research_context" in names
            assert "delegate_coding_agent" not in names
            if len(messages) == 1:
                yield {"done": True, "stop_reason": "tool_calls", "tool_calls": [
                    {"name": "get_research_context", "id": "context", "arguments": {}},
                ]}
            else:
                assert messages[-1]["role"] == "tool"
                assert json.loads(messages[-1]["content"])["personal_memory"]["state"] == "used"
                yield {"text": "已读取科研上下文。", "thinking": "核对上下文", "done": True, "stop_reason": "stop"}

    monkeypatch.setenv("RA_RESEARCH_HARNESS", "1")
    monkeypatch.setattr(chat, "build_governed_llm_client", lambda **kwargs: (OfflineModel(), ""))
    monkeypatch.setattr(chat, "_record_llm_call", lambda *args, **kwargs: None)
    result = run_im_research_turn(QUESTION, channel="feishu", chat_id=ROOM, sender_id=OWNER)
    assert result["reply"] == "已读取科研上下文。"
    assert result["tools_used"] == ["读取课题与论文库概况"]
    trace = offline.load(result["session_id"])["messages"][-1]["tool_trace"]
    assert [(t["tool"], t["ok"]) for t in trace] == [("get_research_context", True)]


def test_quick_commands_remain_outside_research_routing(offline, monkeypatch):
    calls = []
    gateway = _gateway(lambda question, **_: calls.append(question))
    monkeypatch.setattr(gateway, "_gpu_status", lambda *_: ("ok", "GPU 快速结果"))
    monkeypatch.setattr(gateway, "_decide", lambda *_: ("decision_received", "审批快速结果"))
    monkeypatch.setattr(gateway, "_superagent", lambda *_: ("ok", "总控快速结果"))
    monkeypatch.setattr(bot, "_arxiv", lambda *_: ("ok", "论文快速结果"))
    monkeypatch.setattr(bot, "_metrics", lambda *_: "指标快速结果")
    monkeypatch.setattr(bot, "_scoop", lambda *_: "碰撞快速结果")
    for command, fragment in {
        "/unknown_xyz": "可用命令", "/gpu": "GPU 快速结果", "/arxiv 1234.5678": "论文快速结果",
        "/status": "科研状态", "/approve example": "审批快速结果", "/metrics 指标": "指标快速结果",
        "/scoop 想法": "碰撞快速结果", "/sa 目标": "总控快速结果", "/ask": "用法 /ask", "帮助": "/new",
    }.items():
        payload = _feishu(command)
        assert not bot._is_research_chat_message("feishu", payload)
        assert fragment in gateway.handle_polled_update("feishu", payload)["text"]
    for alias in ("帮助", "状态", "同意", "批准", "拒绝", "指标", "撞车", "添加论文", "总控", "显卡", "卡态", "新对话"):
        assert not bot._is_research_chat_message("feishu", _feishu(alias + " 参数"))
    assert not calls


def test_long_feishu_reply_preserves_markdown_and_delivery_order(offline, monkeypatch):
    first = "# 核心方法\n\n" + ("**方法说明**与 `TrackCast` 模块。[原文](https://example.invalid/p(a))。\n" * 51)
    second = "## 实验\n\n" + ("- 实验使用独立对照，报告均值和方差。<at id=all>\n" * 78)
    body = first + "\n" + second
    assert 5500 < len(body) < 5600
    gateway = _gateway(lambda *_args, **_kwargs: _reply(body))
    manager = bot.IMConnectorManager(gateway)
    run = bot._ConnectorRun(credentials=("app-id", "app-secret"))
    received = []

    async def exercise():
        complete = asyncio.Event()

        async def send(_run, delivery):
            received.append(_card(delivery))
            if len(received) == 2:
                complete.set()

        monkeypatch.setattr(manager, "_feishu_reply", send)
        await _run_feishu(manager, run, [_feishu(QUESTION)], complete.wait)
        assert complete.is_set()

    asyncio.run(exercise())
    assert [c["config"]["summary"]["content"] for c in received] == ["科研助手 (1/2)", "科研助手 (2/2)"]
    assert all(c["schema"] == "2.0" and "header" not in c for c in received)
    first_elements, second_elements = (c["body"]["elements"] for c in received)
    assert first_elements[0]["content"] == "<font color='grey'>第 1 / 2 部分</font>"
    assert second_elements[0]["content"] == "<font color='grey'>第 2 / 2 部分</font>"
    assert first_elements[1]["content"] == "**核心方法**"
    assert first_elements[2]["content"] == "<br>".join(first.splitlines()[2:])
    assert second_elements[1]["content"] == "**实验**"
    assert 1 < len(second_elements[2:-2]) <= 35
    actual = "\n\n".join(element["content"] for element in second_elements[2:-2]).split("\n\n")
    assert actual == [
        line.replace("- ", "• ", 1).replace("<at id=all>", "&lt;at id=all&gt;")
        for line in second.splitlines()[2:]
    ]
    assert all("本地论文 1 篇 · 工具：检索本地论文库" in c["body"]["elements"][-1]["content"]
               for c in received)


def test_split_at_sentence_and_keep_links_intact():
    link = "[英文. 标题](https://example.invalid/(paper).pdf)"
    sentence = f"这是一句话。资料见 {link}，内容完整。"
    assert split_im_reply(f"短句。{sentence}", limit=len(sentence)) == [
        "短句。这是一句话。", f"资料见 {link}，内容完整。",
    ]
    assert split_im_reply("段落一。\n\n第二行。\n末行。", limit=10) == ["段落一。", "第二行。\n末行。"]
    linked_sentence = f"资料见 {link}，内容完整。"
    assert split_im_reply(sentence, limit=len(linked_sentence)) == ["这是一句话。", linked_sentence]
    many = split_im_reply("\n\n".join(f"段落{n}。" * 8 for n in range(15)), limit=90)
    assert len(many) == 6 and all(len(part) <= 90 for part in many)
    assert "完整回答见桌面对话历史" in many[-1] and "段落10" in many[-1]
    safe = bot.build_chat_deliveries(
        "feishu", ROOM, "科研助手",
        "| 指令 | 用途 |\n|---|---|\n| `/ask <问题>` | 提问 |\n\n> 引用\n\n**研究方法** [说明](javascript:alert(1)) <at id=all>",
        "ok",
    )[0]
    card = _card(safe["delivery"])
    assert card["schema"] == "2.0" and "header" not in card
    md = card_plain_text(card)
    assert [e["content"] for e in card["body"]["elements"][:3]] == [
        "• `/ask <问题>` — 提问",
        "> 引用",
        "**研究方法** 说明 &lt;at id=all&gt;",
    ]
    assert "|---|" not in md and "javascript:" not in md and "<at id=all>" not in md


def test_connector_stop_cancels_inflight_and_queued_turns(offline, monkeypatch):
    entered = threading.Event()
    cancelled = threading.Event()
    calls = []

    def runner(question, *, cancel_event, **kwargs):
        calls.append(question)
        entered.set()
        if cancel_event.wait(2):
            cancelled.set()
        return {"status": "cancelled", "reply": "已停止"}

    manager = bot.IMConnectorManager(_gateway(runner))
    run = bot._ConnectorRun(credentials=("app-id", "app-secret"))
    sent = []

    async def exercise():
        async def send(_run, delivery):
            sent.append(delivery)

        async def stop():
            assert await asyncio.to_thread(entered.wait, 2)
            run.stop.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(manager, "_feishu_reply", send)
        await _run_feishu(manager, run, [_feishu(QUESTION), _feishu("排队中的问题")], stop)
        assert await asyncio.to_thread(cancelled.wait, 1)

    asyncio.run(exercise())
    assert calls == [QUESTION] and not sent


def test_deadline_returns_before_blocked_model_and_discards_late_output(offline, monkeypatch):
    entered, release, exited = threading.Event(), threading.Event(), threading.Event()
    controls = []

    def stream(_messages, *, stream_control, **kwargs):
        controls.append(stream_control)
        entered.set()
        try:
            release.wait(2)
            yield {"text": "迟到的输出"}
        finally:
            exited.set()

    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    before = time.monotonic()
    try:
        result = run_im_research_turn(QUESTION, channel="feishu", chat_id=ROOM, sender_id=OWNER, timeout=0.25)
        assert entered.is_set() and time.monotonic() - before < 1.5
        assert result["status"] == "error" and "超时" in result["reply"]
        assert controls[0].stopped.is_set()
    finally:
        release.set()
    assert exited.wait(1)
    messages = offline.load(result["session_id"])["messages"]
    assert len(messages) == 2 and messages[1]["generation_error"]["code"] == "timeout"
    assert "迟到" not in messages[1]["content"]


def test_cancel_event_stops_model_and_records_cancelled_turn(offline, monkeypatch):
    cancel_event = threading.Event()
    closed = threading.Event()

    def stream(_messages, *, stream_control, **kwargs):
        cancel_event.set()
        assert stream_control.stopped.wait(1)
        closed.set()
        yield {"text": "取消后的模型片段"}

    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    result = run_im_research_turn(QUESTION, channel="feishu", chat_id=ROOM, sender_id=OWNER,
                                  cancel_event=cancel_event, timeout=2)
    assert result["status"] == "cancelled" and closed.wait(1)
    messages = offline.load(result["session_id"])["messages"]
    assert messages[1]["generation_status"] == "stopped"
    assert messages[1]["content"] == result["reply"]


def test_retrieval_failure_degrades_to_model_without_sources(offline, monkeypatch):
    def search(*args, **kwargs):
        raise OSError("database unavailable")

    def stream(_messages, **kwargs):
        yield {"text": "可讨论通用方法。"}

    monkeypatch.setattr(chat, "retrieve_sources_detailed", search)
    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    result = run_im_research_turn(QUESTION, channel="feishu", chat_id=ROOM, sender_id=OWNER)
    assert result["status"] == "ok" and result["sources_count"] == 0
    assert offline.load(result["session_id"])["messages"][1]["local_search"]["state"] == chat.RETR_ERROR


@pytest.mark.parametrize("error,hint", [
    (ModelGenerationFailed(GenerationError("secret-placeholder", "unconfigured")), "未配置可用模型"),
    (RuntimeError("internal secret-placeholder stack"), "未能完成回答"),
])
def test_model_errors_are_safe_and_persisted(offline, monkeypatch, error, hint):
    def stream(*args, **kwargs):
        raise error
        yield

    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    result = run_im_research_turn(QUESTION, channel="telegram", chat_id="", sender_id="42")
    assert result["status"] == "error" and hint in result["reply"]
    history = offline.load(result["session_id"])["messages"]
    assert history[-1]["generation_status"] == "failed"
    assert "secret-placeholder" not in str(result) + str(history)


def test_telegram_polling_research_can_send_multiple_messages(offline, monkeypatch):
    calls = []
    text = "## 方法\n" + "内容完整。\n" * 500 + "\n## 实验\n" + "结果完整。\n" * 500

    def runner(question, **kwargs):
        calls.append((question, kwargs["chat_id"]))
        return _reply(text)

    manager = bot.IMConnectorManager(_gateway(runner))
    run = bot._ConnectorRun(credentials=(TOKEN,))
    sent, offsets = [], []

    async def api(_endpoint, method, *, query=None, payload=None):
        if method == "getUpdates":
            offsets.append(query["offset"])
            if query["offset"] == 0:
                return [{"update_id": seq, "message": {"from": {"id": 42}, "chat": {"id": -100}, "text": body}}
                        for seq, body in enumerate(("总结这篇论文", "/ask@OtherBot 不能触发模型"), start=1)]
            await asyncio.Event().wait()
        assert method == "sendMessage"
        sent.append(payload)
        if len(sent) == 2:
            run.stop.set()

    monkeypatch.setattr(manager, "_telegram_api", api)

    async def exercise():
        await asyncio.wait_for(manager._until_stopped(run.stop, manager._telegram_loop(run)), 3)

    asyncio.run(exercise())
    assert offsets == [0, 3]
    assert calls == [("总结这篇论文", "-100")]
    assert [p["text"].splitlines()[0] for p in sent] == ["科研助手 (1/2)", "科研助手 (2/2)"]
    assert all(p["chat_id"] == "-100" and len(p["text"]) <= 4096 for p in sent)


def test_lifespan_auto_starts_enabled_feishu_and_reports_websocket_readiness(offline, monkeypatch):
    gateway = bot.IMBotGateway()
    saved = gateway.update_config({"channels": {"feishu": {
        "enabled": True, "app_id": "cli_auto_test", "app_secret": "sec_auto_test",
        "allowed_senders": [OWNER],
    }}})
    assert saved["readiness"]["feishu"] == {"ready": True, "missing": []}

    started = []

    def fake_start(self, channel):
        started.append(channel)
        return {"state": "running", "active": True}

    monkeypatch.setattr(bot.IMConnectorManager, "start", fake_start)
    app = FastAPI()
    bot.register_im_bot_routes(app)
    with TestClient(app):
        assert started == ["feishu"]


def test_im_turn_includes_real_slash_commands_in_context(offline, monkeypatch):
    seen = []

    def stream(messages, **kwargs):
        seen.append(kwargs["context_text"])
        yield {"text": "可用指令包括 /help、/gpu 和 /new。"}

    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    result = run_im_research_turn("请问你有哪些可以直接在对话中使用的指令呢？",
                                  channel="feishu", chat_id=ROOM, sender_id=OWNER)
    assert result["status"] == "ok"
    assert seen and all(cmd in seen[0] for cmd in ("/ask", "/new", "/help", "/status", "/gpu", "/sa", "/arxiv"))
