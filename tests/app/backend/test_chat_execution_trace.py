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


def test_execution_trace_upsert_finish_running_and_cli_labels():
    from app.backend.chat_trace import cli_stage_label

    assert cli_stage_label("codex_cli") == "Codex CLI 处理"
    assert cli_stage_label("openai") is None

    rec = ExecutionTraceRecorder()
    ev_run = rec.upsert({"id": "cli_process", "kind": "cli_stage", "label": "Codex CLI 处理", "status": "running"})
    assert ev_run["status"] == "running"
    assert rec.has("cli_process")

    ev_sub = rec.upsert({"id": "cli_item:1", "kind": "command", "label": "执行命令", "status": "running"})
    assert ev_sub["kind"] == "command"
    settled = rec.finish_running(status="ok", summary="已完成")
    assert len(settled) == 2
    assert all(item["status"] == "ok" and item["duration_ms"] >= 0 for item in settled)


def test_cli_stream_parsers_expose_tool_execution_steps():
    from core.cli_agents import _AntigravityStreamEvents, _MinimaxExecEvents, _PiStreamEvents

    mm = _MinimaxExecEvents()
    ev_mm = mm.feed('{"type":"item.started","item":{"id":"t1","type":"command_execution","command":"ls"}}')
    assert ev_mm["execution_step"]["id"] == "cli_mm:t1"
    assert ev_mm["execution_step"]["kind"] == "command"
    assert ev_mm["execution_step"]["status"] == "running"

    agy = _AntigravityStreamEvents()
    ev_agy = agy.feed('{"event":"step_update","step_update":{"step_type":"tool","tool_name":"list_dir","status":"completed"}}')
    assert agy.last_tool_event == "list_dir"
    assert ev_agy["execution_step"]["status"] == "ok"
    assert ev_agy["text"] == ""

    pi = _PiStreamEvents()
    ev_pi = pi.feed('{"type":"tool_execution_end","toolCallId":"c1","toolName":"read","result":"done"}')
    assert ev_pi["execution_step"]["id"] == "cli_pi:c1"
    assert ev_pi["execution_step"]["status"] == "ok"


def test_iter_reply_deltas_passthroughs_execution_step(monkeypatch):
    class _FakeClient:
        primary_provider = "codex_cli"
        primary_model = "gpt-6.2-sol"
        active_provider = "codex_cli"
        active_model = "gpt-6.2-sol"
        records_usage = False

        def iter_chat_full(self, *_args, **_kwargs):
            yield {"text": "", "thinking": "", "execution_step": {"id": "cli_turn:1", "kind": "cli_stage", "label": "Codex 开始处理", "status": "running"}}
            yield {"text": "你好", "thinking": ""}
            yield {"text": "", "thinking": "", "done": True, "completion_observed": True, "usage": {"available": True, "completion_tokens": 2}}

    monkeypatch.setattr(chat_mod, "build_governed_llm_client", lambda **_kw: (_FakeClient(), ""))
    monkeypatch.setattr(chat_mod, "_record_llm_call", lambda *a, **k: None)

    events = list(chat_mod.iter_reply_deltas([{"role": "user", "content": "你好"}], enable_tools=False))
    assert any(e.get("execution_step", {}).get("id") == "cli_turn:1" for e in events)
    assert any(e.get("text") == "你好" for e in events)
