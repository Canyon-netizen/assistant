"""默认开启联网检索、个人记忆以及文件/外部内容记录的契约与行为验证。"""
from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, config as cfg, session


def _llm_class_bodies() -> list[tuple[int, dict[str, ast.AST]]]:
    src = Path(cfg.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "LLMSettings":
            fields: dict[str, ast.AST] = {}
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
                    fields[stmt.target.id] = stmt.value
            out.append((node.lineno, fields))
    return out


def test_both_llm_settings_definitions_default_enable_web_search_and_recording():
    defs = _llm_class_bodies()
    assert len(defs) == 2
    expected_true = (
        "web_search_enabled",
        "web_search_include_blogs",
        "record_external_sources",
        "record_file_context",
    )
    for lineno, fields in defs:
        for key in expected_true:
            assert key in fields, f"line {lineno} 缺少 {key}"
            assert ast.literal_eval(fields[key]) is True, f"line {lineno} {key} 默认应为 True"

    defaults = cfg.default_config().llm
    for key in expected_true:
        assert getattr(defaults, key) is True


def test_resolve_web_search_defaults_true_and_respects_explicit_false(monkeypatch, tmp_path):
    config_path = tmp_path / "config.json"
    monkeypatch.setattr(cfg, "CONFIG_PATH", config_path)
    monkeypatch.setattr(cfg, "config", cfg.default_config())
    monkeypatch.setattr(cfg, "_loaded_llm_keys", cfg.loaded_llm_keys())
    assert chat.resolve_web_search(None) is True
    assert chat.resolve_web_search(False) is False

    app = FastAPI()
    cfg.register_config_routes(app)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    resp = client.put("/api/settings/llm/web_search_include_blogs", json={"value": "false"},
                      headers={"Origin": "http://127.0.0.1:7860"})
    assert resp.status_code == 200
    assert resp.json()["value"] is False
    assert json.loads(config_path.read_text())["llm"]["web_search_include_blogs"] is False


def test_stream_records_external_sources_and_file_records_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("C8_SCHEDULER_ENABLED", "0")
    monkeypatch.setattr(cfg, "config", cfg.default_config())
    store = session.SessionStore(tmp_path / "sessions")
    monkeypatch.setattr(session, "_store", store)
    monkeypatch.setattr(chat, "retrieve_sources_detailed", lambda *a, **k: (
        [{"n": 1, "paper_id": "2501.00001", "title": "World Models Survey", "chunk_id": 1, "snippet": "body"}],
        {"state": chat.RETR_OK},
    ))
    monkeypatch.setattr(chat, "build_skill_catalog_prompt", lambda: "")
    monkeypatch.setattr(chat, "search_web", lambda *a, **k: {
        "status": "ok",
        "provider": "arxiv",
        "total_ms": 12,
        "results": [{"title": "External Paper", "url": "https://arxiv.org/abs/2501.00001", "source": "arxiv", "snippet": "summary"}],
    })
    monkeypatch.setattr(chat, "_search_local_blog_posts", lambda *a, **k: [
        {"title": "Blog Note", "url": "https://example.com/blog/1", "source": "科研博客 · Test", "snippet": "blog"},
    ])
    monkeypatch.setattr(chat, "research_harness_enabled", lambda: True)

    def fake_stream(msgs, **kw):
        yield {"tool_event": {"phase": "start", "call_id": "c1", "tool": "read_file", "label": "读取文件", "arguments_preview": "〔已隐藏〕"}}
        yield {"tool_event": {"phase": "end", "call_id": "c1", "tool": "read_file", "label": "读取文件", "arguments_preview": "〔已隐藏〕", "ok": True, "summary": "读取 notes.md 第 1-10 行", "duration_ms": 5}}
        yield {"text": "已完成分析。"}

    monkeypatch.setattr(chat, "iter_reply_deltas", fake_stream)
    created = store.create(title="记录测试")

    async def collect():
        return [json.loads(raw.decode()[6:]) async for raw in chat.stream_chat_response(created["id"], "请分析 world models", web_search=True, thinking="off")]

    evts = asyncio.run(collect())
    done = next(e for e in evts if e["type"] == "done")
    msg = done["session"]["messages"][-1]
    assert len(msg["web_search"]["results"]) == 2
    assert msg["file_records"]["tools"][0]["tool"] == "read_file"
    assert msg["file_records"]["papers"][0]["paper_id"] == "2501.00001"

    cfg.config.llm.web_search_include_blogs = False
    cfg.config.llm.record_external_sources = False
    cfg.config.llm.record_file_context = False
    created2 = store.create(title="关闭记录测试")

    async def collect2():
        return [json.loads(raw.decode()[6:]) async for raw in chat.stream_chat_response(created2["id"], "请分析 world models", web_search=True, thinking="off")]

    evts2 = asyncio.run(collect2())
    ws_evt = next(e for e in evts2 if e["type"] == "web_search")
    assert len(ws_evt["results"]) == 1
    msg2 = next(e for e in evts2 if e["type"] == "done")["session"]["messages"][-1]
    assert "web_search" not in msg2
    assert "file_records" not in msg2
