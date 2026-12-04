"""飞书实时卡片与 IM 停止指令的离线回归。"""
import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from app.backend import chat, im_bot_gateway as bot
from core.feishu_card_renderer import card_plain_text
from core.im_research_chat import run_im_research_turn
from tests.app.backend.test_m29_im_research_chat import (
    OWNER, QUESTION, ROOM, _feishu, _gateway, _reply, offline,
)


def _message(text, message_id, **kwargs):
    payload = _feishu(text, **kwargs)
    payload["event"]["message"]["message_id"] = message_id
    return payload


def _tool(label):
    return {"tool_event": {"phase": "start", "call_id": label, "tool": "lookup", "label": label}}


class FeishuAPI:
    def __init__(self, *, fail_final=False, no_message_id=False):
        self.calls = []
        self.fail_final = fail_final
        self.no_message_id = no_message_id
        self.tool_started = threading.Event()
        self.finish_tool_patch = asyncio.Event()
        self.block_tool_patch = False
        self.delivered = asyncio.Event()

    async def __call__(self, url, *, method, payload, timeout, headers=None):
        if url.endswith("/callback/ws/endpoint"):
            return {"code": 0, "data": {"URL": "wss://offline.invalid"}}
        if url.endswith("/tenant_access_token/internal"):
            return {"code": 0, "tenant_access_token": "offline"}
        assert headers == {"Authorization": "Bearer offline"}
        assert "/open-apis/im/v1/messages" in url
        card = json.loads(payload["content"])
        assert card["schema"] == "2.0" and "header" not in card
        body = card_plain_text(card)
        self.calls.append((method, url, body, card))
        if method == "PATCH":
            assert url.endswith("/open-apis/im/v1/messages/om_placeholder_1")
            assert set(payload) == {"content"}
            if "正在调用工具" in body:
                self.tool_started.set()
                if self.block_tool_patch:
                    await self.finish_tool_patch.wait()
            if self.fail_final and "最终回答" in body:
                return {"code": 1}
        if "已停止本轮回答。" in body:
            self.delivered.set()
        return {"code": 0} if self.no_message_id else {"code": 0, "data": {"message_id": "om_placeholder_1"}}


@pytest.mark.usefixtures("offline")
def test_feishu_tool_progress_finishes_before_final_patch(monkeypatch):
    assert bot._FEISHU_PROGRESS_INTERVAL == 1.5
    monkeypatch.setattr(bot, "_FEISHU_PROGRESS_INTERVAL", 0.03)

    async def exercise():
        api = FeishuAPI()
        api.block_tool_patch = True
        model_finished = threading.Event()

        def stream(*args, **kwargs):
            yield _tool("检索相关文献")
            assert api.tool_started.wait(1)
            yield _tool("中间状态")
            yield _tool("最新状态")
            yield {"text": "最终回答。"}
            model_finished.set()

        monkeypatch.setattr(chat, "iter_reply_deltas", stream)
        manager = bot.IMConnectorManager(_gateway(), http_fn=api)
        run = bot._ConnectorRun(credentials=("app-id", "app-secret"))
        turn = asyncio.create_task(manager._process_feishu_message(
            run, _message(QUESTION, "om_question"), threading.Event()))
        try:
            assert await asyncio.to_thread(model_finished.wait, 1)
            await asyncio.sleep(0.06)
            assert not turn.done()
            assert not any("最终回答" in body for _, _, body, _ in api.calls)
            assert sum("正在调用工具" in body for _, _, body, _ in api.calls) == 1
        finally:
            api.finish_tool_patch.set()
        assert await asyncio.wait_for(turn, 1)
        assert api.calls[0][0] == "POST" and "正在思考" in api.calls[0][2]
        assert sum(method == "POST" for method, *_ in api.calls) == 1
        assert api.calls[-1][0] == "PATCH" and "最终回答" in api.calls[-1][2]

    asyncio.run(exercise())


