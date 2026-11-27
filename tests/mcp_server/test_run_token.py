"""运行 token 的 HTTP 鉴权、请求身份隔离和假执行者端到端调用。"""
import asyncio
import json
import socket
import sqlite3
import threading
import time
from contextlib import closing
from hashlib import sha256
from unittest.mock import Mock

import pytest
import uvicorn
from starlette.testclient import TestClient

from executors.runner import Executor
from mcp_server import server, state
from mcp_server.server import CALLER, TokenGate, build_app
from router.records import ExecutorRun, now_ts
from router.state import connect_router_state, finish_run, insert_run, open_router_state

AGENT_WAIT_SECONDS = 120

POLICY = dict(sandbox="workspace-write", web_search=False, outbound=False, untrusted_input=True)
SHARED_TOKEN = "shared-service-token"
RUN_TOKEN = "known-dedicated-run-token"


def _headers(token):
    return {"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25"}


def _memory_call(client, token):
    """每个 token 走完整握手，避免借用另一个请求的会话身份。"""
    headers = _headers(token)
    response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "run-token-test", "version": "1"}}})
    assert response.status_code == 200 and "result" in response.json(), response.text
    response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert response.status_code == 202, response.text
    response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "memory_search", "arguments": {"query": "组会"}}})
    assert response.status_code == 200, response.text
    assert not response.json()["result"].get("isError"), response.text
    return response.json()["result"]


def _events(service):
    with closing(state.open_state(service.state_db)) as conn:
        return conn.execute("SELECT name,actor,parent_run_id,run_id,status FROM run_events ORDER BY rowid").fetchall()


def _insert_executor(service, run_id, token):
    with closing(connect_router_state(service.state_db)) as conn:
        insert_run(conn, ExecutorRun(run_id, "fake", str(service.state_db), POLICY, now_ts(),
                                    token_hash=sha256(token.encode()).hexdigest()))


def test_dedicated_shared_unknown_and_finished_tokens(service):
    run_id = "dedicated-executor"
    _insert_executor(service, run_id, RUN_TOKEN)
    app = build_app(service, SHARED_TOKEN, "127.0.0.1", ["127.0.0.1:*", "localhost:*"])
    with TestClient(app, base_url="http://localhost:8765") as client:
        _memory_call(client, RUN_TOKEN)
        first = _events(service)[-1]
        assert first[:3] == ("memory_search", "fake", run_id)
        assert first[3] != run_id and first[4] == "ok"
        assert CALLER.get() is None
        _memory_call(client, SHARED_TOKEN)
        shared = _events(service)[-1]
        assert shared[:3] == ("memory_search", "mcp:memory_search", None)
        assert shared[3] != first[3]
        service.memory_search("组会")
        assert _events(service)[-1][:3] == ("memory_search", "mcp:memory_search", None)
        with closing(open_router_state(service.state_db)) as conn:
            finish_run(conn, run_id, "completed", exit_code=0)
        count = len(_events(service))
        for token in (RUN_TOKEN, "unknown-token"):
            response = client.post("/mcp", headers=_headers(token), json={"jsonrpc": "2.0", "id": 3, "method": "ping"})
            assert response.status_code == 401
            assert response.json() == {"error": "缺少或错误的 token"}
        assert len(_events(service)) == count
        _memory_call(client, SHARED_TOKEN)
        assert _events(service)[-1][:3] == ("memory_search", "mcp:memory_search", None)


def test_without_executor_table_shared_token_still_works(service):
    app = build_app(service, SHARED_TOKEN, "127.0.0.1", ["localhost:*"])
    with TestClient(app, base_url="http://localhost:8765") as client:
        _memory_call(client, SHARED_TOKEN)
        response = client.post("/mcp", headers=_headers(RUN_TOKEN), json={"jsonrpc": "2.0", "id": 3, "method": "ping"})
        assert response.status_code == 401
    with closing(state.open_state(service.state_db)) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='executor_runs'").fetchall() == []
    assert _events(service)[0][:3] == ("memory_search", "mcp:memory_search", None)


def test_token_lookup_database_error_keeps_shared_access(service, monkeypatch, capsys):
    _insert_executor(service, "lookup-error", RUN_TOKEN)
    lookup = Mock(side_effect=sqlite3.OperationalError("database is locked"))
    monkeypatch.setattr(server, "active_run_by_token_hash", lookup)
    app = build_app(service, SHARED_TOKEN, "127.0.0.1", ["127.0.0.1:*", "localhost:*"])
    with TestClient(app, base_url="http://localhost:8765") as client:
        _memory_call(client, SHARED_TOKEN)
        assert _events(service)[-1][:3] == ("memory_search", "mcp:memory_search", None)
        response = client.post("/mcp", headers=_headers(RUN_TOKEN), json={"jsonrpc": "2.0", "id": 3, "method": "ping"})
        assert response.status_code == 401
    diagnostic = capsys.readouterr().err
    assert "专用运行凭证查询失败" in diagnostic
    assert SHARED_TOKEN not in diagnostic and RUN_TOKEN not in diagnostic and "Authorization" not in diagnostic
    assert len(_events(service)) == 1


