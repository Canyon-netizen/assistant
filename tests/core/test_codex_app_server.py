"""以模拟 stdio 验证 Codex App Server 协议与进程生命周期。"""
from __future__ import annotations

import io
import json
import threading
import time
from contextlib import closing
from queue import Queue
from types import SimpleNamespace

import pytest

from core import cli_agents as cli
from core import codex_app_server as codex
from core.academic_prompts import RESEARCH_ASSISTANT_IDENTITY_PROMPT
from core.async_stream import StreamControl

TOOLS = [{"name": "search_papers", "description": "查找论文", "inputSchema": {"type": "object"}}]
RAW_USAGE = {
    "inputTokens": 23, "cachedInputTokens": 12, "outputTokens": 8,
    "reasoningOutputTokens": 4, "totalTokens": 31,
}


class _Input(io.BytesIO):
    def __init__(self, receive):
        super().__init__()
        self.receive = receive

    def write(self, data):
        self.receive(json.loads(data))
        return len(data)


class _Output(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.lines = Queue()

    def __iter__(self):
        return iter(self.lines.get, None)


class _Process:
    def __init__(self, handlers):
        self.messages = []
        self.stdin = _Input(self.receive)
        self.stdout = _Output()
        self.returncode = None
        self.stopped = threading.Event()
        self.handlers = handlers
        self.thread_id = None
        self.turn_id = None
        self.threads = 0

    def receive(self, message):
        self.messages.append(message)
        method = message.get("method")
        if method in self.handlers:
            self.handlers[method](self, message)
        elif "id" not in message or method is None:
            return
        elif method == "thread/start":
            self.threads += 1
            self.thread_id = f"thread-{self.threads}"
            self.reply(message, {"thread": {"id": self.thread_id}, "model": "resolved-model"})
        elif method == "turn/start":
            self.start_turn(message)
            self.complete()
        else:
            self.reply(message, {})

    def output(self, **payload):
        self.stdout.lines.put((json.dumps({"jsonrpc": "2.0", **payload}) + "\n").encode())

    def reply(self, message, result):
        self.output(id=message["id"], result=result)

    def notify(self, method, **params):
        self.output(method=method, params=params)

    def turn_event(self, method, **params):
        self.notify(method, threadId=self.thread_id, turnId=self.turn_id, **params)

    def start_turn(self, message):
        self.turn_id = f"turn-{self.threads}"
        self.reply(message, {"turn": {"id": self.turn_id}})

    def complete(self, status="completed", **fields):
        self.turn_event("turn/completed", turn={"id": self.turn_id, "status": status, **fields})

    def finish(self, code=0):
        self.returncode = code
        self.stdout.lines.put(None)
        self.stopped.set()

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        assert self.stopped.wait(timeout)
        return self.returncode


@pytest.fixture
def pool(monkeypatch):
    with closing(codex.CodexAppServerPool()) as instance:
        monkeypatch.setattr(codex, "get_codex_app_server_pool", lambda: instance)
        yield instance


@pytest.fixture
def stdio(monkeypatch):
    handlers, processes = {}, []

    def launch(cmd, **kwargs):
        assert cmd == ["/fixtures/codex", "app-server", "--listen", "stdio://"]
        assert kwargs["stderr"] == codex.subprocess.DEVNULL
        assert kwargs["start_new_session"] == (codex.os.name != "nt")
        proc = _Process(handlers)
        processes.append(proc)
        return proc

    monkeypatch.setattr(codex.subprocess, "Popen", launch)
    monkeypatch.setattr(cli, "_kill_process_group", lambda proc: proc.finish())
    monkeypatch.setattr(cli, "find_agent_binary", lambda _: "/fixtures/codex")
    monkeypatch.delenv("RA_CODEX_TRANSPORT", raising=False)
    return handlers, processes


def _turn(pool, **kwargs):
    return pool.iter_turn("/fixtures/codex", system_prompt=RESEARCH_ASSISTANT_IDENTITY_PROMPT,
                          user_prompt="分析", **kwargs)


def _drain(events):
    chunks = []
    while True:
        try:
            chunks.append(next(events))
        except StopIteration as done:
            return chunks, done.value


def test_handshake_live_deltas_usage_and_reuse(pool, stdio):
    handlers, processes = stdio

    def on_turn(proc, msg):
        # 在 turn/start 响应前送达的事件同样要保序。
        proc.turn_id = f"turn-{proc.threads}"
        proc.turn_event("item/reasoning/summaryTextDelta", delta="先看")
        proc.start_turn(msg)
        proc.turn_event("item/reasoning/textDelta", delta="条件")
        proc.notify("item/agentMessage/delta", threadId="stale", turnId=proc.turn_id, delta="过时")
        proc.turn_event("item/agentMessage/delta", delta="正文")

    handlers["turn/start"] = on_turn
    with closing(_turn(pool, model="chosen-model", effort="max")) as events:
        assert next(events)["thinking"] == "先看"
        assert next(events)["thinking"] == "条件"
        assert next(events)["text"] == "正文"
        proc, = processes
        assert not proc.stopped.is_set()
        proc.turn_event("thread/tokenUsage/updated", tokenUsage={"last": dict(RAW_USAGE, inputTokens=7),
                                                                 "total": RAW_USAGE})
        proc.complete(items=[{"type": "agentMessage", "text": "正文"}])
        chunks, receipt = _drain(events)
    assert chunks == []
    assert receipt["reported_model"] == "resolved-model"
    assert receipt["stopReason"] == "end_turn"
    usage = receipt["usage"]
    assert (usage["input_tokens"], usage["output_tokens"], usage["thinking_tokens"]) == (23, 8, 4)
    assert usage["total_tokens"] == 31
    assert usage["cache_read_tokens"] == 12
    assert usage["source"] == "exact_cli_json"
    handlers.pop("turn/start")
    assert list(_turn(pool, effort="medium")) == []
    assert list(_turn(pool)) == []
    assert list(_turn(pool, effort="off")) == []
    assert processes == [proc]
    init, initialized = proc.messages[:2]
    assert init == {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "clientInfo": {"name": "research-assistant", "version": "1.0"},
            "capabilities": {"experimentalApi": True},
        },
    }
    assert initialized == {"jsonrpc": "2.0", "method": "initialized"}
    starts = [msg["params"] for msg in proc.messages if msg.get("method") == "thread/start"]
    assert starts[0] == {
        "baseInstructions": RESEARCH_ASSISTANT_IDENTITY_PROMPT, "model": "chosen-model",
        "approvalPolicy": "never", "ephemeral": True, "sandbox": "read-only",
    }
    assert "model" not in starts[1]
    turns = [msg["params"] for msg in proc.messages if msg.get("method") == "turn/start"]
    assert turns[0] == {
        "threadId": "thread-1", "input": [{"type": "text", "text": "分析"}], "effort": "xhigh", "summary": "auto",
    }
    assert turns[1]["effort"] == "medium" and turns[1]["summary"] == "auto"
    assert turns[2] == {"threadId": "thread-3", "input": [{"type": "text", "text": "分析"}], "summary": "auto"}
    assert not {"effort", "summary"} & turns[3].keys()
    assert proc.messages[-1]["method"] == "thread/unsubscribe"


