"""对话元问题双闸门与 ExecutionTraceRecorder 单元测试。"""
from __future__ import annotations

from app.backend import chat as chat_mod
from app.backend.chat_trace import ExecutionTraceRecorder


def test_meta_question_skips_local_retrieval_when_unscoped(monkeypatch):
    called = []

    def _boom(*_args, **_kwargs):
        called.append(True)
        return [{"title": "unrelated"}], {"state": chat_mod.RETR_OK}

    monkeypatch.setattr(chat_mod, "retrieve_sources_detailed", _boom)

    sources, status = chat_mod._retrieve_for_question(
        "请你简单介绍一下你的功能",
        "请你简单介绍一下你的功能",
    )
    assert called == []
    assert sources == []
    assert status["state"] == chat_mod.RETR_SKIPPED
    assert "无需检索" in status["reason"]


def test_scoped_paper_still_retrieves_even_for_short_meta_like_query(monkeypatch):
    called = []

    def _fake(*args, **kwargs):
        called.append((args, kwargs))
        return [{"title": "paper"}], {"state": chat_mod.RETR_OK}

    monkeypatch.setattr(chat_mod, "retrieve_sources_detailed", _fake)

    sources, status = chat_mod._retrieve_for_question(
        "介绍一下它的功能",
        "介绍一下它的功能",
        paper_id="arxiv:2401.00001",
    )
    assert len(called) == 1
    assert len(sources) == 1
    assert status["state"] == chat_mod.RETR_OK


def test_execution_trace_recorder_lifecycle_and_serialization():
    rec = ExecutionTraceRecorder()
    ev1 = rec.start("local_retrieval", "retrieval", "检索本地论文库", "attention mechanism")
    assert ev1["type"] == "execution_step"
    assert ev1["status"] == "running"

    ev2 = rec.finish(
        "local_retrieval",
        status="ok",
        summary="命中 4 篇相关论文",
        duration_ms=42,
    )
    assert ev2["status"] == "ok"
    assert ev2["duration_ms"] == 42

    ev3 = rec.finish(
        "web_search",
        kind="web_search",
        label="联网检索",
        status="error",
        summary="BOCHA_API_KEY 未配置",
        hint="请在设置中配置联网搜索 API Key",
        duration_ms=15,
    )
    assert ev3["status"] == "error"
    assert ev3["hint"] == "请在设置中配置联网搜索 API Key"

    items = rec.to_list()
    assert [item["id"] for item in items] == ["local_retrieval", "web_search"]
    assert items[0]["summary"] == "命中 4 篇相关论文"
    assert items[1]["status"] == "error"