def test_progress_throttles_deduplicates_and_merges_latest(monkeypatch):
    interval = 0.04
    monkeypatch.setattr(bot, "_FEISHU_PROGRESS_INTERVAL", interval)

    async def exercise():
        calls = []
        started = asyncio.Event()
        release = asyncio.Event()
        latest = asyncio.Event()
        loop = asyncio.get_running_loop()
        ended = 0

        async def patch(text):
            nonlocal ended
            calls.append((text, loop.time()))
            if text == "工具一":
                started.set()
                await release.wait()
                ended = loop.time()
            else:
                latest.set()

        progress = bot._FeishuProgress(patch, lambda: False)
        progress.report({"text": "工具一"})
        await asyncio.wait_for(started.wait(), 1)
        progress.report({"text": "工具二"})
        progress.report({"text": "工具三"})
        await asyncio.sleep(interval * 1.5)
        assert [text for text, _ in calls] == ["工具一"]
        release.set()
        await asyncio.wait_for(latest.wait(), 1)
        assert [text for text, _ in calls] == ["工具一", "工具三"]
        assert calls[-1][1] - ended >= interval - 0.005
        progress.report({"text": "工具三"})
        await asyncio.sleep(interval * 1.5)
        await progress.finish()
        assert len(calls) == 2

    asyncio.run(exercise())


@pytest.mark.usefixtures("offline")
@pytest.mark.parametrize(
    "long, fail_final, no_message_id, methods", [
        (True, False, False, ["POST", "PATCH", "POST"]),
        (False, True, False, ["POST", "PATCH", "POST"]),
        (False, False, True, ["POST", "POST"]),
    ],
)
def test_final_card_delivery(long, fail_final, no_message_id, methods):
    async def exercise():
        api = FeishuAPI(fail_final=fail_final, no_message_id=no_message_id)
        body = "最终回答。"
        if long:
            body = body * 500 + "\n\n" + "第二部分研究结果。" * 150
        manager = bot.IMConnectorManager(_gateway(lambda *args, **kwargs: _reply(body)), http_fn=api)
        run = bot._ConnectorRun(credentials=("app-id", "app-secret"))
        assert await manager._process_feishu_message(run, _message(QUESTION, "om_question"), threading.Event())
        assert [method for method, *_ in api.calls] == methods
        assert "最终回答" in api.calls[1][2]
        if long:
            assert "第二部分研究结果" in api.calls[2][2]
        elif fail_final:
            assert api.calls[1][3] == api.calls[2][3]
        else:
            assert "最终回答" in api.calls[-1][2]

    asyncio.run(exercise())


@pytest.mark.usefixtures("offline")
@pytest.mark.parametrize("command, no_message_id", [("/stop", False), ("停止", True)])
def test_feishu_stop_bypasses_chat_lock_and_marks_question_handled(command, no_message_id):
    entered = threading.Event()
    cancelled = threading.Event()

    def runner(question, *, cancel_event, **kwargs):
        entered.set()
        if cancel_event.wait(1):
            cancelled.set()
        return {"status": "cancelled", "reply": "模型已停止"}

    async def exercise():
        api = FeishuAPI(no_message_id=no_message_id)
        manager = bot.IMConnectorManager(_gateway(runner), http_fn=api)
        run = bot._ConnectorRun(credentials=("app-id", "app-secret"))

        class Client:
            def __init__(self, *args, event_handler, **kwargs):
                self.handler = event_handler

            async def _connect(self):
                asyncio.create_task(self._receive_message_loop())

            async def _receive_message_loop(self):
                def send(payload):
                    assert self.handler._do_without_validation(json.dumps(payload)) is None

                send(_message(QUESTION, "om_question"))
                assert await asyncio.to_thread(entered.wait, 1)
                send(_message(command, "om_denied", sender="ou_unlisted"))
                assert not run.active_turns[("feishu", ROOM)].is_set()
                assert not cancelled.is_set()
                send(_message(command, "om_stop", sender=OWNER))
                assert run.active_turns[("feishu", ROOM)].is_set()
                await asyncio.Future()

            async def _ping_loop(self):
                await asyncio.Future()

            async def _disconnect(self):
                pass

        sdk = SimpleNamespace(ws=SimpleNamespace(Client=Client), LogLevel=SimpleNamespace(CRITICAL=50))
        session_task = asyncio.create_task(manager._feishu_session(run, sdk, SimpleNamespace()))
        try:
            await asyncio.wait_for(api.delivered.wait(), 0.7)
            assert cancelled.is_set()
            expected_method = "POST" if no_message_id else "PATCH"
            assert any(method == expected_method and "已停止本轮回答。" in body for method, _, body, _ in api.calls)
            assert sum("已发送停止指令" in body for _, _, body, _ in api.calls) == 1
            assert "om_question" in manager._catchup_store.get_chat_state(ROOM)["processed_ids"]
            assert not run.active_turns
        finally:
            session_task.cancel()
            await asyncio.gather(session_task, return_exceptions=True)

    asyncio.run(exercise())