@pytest.mark.parametrize("crash", [False, True])
def test_idle_process_reaped_without_another_request(stdio, crash):
    _, processes = stdio
    with closing(codex.CodexAppServerPool(idle_ttl=5 if crash else 0.01)) as instance:
        assert list(_turn(instance)) == []
        proc, = processes
        if crash:
            proc.finish(1)
        else:
            assert proc.stopped.wait(2)
        deadline = time.monotonic() + 2
        while instance._workers and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not instance._workers


def test_process_crash_falls_back_then_replaces_process(pool, stdio, monkeypatch):
    handlers, processes = stdio
    handlers["initialize"] = lambda proc, msg: proc.finish(1)
    fallback = []

    def fake_exec(cmd, **kwargs):
        fallback.append(cmd)
        return 0, "回退成功", "", False

    monkeypatch.setenv("RA_CODEX_TRANSPORT", "app_server")
    monkeypatch.setattr(cli, "_run_subprocess", fake_exec)
    client = cli.CLIAgentClient("codex_cli")
    assert client.chat_full("附加指令", "问题", track_usage=False)["text"] == "回退成功"
    assert fallback[0][1] == "exec"
    handlers.pop("initialize")

    def on_turn(proc, msg):
        proc.start_turn(msg)
        proc.complete(items=[{"type": "agentMessage", "text": "新进程"}])

    handlers["turn/start"] = on_turn
    assert client.chat_full("附加指令", "问题", track_usage=False)["text"] == "新进程"
    assert len(processes) == 2
    assert processes[0].stopped.is_set()
    assert len(fallback) == 1


