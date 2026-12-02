"""流式思考事件、完成事件和历史会话的契约。"""
from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from threading import Event

import pytest

from app.backend import chat
from app.backend.session import SessionStore


@pytest.fixture
def session(monkeypatch, tmp_path):
    store = SessionStore(tmp_path / "sessions")
    session_id = store.create()["id"]
    monkeypatch.setattr(chat, "get_store", lambda: store)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *_, **__: ([], {"state": chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat, "build_skill_catalog_prompt", lambda: "")
    monkeypatch.setattr(chat, "generate_reply_full", lambda *_, **__: pytest.fail("已有流式思考，不应重发请求"))
    return store, session_id


def decode(frame):
    return json.loads(frame.removeprefix(b"data: "))


def test_thinking_is_delivered_before_model_continues_and_saved(monkeypatch, session):
    store, session_id = session
    received_first_thought = Event()

    def model(*_, **__):
        yield {"thinking": " 先检查方法。"}
        assert received_first_thought.wait(5), "正文生成前应已收到思考事件"
        yield {"thinking": "再看数据。", "text": "结论"}
        yield {"text": "明确。"}
        yield {"thinking": "最后复核。 ", "done": True}

    monkeypatch.setattr(chat, "iter_reply_deltas", model)

    async def run():
        events = []
        async for frame in chat.stream_chat_response(session_id, "请分析实验"):
            event = decode(frame)
            events.append(event)
            if event["type"] == "thinking_delta":
                received_first_thought.set()
        return events

    events = asyncio.run(run())
    assert [(event["type"], event["text"]) for event in events
            if event["type"] in {"thinking_delta", "delta"}] == [
        ("thinking_delta", " 先检查方法。"), ("thinking_delta", "再看数据。"),
        ("delta", "结论"), ("delta", "明确。"), ("thinking_delta", "最后复核。 "),
    ]
    done = events[-1]
    assert done["type"] == "done" and done["error"] is None
    assert done["reply"] == "结论明确。"
    assert done["thinking"] == "先检查方法。再看数据。最后复核。"
    saved = store.load(session_id)["messages"][-1]
    assert (saved["content"], saved["thinking"]) == (done["reply"], done["thinking"])


def test_thinking_without_answer_preserves_empty_reply_failure(monkeypatch, session):
    store, session_id = session
    monkeypatch.setattr(chat, "iter_reply_deltas", lambda *_, **__: iter([
        {"thinking": "只有思考。"}, {"thinking": "", "done": True},
    ]))

    async def run():
        return [decode(frame) async for frame in chat.stream_chat_response(session_id, "请分析实验")]

    events = asyncio.run(run())
    assert [event for event in events if event["type"] in {"thinking_delta", "delta"}] == [
        {"type": "thinking_delta", "text": "只有思考。"},
    ]
    done = events[-1]
    assert done["type"] == "done" and done["error"]
    assert done["reply"] == chat.FAILED_TEXT
    assert done["thinking"] == "只有思考。"
    saved = store.load(session_id)["messages"][-1]
    assert saved["thinking"] == done["thinking"]
    assert saved["generation_status"] == "interrupted"
    assert saved["generation_error"]["code"] == "empty_reply"


def test_closing_stream_before_answer_persists_emitted_thinking(monkeypatch, session):
    store, session_id = session
    controls = []

    def model(*_, stream_control, **__):
        controls.append(stream_control)
        yield {"thinking": "先看方法。"}
        yield {"thinking": "再看数据。"}
        stream_control.stopped.wait(5)

    monkeypatch.setattr(chat, "iter_reply_deltas", model)

    async def run():
        async with aclosing(chat.stream_chat_response(session_id, "请分析实验")) as stream:
            async for frame in stream:
                if decode(frame) == {"type": "thinking_delta", "text": "再看数据。"}:
                    break
            else:
                pytest.fail("停止前应收到思考事件")
        await asyncio.gather(*chat._INTERRUPTED_SAVES)

    asyncio.run(run())
    assert controls[0].stopped.is_set()
    saved = store.load(session_id)["messages"][-1]
    assert saved["role"] == "assistant" and saved["generation_status"] == "stopped"
    assert saved["content"] == "（生成在正文开始前停止）"
    assert saved["thinking"] == "先看方法。再看数据。"