@pytest.mark.parametrize("error", [sqlite3.OperationalError("unable to open database file"),
                                   sqlite3.DatabaseError("file is not a database")])
def test_token_connection_error_still_allows_shared_handshake(service, monkeypatch, error):
    app = build_app(service, SHARED_TOKEN, "127.0.0.1", ["127.0.0.1:*", "localhost:*"])
    monkeypatch.setattr(state, "open_state", Mock(side_effect=error))
    with TestClient(app, base_url="http://localhost:8765") as client:
        response = client.post("/mcp", headers=_headers(SHARED_TOKEN), json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "connection-error-test", "version": "1"}}})
        assert response.status_code == 200 and "result" in response.json(), response.text
        response = client.post("/mcp", headers=_headers(RUN_TOKEN), json={"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert response.status_code == 401


@pytest.mark.parametrize("headers", [[], [("authorization", "Bearer ")],
                                      [("authorization", "bearer known-dedicated-run-token")],
                                      [("authorization", "Bearer known-dedicated-run-token extra")],
                                      [("authorization", "Bearer known-dedicated-run-token"),
                                       ("authorization", "Bearer shared-service-token")]])
def test_ambiguous_or_malformed_authorization_is_rejected(service, headers):
    _insert_executor(service, "header-check", RUN_TOKEN)
    app = build_app(service, SHARED_TOKEN, "127.0.0.1", ["localhost:*"])
    with TestClient(app, base_url="http://localhost:8765") as client:
        response = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 3, "method": "ping"})
        assert response.status_code == 401
    assert _events(service) == []


class IdentityRecorder:
    """最小 ASGI 应用验证 finally 在异常路径也清理请求身份。"""

    def __init__(self):
        self.callers = []

    async def __call__(self, scope, receive, send):
        self.callers.append(CALLER.get())
        raise RuntimeError("测试应用异常")


async def _exercise_context_reset(service):
    recorder = IdentityRecorder()
    gate = TokenGate(recorder, SHARED_TOKEN, service.state_db)
    for token in (RUN_TOKEN, SHARED_TOKEN):
        with pytest.raises(RuntimeError, match="测试应用异常"):
            await gate({"type": "http", "headers": [(b"authorization", ("Bearer " + token).encode())]}, None, None)
        assert CALLER.get() is None
    assert recorder.callers == [("fake", "context-check"), None]


def test_caller_reset_on_app_failure(service):
    _insert_executor(service, "context-check", RUN_TOKEN)
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(_exercise_context_reset(service))
    finally:
        loop.close()


def _serve_http(server, listener):
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(server.serve(sockets=[listener]))
    finally:
        loop.close()


@pytest.fixture
def http_service(service):
    """预先绑定随机回环端口，避免探测端口与启动之间的竞争。"""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]
    app = build_app(service, SHARED_TOKEN, "127.0.0.1", ["127.0.0.1:*", "localhost:*"])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=_serve_http, args=(server, listener), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "测试 HTTP 服务没有启动"
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        assert not thread.is_alive(), "测试 HTTP 服务没有停止"


class EndCollector:
    """end 到达时状态库已经写完，可直接核对台账。"""

    def __init__(self):
        self.events = []
        self.ended = threading.Event()

    def __call__(self, event):
        self.events.append(event)
        if event.kind == "end":
            self.ended.set()


def test_fake_executor_calls_mcp_with_its_own_identity(service, http_service, tmp_path):
    workdir = tmp_path / "work"
    workdir.mkdir()
    executor = Executor(service.state_db, tmp_path / "logs", mcp_url=http_service)
    collector = EndCollector()
    script = {"steps": [
        {"mcp_call": {"tool": "memory_search", "arguments": {"query": "组会"}}},
        {"mcp_call": {"tool": "memory_search", "arguments": {"query": "研究"}}}],
        "usage": {"input_tokens": 100, "output_tokens": 30}}
    run_id = executor.start("fake", json.dumps(script), workdir, POLICY, on_event=collector)
    try:
        assert collector.ended.wait(AGENT_WAIT_SECONDS), "假执行者未完成两次 MCP 调用"
        assert executor.result(run_id).stop_reason == "completed"
        assert [event.data["status"] for event in collector.events if event.kind == "tool_end"] == ["completed", "completed"]
        events = _events(service)
        assert len(events) == 3
        assert [event[:3] for event in events[:2]] == [("memory_search", "fake", run_id)] * 2
        assert events[2][:3] == ("exec:fake", "fake", None)
        assert len({event[3] for event in events}) == 3
        assert events[2][3] == run_id and all(event[4] == "ok" for event in events)
    finally:
        executor.cancel(run_id)