@pytest.mark.parametrize("fail", [False, True])
def test_tool_callback_and_approval_refusals(pool, stdio, fail):
    handlers, processes = stdio

    def on_turn(proc, msg):
        proc.start_turn(msg)
        for index, method in enumerate((
            "item/commandExecution/requestApproval", "item/fileChange/requestApproval",
            "item/permissions/requestApproval", "applyPatchApproval", "execCommandApproval",
        )):
            proc.output(id=index + 90, method=method, params={})
        proc.output(id="unregistered", method="item/tool/call", params={
            "callId": "unused", "tool": "shell", "arguments": {},
        })
        proc.output(id="server-id", method="item/tool/call", params={
            "callId": "call-1", "tool": "search_papers",
            "arguments": {"query": "论文"} if fail else '{"query":"论文"}',
        })

    def abort_if_private_error(name, args):
        assert name == "search_papers" and args == {"query": "论文"}
        if fail:
            raise ValueError("secret@private.invalid TOKEN_PRIVATE")
        return True, "结果" * 200

    handlers["turn/start"] = on_turn
    with closing(_turn(pool, dynamic_tools=TOOLS, tool_executor=abort_if_private_error)) as events:
        assert next(events)["tool_event"] == {
            "phase": "start", "call_id": "call-1", "tool": "search_papers", "arguments": {"query": "论文"},
        }
        ended = next(events)["tool_event"]
        assert ended["phase"] == "end" and ended["call_id"] == "call-1"
        assert ended["duration_ms"] >= 0 and ended["ok"] is not fail
        assert ended["summary"] == ("动态工具执行失败" if fail else "结果" * 120)
        proc, = processes
        proc.complete()
        assert list(events) == []
    start = next(msg for msg in proc.messages if msg.get("method") == "thread/start")
    assert start["params"]["dynamicTools"] == TOOLS
    replies = {msg["id"]: msg for msg in proc.messages if "method" not in msg}
    assert replies[90]["result"] == replies[91]["result"] == {"decision": "decline"}
    assert all(replies[request_id]["error"]["code"] == -32601 for request_id in (92, 93, 94))
    assert replies["unregistered"]["result"]["success"] is False
    assert replies["server-id"]["result"] == {
        "success": not fail,
        "contentItems": [{"type": "inputText", "text": "动态工具执行失败" if fail else "结果" * 200}],
    }


@pytest.mark.parametrize("source", ["event", "stream_control", "close", "before_start_reply"])
def test_turn_interrupt_on_cancel(pool, stdio, source):
    handlers, processes = stdio
    event, control = threading.Event(), StreamControl()

    def on_turn(proc, msg):
        if source == "before_start_reply":
            event.set()
        proc.start_turn(msg)
        proc.turn_event("item/agentMessage/delta", delta="开始")

    handlers["turn/start"] = on_turn
    with closing(_turn(pool, cancel_event=event, stream_control=control)) as events:
        if source != "before_start_reply":
            assert next(events)["text"] == "开始"
        if source == "close":
            events.close()
        else:
            if source == "event":
                event.set()
            elif source == "stream_control":
                control.stop()
            chunks, receipt = _drain(events)
            assert chunks == []
            assert receipt["stopReason"] == "cancelled"
    proc, = processes
    interrupt = proc.messages[-1]
    assert interrupt["method"] == "turn/interrupt"
    assert interrupt["params"] == {"threadId": "thread-1", "turnId": "turn-1"}
    assert proc.stopped.is_set()


def test_cancel_while_tool_executor_is_waiting(pool, stdio):
    handlers, processes = stdio
    executing, stopped, cancelled = threading.Event(), threading.Event(), threading.Event()
    timeouts = Queue()

    def on_turn(proc, msg):
        proc.start_turn(msg)
        proc.output(id="tool", method="item/tool/call", params={
            "callId": "call", "tool": "search_papers", "arguments": {},
        })

    def execute(name, args, *, cancel_event, timeout):
        timeouts.put(timeout)
        executing.set()
        if cancel_event.wait(3):
            stopped.set()
        return True, "结果"

    handlers["turn/start"] = on_turn
    with closing(_turn(pool, dynamic_tools=TOOLS, tool_executor=execute, cancel_event=cancelled)) as events:
        assert next(events)["tool_event"]["phase"] == "start"
        result = Queue()
        consumer = threading.Thread(target=lambda: result.put(_drain(events)), daemon=True)
        consumer.start()
        try:
            assert executing.wait(2)
            cancelled.set()
            assert result.get(timeout=2)[1]["stopReason"] == "cancelled"
            assert stopped.wait(1) and timeouts.get_nowait() > 0
            assert processes[0].messages[-1]["method"] == "turn/interrupt"
            assert processes[0].messages[-2]["result"]["success"] is False
        finally:
            cancelled.set()
            consumer.join(timeout=3)


