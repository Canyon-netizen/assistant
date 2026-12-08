"""非破坏性上下文压缩 (/compact) 与回放感知 token-meter 单元测试与端点测试。"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend import chat as chat_mod  # noqa: E402
from app.backend.session import SessionStore  # noqa: E402
from core import minimax_acp  # noqa: E402
from core.harness.compaction import (  # noqa: E402
    build_compaction_summary,
    invalidate_compaction_if_needed,
    invalidate_compaction_on_edit,
    is_lock_active,
    measure_session_context,
    project_messages_with_compaction,
    select_compaction_split,
)
from core.session_handoff import compose_chat_history_context  # noqa: E402


def _make_messages(count: int = 8, text_size: int = 120) -> list[dict]:
    msgs = []
    for i in range(count):
        role = "user" if i % 2 == 0 else "assistant"
        msgs.append({
            "role": role,
            "content": f"消息#{i + 1}: " + ("实验与代码分析内容 " * max(1, text_size // 10)),
        })
    return msgs


def test_project_messages_non_destructive_and_redacts_secret():
    msgs = _make_messages(6, 40)
    compaction = {
        "status": "idle",
        "active": {
            "shadowed_count": 4,
            "summary": "使用密钥 sk-secret-token-999999 完成初始化",
            "saved_tokens": 200,
        },
    }
    proj = project_messages_with_compaction(
        msgs, compaction, known_secrets=("sk-secret-token-999999",),
    )
    assert proj["compacted"] is True
    assert proj["shadowed_count"] == 4
    assert len(proj["active_messages"]) == 2
    assert proj["active_messages"] == msgs[4:]
    assert "sk-secret-token-999999" not in proj["summary_block"]
    assert "<session_compaction>" in proj["summary_block"]


def test_stale_lock_recovers_automatically():
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat()
    fresh_ts = datetime.now(timezone.utc).isoformat()
    assert is_lock_active({"status": "running", "lock_started_at": old_ts}, stale_seconds=180) is False
    assert is_lock_active({"status": "running", "lock_started_at": fresh_ts}, stale_seconds=180) is True


def test_invalidate_compaction_on_edit_and_length_drift():
    session = {
        "messages": _make_messages(8, 30),
        "compaction": {
            "status": "idle",
            "active": {"shadowed_count": 4, "summary": "旧摘要"},
            "history": [{"shadowed_count": 4}],
        },
    }
    # 编辑未落入 shadowed 范围且长度仍大于 shadowed_count -> 保留
    assert invalidate_compaction_on_edit(session, 5) is False
    assert session["compaction"]["active"] is not None

    # 编辑落入 shadowed 范围 -> 失效 active，保留 history
    assert invalidate_compaction_on_edit(session, 2) is True
    assert session["compaction"]["active"] is None
    assert len(session["compaction"]["history"]) == 1

    # 长度漂移校验
    session2 = {
        "messages": _make_messages(2, 20),
        "compaction": {"status": "idle", "active": {"shadowed_count": 5, "summary": "x"}, "history": []},
    }
    assert invalidate_compaction_if_needed(session2) is True
    assert session2["compaction"]["active"] is None


def test_build_compaction_summary_llm_and_fallback():
    msgs = _make_messages(6, 60)

    class _FakeLLM:
        provider = "codex_cli"
        model = "gpt-6.2-sol"

        def chat_full(self, system, user, **_kw):
            assert "<transcript>" in user
            return {"text": "### 1. 当前核心目标与约束\n- 验证压缩功能", "reported_model": "gpt-6.2-sol"}

    res_llm = build_compaction_summary(msgs[:4], client=_FakeLLM(), focus="保留代码细节")
    assert res_llm["mode"] == "llm"
    assert res_llm["model"] == "gpt-6.2-sol"
    assert "验证压缩功能" in res_llm["summary"]

    class _BoomLLM:
        def chat_full(self, *_a, **_kw):
            raise RuntimeError("upstream down")

    res_fb = build_compaction_summary(msgs[:4], client=_BoomLLM(), focus="保留结论")
    assert res_fb["mode"] == "deterministic_fallback"
    assert res_fb["summary"].strip() != ""


def test_measure_session_context_pressure_and_last_usage():
    msgs = _make_messages(8, 300)
    msgs[-1]["usage"] = {
        "input_tokens": 1800,
        "output_tokens": 220,
        "cache_read_tokens": 900,
        "reasoning_tokens": 110,
        "total_tokens": 2130,
        "source": "exact_cli_json",
    }
    msgs[-1]["generation_provenance"] = {
        "attempts": [{"provider": "codex_cli", "reported_models": ["gpt-6.2-sol"]}],
    }
    session = {"id": "s1", "messages": msgs}
    meter = measure_session_context(
        session,
        max_tokens=max(100, sum(len(m["content"]) for m in msgs) // 3),
        max_tokens_source="config",
        max_tokens_note="测试窗口",
        auto_compact_ratio=0.5,
    )
    assert meter["pressure_state"] in ("tight", "full")
    assert meter["should_auto_compact"] is True
    assert meter["last_usage"]["cache_read_tokens"] == 900
    assert meter["last_usage"]["exact"] is True
    assert meter["last_usage"]["model"] == "gpt-6.2-sol"


def test_compose_chat_history_context_respects_compaction():
    msgs = _make_messages(6, 40)
    compaction = {
        "status": "idle",
        "active": {"shadowed_count": 4, "summary": "前4条已总结：目标为改造harness"},
    }
    composed = compose_chat_history_context(
        msgs, current_provider="codex_cli", current_model="gpt-6.2-sol", compaction=compaction,
    )
    assert composed["compacted"] is True
    assert composed["shadowed_count"] == 4
    assert len(composed["recent_messages"]) == 2
    assert "前4条已总结" in composed["handoff_block"]


def test_session_store_compaction_lifecycle_and_acp_invalidation(tmp_path):
    store = SessionStore(root=tmp_path)
    sess = store.create(title="测试压缩")
    assert sess is not None
    sid = sess["id"]
    for m in _make_messages(6, 50):
        store.append_message(sid, role=m["role"], content=m["content"])

    with patch.object(chat_mod, "get_store", lambda: store), \
         patch.object(chat_mod, "build_governed_llm_client", lambda **_kw: (None, "offline")):
        res = chat_mod.compact_session_context(sid, focus="核心结论", trigger="manual")
    assert res["status"] == "ok"
    assert res["compacted"] is True
    loaded = store.load(sid)
    assert len(loaded["messages"]) == 6  # 非破坏性：原消息一条没删
    assert loaded["compaction"]["active"]["shadowed_count"] > 0

    # truncate_after 波及已遮蔽范围时自动清除 active 检查点
    truncated = store.truncate_after(sid, 0)
    assert truncated["compaction"]["active"] is None
    assert len(truncated["compaction"]["history"]) == 1

    # MiniMax ACP 粘性会话失效 helper 存在且对未知 key 安全返回 False
    assert minimax_acp.invalidate_minimax_acp_session("nonexistent-session-key") is False


def test_compact_endpoints_and_slash_stream(tmp_path):
    from fastapi.testclient import TestClient
    from app.backend.server import create_app

    store = SessionStore(root=tmp_path)
    sess = store.create(title="端点测试")
    sid = sess["id"]
    for m in _make_messages(6, 80):
        store.append_message(sid, role=m["role"], content=m["content"])

    with patch.object(chat_mod, "get_store", lambda: store), \
         patch.object(chat_mod, "build_governed_llm_client", lambda **_kw: (None, "offline")), \
         patch.object(chat_mod, "probe_provider_context_window", _async_returning(32768)):
        client = TestClient(create_app())

        # 跨源写请求被 require_local_origin 拦截
        blocked = client.post(
            f"/api/chat/sessions/{sid}/compact",
            json={"focus": "x"},
            headers={"origin": "https://evil.example"},
        )
        assert blocked.status_code == 403

        # 本机触发压缩
        resp = client.post(f"/api/chat/sessions/{sid}/compact", json={"focus": "核心参数"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["compacted"] is True

        # /api/chat/context 返回压缩态明细
        ctx_after = client.get(f"/api/chat/context?session_id={sid}").json()
        assert ctx_after["status"] == "ok"
        assert ctx_after["compaction"]["active"] is True
        assert ctx_after["shadowed_message_count"] > 0

        # DELETE 恢复完整上下文视图
        cleared = client.delete(f"/api/chat/sessions/{sid}/compact")
        assert cleared.status_code == 200
        assert cleared.json()["session"]["compaction"]["active"] is None

        # 流式 /compact 命令不把 "/compact" 写入 session["messages"]
        async def _collect():
            chunks = []
            async for raw in chat_mod.stream_chat_response(sid, "/compact 重点保留实验"):
                chunks.append(raw.decode("utf-8"))
            return "".join(chunks)

        sse_raw = asyncio.run(_collect())
        events = [
            json.loads(line[6:])
            for line in sse_raw.splitlines()
            if line.startswith("data: ")
        ]
        types = [e["type"] for e in events]
        assert "compaction_done" in types
        assert "done" in types
        assert len(store.load(sid)["messages"]) == 6

        # POST /chat with /compact works cleanly without adding a user message
        chat_res = client.post("/chat", json={"session_id": sid, "message": "/compact 保留结论"}).json()
        assert chat_res["status"] == "ok"
        assert "已完成上下文压缩" in chat_res["reply"]
        assert len(store.load(sid)["messages"]) == 6


def test_minimax_acp_pool_invalidate_session_closes_matching_idle_worker():
    pool = minimax_acp.MiniMaxACPPool(max_workers=2, idle_ttl=60.0)
    closed = []

    class _FakeWorker:
        _sticky_key = "sess-match"
        _sticky_sid = "acp-sid-1"
        failed = type("F", (), {"set": lambda self: None})()

        def _close_sticky(self):
            closed.append(self._sticky_sid)
            self._sticky_sid = ""

    w = _FakeWorker()
    pool._workers.add(w)
    pool._idle[w] = 999999.0
    assert pool.invalidate_session("other-sess") is False
    assert closed == []
    assert pool.invalidate_session("sess-match") is True
    assert closed == ["acp-sid-1"]


def test_select_compaction_split_small_session():
    to_compact, recent, split = select_compaction_split(_make_messages(1, 20))
    assert to_compact == []
    assert split == 0
    assert len(recent) == 1


def _async_returning(value):
    async def _probe(_llm):
        return value
    return _probe