@pytest.mark.usefixtures("offline")
def test_telegram_stop_in_polling_loop():
    entered = threading.Event()

    def runner(question, *, cancel_event, **kwargs):
        entered.set()
        assert cancel_event.wait(1)
        return {"status": "cancelled", "reply": "模型已停止"}

    def message(update_id, text, *, sender=42):
        return {"update_id": update_id, "message": {"from": {"id": sender}, "chat": {"id": -10}, "text": text}}

    async def exercise():
        run = bot._ConnectorRun()
        replies = []
        delivered = asyncio.Event()

        async def http(url, *, method, payload, timeout, headers=None):
            if url.endswith("/sendMessage"):
                replies.append(payload["text"])
                if "已停止本轮回答。" in payload["text"]:
                    delivered.set()
                return {"ok": True}
            if run.next_offset == 0:
                return {"ok": True, "result": [message(1, QUESTION)]}
            if run.next_offset == 2:
                assert await asyncio.to_thread(entered.wait, 1)
                return {"ok": True, "result": [message(2, "/stop", sender=666), message(3, "/stop@OtherBot")]}
            if run.next_offset == 4:
                assert not run.active_turns[("telegram", "-10")].is_set()
                return {"ok": True, "result": [message(4, "/stop@ResearchBot")]}
            await asyncio.Future()

        manager = bot.IMConnectorManager(_gateway(runner), http_fn=http)
        poll = asyncio.create_task(manager._telegram_poll(run, "https://offline.invalid", threading.Event(), set()))
        try:
            await asyncio.wait_for(delivered.wait(), 0.7)
            assert len(replies) == 2 and any("已发送停止指令" in text for text in replies)
            assert run.next_offset == 5
        finally:
            poll.cancel()
            await asyncio.gather(poll, return_exceptions=True)

    asyncio.run(exercise())


@pytest.mark.usefixtures("offline")
def test_stop_alias_with_argument_is_a_research_question_and_idle_stop_has_receipt():
    question = "停止 梯度裁剪会不会影响收敛"
    seen = []
    gateway = _gateway(lambda text, **kwargs: seen.append(text) or _reply())
    payload = _message(question, "om_question")
    assert bot._is_research_chat_message("feishu", payload)
    assert not bot._is_stop_command("feishu", payload)
    assert gateway.handle_polled_update("feishu", payload)["status"] == "ok"
    assert seen == [question]
    manager = bot.IMConnectorManager(gateway)
    for command in ("/stop", "/stop 参数", "停止", "停止回答", "中断"):
        payload = _message(command, "om_stop")
        assert bot._is_stop_command("feishu", payload)
        assert "当前没有正在进行的回答。" in manager._cancel_active_turn("feishu", bot._ConnectorRun(), payload)["text"]
    assert "当前没有正在进行的回答。" in gateway.dispatch_command(
        OWNER, "/stop", channel="feishu", simulate=True)["text"]


@pytest.mark.usefixtures("offline")
def test_core_reports_all_stages_and_ignores_callback_errors(monkeypatch):
    def stream(*args, provenance, **kwargs):
        provenance.start(SimpleNamespace(_runtime_provider="first"))
        yield {"thinking": "思考"}
        yield _tool("查论文")
        provenance.start(SimpleNamespace(_runtime_provider="relay"))
        provenance.start(SimpleNamespace(_runtime_provider="relay"))
        yield {"text": "最终"}
        yield {"text": "回答。"}

    events = []

    def report(event):
        events.append(event)
        if event["stage"] == "tool":
            raise RuntimeError("进度调用方失败")

    monkeypatch.setattr(chat, "iter_reply_deltas", stream)
    result = run_im_research_turn(QUESTION, channel="feishu", chat_id=ROOM, sender_id=OWNER, on_progress=report)
    assert result["reply"] == "最终回答。"
    assert [event["stage"] for event in events] == ["retrieving", "thinking", "tool", "relay", "generating"]
    assert events[2]["tool"] == "lookup" and events[2]["label"] == "查论文"
    assert events[3]["from_provider"] == "first" and events[3]["to_provider"] == "relay"