def test_tool_timeout_signals_executor_and_releases_pending_rpc():
    stopped = threading.Event()
    timeouts = Queue()
    sent = []
    worker = SimpleNamespace(alive=lambda: True, send=lambda **message: sent.append(message))

    def execute(name, args, *, cancel_event, timeout):
        timeouts.put(timeout)
        if cancel_event.wait(2):
            stopped.set()
        return True, "未送达的结果"

    message = {"id": "tool", "params": {"tool": "search_papers", "arguments": {}}}
    stream = codex._tool_call(worker, message, {("", "search_papers")}, execute,
                              time.monotonic() + 0.4, lambda: False)
    assert next(stream)["tool_event"]["phase"] == "start"
    with pytest.raises(TimeoutError, match="动态工具超时"):
        next(stream)
    assert stopped.wait(1) and 0 < timeouts.get_nowait() <= 0.4
    assert len(sent) == 1 and sent[0]["id"] == "tool" and sent[0]["result"]["success"] is False


def test_pool_timeout_while_all_workers_leased(stdio):
    handlers, processes = stdio

    def on_turn(proc, msg):
        proc.start_turn(msg)
        proc.turn_event("item/agentMessage/delta", delta="开始")

    handlers["turn/start"] = on_turn
    with closing(codex.CodexAppServerPool(max_workers=1)) as instance:
        with closing(_turn(instance)) as first:
            assert next(first)["text"] == "开始"
            with pytest.raises(TimeoutError, match="等待 Codex 进程"):
                list(_turn(instance, timeout=0.01))
            assert len(processes) == 1
            processes[0].complete()
            assert list(first) == []


@pytest.fixture
def account_server(pool, stdio):
    handlers, processes = stdio
    account = {"type": "chatgpt", "email": "user@example.test", "planType": "pro", "accessToken": "never-surface"}
    state = {"account": account}

    def read(proc, msg):
        proc.reply(msg, {"account": state["account"], "requiresOpenaiAuth": True, "userId": "uid"})

    def logout(proc, msg):
        state["account"] = None
        proc.reply(msg, {})

    def login(proc, msg):
        mode = msg["params"]["type"]
        data = (
            {"authUrl": "https://auth.openai.com/oauth/authorize?state=opaque"} if mode == "chatgpt"
            else {"verificationUrl": "https://chatgpt.com/codex/device", "userCode": "CODE-1234"}
        )
        proc.reply(msg, {"type": mode, "loginId": f"login-{len(processes)}", **data})

    def model_list(proc, msg):
        if not msg["params"]:
            proc.reply(msg, {"data": [{"id": "codex-1", "displayName": "Codex"}], "nextCursor": "next"})
        else:
            proc.reply(msg, {"data": [{"model": "codex-2"}, {"id": "codex-1"}]})

    handlers.update({
        "account/read": read, "account/logout": logout, "account/login/start": login, "model/list": model_list,
        "account/login/cancel": lambda proc, msg: proc.reply(msg, {"status": "canceled"}),
    })
    yield handlers, processes
    with codex._LOGIN_LOCK:
        login_ids = list(codex._LOGIN_SESSIONS)
    for login_id in login_ids:
        codex.cancel_openai_login(login_id)
    with codex._LOGIN_LOCK:
        codex._LOGIN_SESSIONS.clear()


def _wait_login(login_id):
    with codex._LOGIN_LOCK:
        session = codex._LOGIN_SESSIONS[login_id]
    assert session.done.wait(3)
    return codex.poll_openai_login(login_id)


def test_read_models_logout_and_pool_invalidation(pool, account_server):
    _, processes = account_server
    account = codex.read_openai_account(refresh=True)
    assert account == {
        "account": {"type": "chatgpt", "email": "user@example.test", "planType": "pro"},
        "requiresOpenaiAuth": True, "userId": "uid",
    }
    assert processes[0].messages[-1]["params"] == {"refreshToken": True}
    assert codex.list_openai_models() == ["codex-1", "codex-2"]
    assert list(_turn(pool)) == []
    chat_proc = processes[-1]
    assert not chat_proc.stopped.is_set()
    assert codex.logout_openai_account()["account"] is None
    assert [msg.get("method") for msg in processes[-1].messages][-2:] == ["account/logout", "account/read"]
    assert chat_proc.stopped.is_set()
    assert all(proc.stopped.is_set() for proc in processes)


@pytest.mark.parametrize("mode", ["browser", "device_code"])
def test_login_pending_and_completion(account_server, mode):
    _, processes = account_server
    login = codex.start_openai_login(mode=mode)
    login_id = login["login_id"]
    expected_type = "chatgpt" if mode == "browser" else "chatgptDeviceCode"
    assert login["type"] == expected_type
    assert bool(login["auth_url"]) is (mode == "browser")
    assert bool(login["user_code"] and login["verification_url"]) is (mode == "device_code")
    proc, = processes
    assert not proc.stopped.is_set()
    assert codex.poll_openai_login(login_id)["status"] == "pending"
    proc.notify("account/login/completed", loginId="stale", success=False)
    proc.notify("account/login/completed", loginId=login_id, success=True)
    result = _wait_login(login_id)
    assert result["status"] == "completed"
    assert "accessToken" not in result["account"]
    assert proc.stopped.is_set()


def test_completed_login_and_rpc_errors_hide_private_diagnostics(account_server, caplog):
    handlers, processes = account_server
    private = "user@example.test TOKEN_PRIVATE"
    login = codex.start_openai_login()
    processes[0].notify("account/login/completed", loginId=login["login_id"], success=False, error=private)
    assert _wait_login(login["login_id"])["error"] == "OpenAI 登录未完成"
    handlers["account/read"] = lambda proc, msg: proc.output(
        id=msg["id"], error={"code": -32603, "message": private, "data": private},
    )
    with pytest.raises(codex.CodexAppServerError) as error:
        codex.read_openai_account()
    assert str(error.value) == "Codex account/read 请求失败"
    assert private not in caplog.text


def test_login_cancellation_and_expiry(account_server, monkeypatch):
    _, processes = account_server
    login_id = codex.start_openai_login()["login_id"]
    proc, = processes
    assert codex.cancel_openai_login(login_id)["status"] == "cancelled"
    assert proc.messages[-1]["method"] == "account/login/cancel" and proc.stopped.is_set()
    assert codex.cancel_openai_login("missing")["status"] == "not_found"

    monkeypatch.setattr(codex, "_LOGIN_TTL", 0.01)
    expired = codex.start_openai_login(mode="device_code")["login_id"]
    assert _wait_login(expired) == {"status": "failed", "error": "Codex 登录已超时", "account": None}
    assert processes[-1].messages[-1]["params"] == {"loginId": expired}
    assert processes[-1].stopped.is_set()


def test_login_completion_racing_with_cancel_is_preserved(account_server):
    handlers, processes = account_server

    def cancel(proc, msg):
        proc.reply(msg, {"status": "notFound"})
        proc.notify("account/login/completed", loginId=msg["params"]["loginId"], success=True)

    handlers["account/login/cancel"] = cancel
    login_id = codex.start_openai_login()["login_id"]
    assert codex.cancel_openai_login(login_id)["status"] == "completed"
    assert processes[0].stopped.is_set()


@pytest.mark.parametrize(("raw_error", "expected_fragment", "forbidden"), [
    (
        {"message": "Failed to read CA certificate file /private/proxy_cert.pem: os error 2"},
        "connection error",
        "/private/proxy_cert.pem",
    ),
    (
        {"message": "You hit your usage limit; user@example.test TOKEN_PRIVATE"},
        "quota_exceeded",
        "TOKEN_PRIVATE",
    ),
    (
        {"message": "unrecognized user@example.test TOKEN_PRIVATE"},
        "Codex 对话生成失败",
        "TOKEN_PRIVATE",
    ),
])
def test_turn_error_classifies_safely_without_leaking_diagnostics(pool, stdio, raw_error, expected_fragment, forbidden):
    handlers, _ = stdio

    def on_turn(proc, msg):
        proc.start_turn(msg)
        proc.complete(status="failed", error=raw_error)

    handlers["turn/start"] = on_turn
    with pytest.raises(codex.CodexAppServerError) as exc_info:
        list(_turn(pool))
    text = str(exc_info.value)
    assert expected_fragment in text
    assert forbidden not in text
    if expected_fragment == "Codex 对话生成失败":
        assert text == "Codex 对话生成失败"


def test_app_server_maps_cli_lifecycle_items_and_reasoning_fallbacks(pool, stdio):
    handlers, _ = stdio

    def on_turn(proc, msg):
        proc.start_turn(msg)
        proc.turn_event("mcpServer/startupStatus/updated", name="zotero", status="starting")
        proc.turn_event("turn/started", turn={"id": proc.turn_id})
        proc.turn_event("model/safetyBuffering/updated", model="gpt-6.2-sol", showBufferingUi=True, reasons=["safety_check"])
        proc.turn_event("model/rerouted", fromModel="gpt-6.2-sol", toModel="gpt-6.2-fast")
        proc.turn_event("turn/plan/updated", plan=[{"step": "检查日志", "status": "in_progress"}])
        proc.turn_event("item/started", item={"id": "cmd-1", "type": "commandExecution", "command": "pytest -q Bearer secret_tok_123456"})
        proc.turn_event("item/commandExecution/outputDelta", itemId="cmd-1", delta="1 passed\n")
        proc.turn_event("item/completed", item={"id": "cmd-1", "type": "commandExecution", "command": "pytest -q", "exitCode": 0, "durationMs": 45, "aggregatedOutput": "1 passed"})
        proc.turn_event("item/completed", item={"id": "mcp-1", "type": "mcpToolCall", "server": "arxiv", "tool": "search", "status": "completed", "result": "ok", "durationMs": 18})
        proc.turn_event("item/completed", item={"id": "fc-1", "type": "fileChange", "status": "completed", "changes": [{"path": "a.py"}]})
        proc.turn_event("item/completed", item={"id": "ws-1", "type": "webSearch", "query": "KV cache", "results": [{"url": "https://a"}]})
        proc.turn_event("item/completed", item={"id": "sa-1", "type": "collabAgentToolCall", "tool": "research", "model": "sonnet", "status": "completed"})
        proc.complete(items=[{"id": "r-1", "type": "reasoning", "summary": ["先查配置", "再给结论"]}, {"type": "agentMessage", "text": "完成"}])

    handlers["turn/start"] = on_turn
    chunks = list(_turn(pool))
    steps = [c["execution_step"] for c in chunks if c.get("execution_step")]
    ids = [s["id"] for s in steps]
    assert "cli_mcp_start:zotero" in ids
    assert "cli_turn:turn-1" in ids
    assert "cli_safety_buffering" in ids
    assert "cli_model_reroute" in ids
    assert "cli_plan" in ids
    assert "cli_item:cmd-1" in ids
    assert "cli_item:mcp-1" in ids
    assert "cli_item:fc-1" in ids
    assert "cli_item:ws-1" in ids
    assert "cli_item:sa-1" in ids
    cmd_start = next(s for s in steps if s["id"] == "cli_item:cmd-1" and s["status"] == "running")
    assert "secret_tok_123456" not in cmd_start["detail"]
    assert "Bearer [REDACTED]" in cmd_start["detail"]
    assert "".join(c["thinking"] for c in chunks) == "先查配置\n再给结论"
    assert "".join(c["text"] for c in chunks) == "完成"


def test_app_server_summary_part_added_separates_streamed_reasoning(pool, stdio):
    handlers, _ = stdio

    def on_turn(proc, msg):
        proc.start_turn(msg)
        proc.turn_event("item/reasoning/summaryTextDelta", itemId="r1", delta="第一段")
        proc.turn_event("item/reasoning/summaryPartAdded", itemId="r1")
        proc.turn_event("item/reasoning/summaryTextDelta", itemId="r1", delta="第二段")
        proc.complete(items=[{"id": "r1", "type": "reasoning", "summary": ["第一段", "第二段"]}])

    handlers["turn/start"] = on_turn
    chunks = list(_turn(pool))
    assert "".join(c["thinking"] for c in chunks) == "第一段\n\n第二段"
