"""M12 MiniMax 传输、搜索与默认客户端回归。进程及 stdio 均由测试模拟。"""
from __future__ import annotations

import io
import json
import threading
from contextlib import closing
from pathlib import Path
from queue import Queue

import pytest

from core import cli_agents as cli
from core import minimax_acp as acp
from core.academic_prompts import RESEARCH_ASSISTANT_IDENTITY_PROMPT


MODEL_OPTIONS = [{
    "id": "model",
    "currentValue": "m:minimax:MiniMax-M3.1-Flash:v:thinking",
    "options": [{"value": value} for value in (
        "m:minimax:MiniMax-M3.1-Flash:v:", "m:minimax:MiniMax-M3.1-Flash:v:thinking",
        "m:minimax:MiniMax-M3:v:thinking", "m:minimax:MiniMax-M3:v:",
    )],
}]
RAW_USAGE = {"inputTokens": 11, "outputTokens": 7, "cachedReadTokens": 5, "totalTokens": 20}


class _OutputPipe:
    def __init__(self):
        self.lines = Queue()
        self.closed = False

    def __iter__(self):
        return iter(self.lines.get, None)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class _InputPipe(io.BytesIO):
    def __init__(self, receive):
        super().__init__()
        self.receive = receive

    def write(self, data):
        self.receive(data)
        return len(data)


class _Process:
    def __init__(self, receive):
        self.stdin = _InputPipe(receive)
        self.stdout = _OutputPipe()
        self.stderr = io.BytesIO()
        self.returncode = None
        self.stopped = threading.Event()

    def output(self, payload):
        self.stdout.lines.put((json.dumps(payload) + "\n").encode())

    def finish(self, code=0):
        self.returncode = code
        self.stdout.lines.put(None)
        self.stopped.set()

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        assert self.stopped.wait(timeout)
        return self.returncode


class _ACPProcess(_Process):
    def __init__(self, on_prompt):
        super().__init__(self.receive)
        self.on_prompt = on_prompt
        self.methods = []
        self.messages = []
        self.sessions = 0
        self.prompt_id = None

    def reply(self, request_id, result):
        self.output({"jsonrpc": "2.0", "id": request_id, "result": result})

    def update(self, sid, kind, **fields):
        self.output({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": sid, "update": {"sessionUpdate": kind, **fields},
        }})

    def request_permission(self, sid, request_id, name, method="session/request_permission"):
        self.output({"jsonrpc": "2.0", "method": method, "id": request_id, "params": {
            "sessionId": sid, "toolCall": {"name": name, "title": "web_search"},
            "options": [
                {"optionId": "always", "kind": "allow_always"},
                {"optionId": "once", "kind": "allow_once"},
            ],
        }})

    def receive(self, data):
        msg = json.loads(data)
        self.messages.append(msg)
        method = msg.get("method")
        if method is None:
            return
        self.methods.append(method)
        request_id = msg.get("id")
        if method == "initialize":
            self.reply(request_id, {"protocolVersion": 1})
        elif method == "session/new":
            self.sessions += 1
            self.reply(request_id, {"sessionId": f"session-{self.sessions}", "configOptions": MODEL_OPTIONS})
        elif method in ("session/set_config_option", "session/close"):
            self.reply(request_id, {})
        elif method == "session/prompt":
            self.prompt_id = request_id
            self.on_prompt(self, msg["params"]["sessionId"])
        elif method == "session/cancel":
            self.reply(self.prompt_id, {"stopReason": "cancelled"})

    def complete(self, stop_reason="end_turn"):
        self.reply(self.prompt_id, {"stopReason": stop_reason, "usage": RAW_USAGE})


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path):
    def unexpected_process(*_args, **_kwargs):
        pytest.fail("测试必须模拟 MiniMax 子进程")

    monkeypatch.setattr(cli.subprocess, "Popen", unexpected_process)
    monkeypatch.setattr(cli, "_kill_process_group", lambda proc: proc.finish(-15))
    monkeypatch.setattr(cli, "_stagger_minimax_launch", lambda: None)
    monkeypatch.setattr(cli, "find_agent_binary", lambda _provider: "/fixtures/mcode")
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("RA_MINIMAX_TRANSPORT", "auto")
    monkeypatch.delenv("RA_MINIMAX_ACP_DISABLE", raising=False)
    monkeypatch.setenv("RA_DISABLE_USAGE_ANALYTICS", "1")
    with acp._SEARCH_LOCK:
        acp._SEARCH_CACHE.clear()


@pytest.fixture
def pool(monkeypatch):
    with closing(acp.MiniMaxACPPool()) as instance:
        monkeypatch.setattr(acp, "_POOL", instance)
        yield instance


def _mock_acp(monkeypatch, on_prompt, *, system_prompt=RESEARCH_ASSISTANT_IDENTITY_PROMPT):
    processes = []

    def launch(cmd, **kwargs):
        prompt_file = Path(kwargs["cwd"]) / "system_prompt.txt"
        assert cmd == ["/fixtures/mcode", "acp", "--system-prompt-file", str(prompt_file)]
        assert prompt_file.read_bytes() == system_prompt.encode("utf-8")
        assert kwargs["start_new_session"] == (acp.os.name != "nt")
        process = _ACPProcess(on_prompt)
        process.cwd = kwargs["cwd"]
        processes.append(process)
        return process

    monkeypatch.setattr(acp.subprocess, "Popen", launch)
    return processes


def test_acp_worker_can_use_an_explicit_startup_prompt(monkeypatch):
    prompt = "独立 ACP 测试提示。"
    processes = _mock_acp(monkeypatch, lambda proc, _sid: proc.complete(), system_prompt=prompt)
    with closing(acp._ACPWorker("/fixtures/mcode", system_prompt=prompt)) as worker:
        assert worker.alive()
        file = Path(worker.directory.name) / "system_prompt.txt"
        assert file.is_file()
    assert not file.exists()
    assert processes[0].stopped.is_set()


@pytest.mark.parametrize("model", [
    "minimax-m3.1flash", "m3.1flash", "minimax/MiniMax-M3.1Flash",
    " MiniMax/M3 _1.Flash ",
])
def test_minimax_model_aliases_resolve_in_exec_acp_and_tasks(monkeypatch, tmp_path, model):
    canonical = "minimax/MiniMax-M3.1-Flash"
    assert cli.normalize_minimax_model(model, available=[]) == canonical
    assert cli.CLIAgentClient("minimax_code", model=model).model == canonical
    assert acp._model_option(MODEL_OPTIONS, model.strip(), False) == "m:minimax:MiniMax-M3.1-Flash:v:thinking"

    commands = []

    def fake_run(cmd, **_kwargs):
        commands.append(cmd)
        return 0, "完成", "", False

    monkeypatch.setattr(cli, "_run_subprocess", fake_run)
    list(cli._iter_minimax_exec("/fixtures/mcode", "任务", model=model, effort="low", timeout=1,
                                stream_control=None, cancel_event=None))
    assert cli.run_agent_task("minimax_code", "任务", model=model, workdir=tmp_path, track_usage=False)["ok"]
    assert len(commands) == 2
    assert all(cmd[cmd.index("--model") + 1] == canonical for cmd in commands)
    assert commands[0][commands[0].index("--effort") + 1] == "low"


@pytest.mark.parametrize("model", ["MiniMax-M3.1", "MiniMax-Unknown", "custom/m3.1flash"])
def test_minimax_unknown_models_are_preserved(model):
    assert cli.normalize_minimax_model(f" {model} ", available=[]) == model
    assert cli.CLIAgentClient("minimax_code", model=model).custom_model == model
    assert acp._model_option(MODEL_OPTIONS, model, False) is None


def test_minimax_exact_match_precedes_ambiguous_alias():
    model = "MiniMax-M3.1-Flash"
    alternate = "MiniMax-M3_1Flash"
    available = [f"minimax/{alternate}", f"minimax/{model}", f"MINIMAX/{model.upper()}"]
    config = [{"id": "model", "options": [*MODEL_OPTIONS[0]["options"], {"value": f"m:minimax:{alternate}:v:"}]}]
    assert cli.normalize_minimax_model(model, available) == model
    assert cli.normalize_minimax_model("m3.1flash", available) == "m3.1flash"
    assert cli.normalize_minimax_model("m3.1flash", available[1:]) == f"minimax/{model}"
    assert cli.normalize_minimax_model("m4-fast", ["minimax/MiniMax-M4-Fast"]) == "minimax/MiniMax-M4-Fast"
    assert cli.normalize_minimax_model(cli.CLI_AGENT_SPECS["minimax_code"]["default_model"], []) == ""
    assert acp._model_option(config, model.upper(), False) == f"m:minimax:{model}:v:thinking"
    assert acp._model_option(config, "m3.1flash", False) is None


def test_acp_reuses_process_streams_before_receipt_and_closes_fresh_sessions(monkeypatch, pool):
    def on_prompt(proc, sid):
        proc.request_permission(sid, "deny-web", "web_search")
        proc.update("old-session", "agent_message_chunk", content={"text": "残留"})
        proc.update(sid, "agent_thought_chunk", content={"text": "思考"})
        proc.update(sid, "agent_message_chunk", content={"text": "结论"})

    processes = _mock_acp(monkeypatch, on_prompt)
    client = cli.CLIAgentClient("minimax_code", model="MiniMax-M3.1-Flash")
    for system in (RESEARCH_ASSISTANT_IDENTITY_PROMPT, RESEARCH_ASSISTANT_IDENTITY_PROMPT + "\n\n逐条核查"):
        with closing(client.iter_chat_full(system, "usr", thinking=False)) as stream:
            assert next(stream)["thinking"] == "思考"
            assert next(stream)["text"] == "结论"
            processes[0].complete("max_tokens")
            done = next(stream)
            assert done["done"] and done["truncated"]
            assert next(stream, None) is None
        usage = done["usage"]
        assert usage["input_tokens"] == usage["prompt_tokens"] == 11
        assert usage["output_tokens"] == usage["completion_tokens"] == 7
        assert usage["total_tokens"] == 20
        assert usage["prompt_tokens_details"] == {"cached_tokens": 5}

    proc, = processes
    prompts = [m["params"]["prompt"][0]["text"] for m in proc.messages if m.get("method") == "session/prompt"]
    assert prompts == ["usr", "[Task Guidance]\n逐条核查\n\n[User Request]\nusr"]
    assert proc.methods.count("initialize") == 1
    assert proc.methods.count("session/new") == proc.methods.count("session/close") == 2
    assert proc.messages[0]["params"] == {
        "protocolVersion": 1, "clientCapabilities": {},
        "clientInfo": {"name": "research-assistant", "version": "1.0"},
    }
    sessions = [m["params"] for m in proc.messages if m.get("method") == "session/new"]
    assert all(not s["mcpServers"] and Path(s["cwd"]).parent == Path(proc.cwd) for s in sessions)
    assert len({s["cwd"] for s in sessions}) == 2
    assert not any(Path(s["cwd"]).exists() for s in sessions)
    settings = [(m["params"]["configId"], m["params"]["value"])
                for m in proc.messages if m.get("method") == "session/set_config_option"]
    assert settings == [
        ("permissionMode", "default"), ("model", "m:minimax:MiniMax-M3.1-Flash:v:thinking"),
        ("thinkingEffort", "low"),
    ] * 2
    denials = [m["result"] for m in proc.messages if m.get("id") == "deny-web"]
    assert denials == [{"outcome": {"outcome": "cancelled"}}] * 2


@pytest.mark.parametrize(("thinking", "requested", "expected"), [
    (False, None, "low"), (False, "default", "low"),
    (True, "default", "default"), (None, "medium", "medium"),
    (False, "high", "high"), (True, "xhigh", "xhigh"), (False, "max", "max"), (None, "low", "low"),
])
def test_blocking_chat_forwards_effort_to_acp_and_exec(monkeypatch, pool, thinking, requested, expected):
    def on_prompt(proc, sid):
        proc.update(sid, "agent_message_chunk", content={"text": "正文"})
        proc.complete()

    processes = _mock_acp(monkeypatch, on_prompt)
    client = cli.CLIAgentClient("minimax_code", model="minimax/MiniMax-M3")
    kwargs = dict(thinking=thinking, reasoning_effort=requested)
    out = client.chat_full("s", "u", **kwargs)
    assert out["text"] == "正文"
    settings = {m["params"]["configId"]: m["params"]["value"] for m in processes[0].messages
                if m.get("method") == "session/set_config_option"}
    assert settings["thinkingEffort"] == expected
    if thinking is False:
        assert settings["model"] == "m:minimax:MiniMax-M3:v:"

    commands = []

    def fake_run(cmd, **_kwargs):
        commands.append(cmd)
        return 0, "<think>plan</think>conclusion", "", False

    monkeypatch.setattr(cli, "_run_subprocess", fake_run)
    out = client.chat_full("s", "u", **kwargs)
    assert (out["text"], out["thinking"]) == ("conclusion", "plan")
    assert "--effort" not in commands[0]
    flash_client = cli.CLIAgentClient("minimax_code", model="minimax/MiniMax-M3.1-Flash")
    out_flash = flash_client.chat_full("s", "u", **kwargs)
    assert (out_flash["text"], out_flash["thinking"]) == ("conclusion", "plan")
    assert commands[1][commands[1].index("--effort") + 1] == expected
    assert processes[0].sessions == 1


@pytest.mark.parametrize("cancel_using", ["event", "control", "close", "event_then_close"])
def test_acp_native_cancel_and_close(monkeypatch, pool, cancel_using):
    def on_prompt(proc, sid):
        proc.update(sid, "agent_message_chunk", content={"text": "开始"})

    processes = _mock_acp(monkeypatch, on_prompt)
    cancelled = threading.Event()

    class Control:
        is_cancelled = cancelled.is_set

    options = {"cancel_event": cancelled} if cancel_using.startswith("event") else {"stream_control": Control()}
    with closing(pool.iter_prompt("/fixtures/mcode", "prompt", **options)) as output:
        assert next(output)["text"] == "开始"
        if cancel_using != "close":
            cancelled.set()
        if cancel_using.endswith("close"):
            output.close()
        else:
            with pytest.raises(StopIteration) as completion:
                next(output)
            assert completion.value.value["stopReason"] == "cancelled"
    assert processes[0].methods[-2:] == ["session/cancel", "session/close"]
    assert "model" not in [m["params"].get("configId") for m in processes[0].messages if "params" in m]


def test_acp_breakage_recycles_and_falls_back_before_any_output(monkeypatch, pool):
    def on_prompt(proc, sid):
        if len(processes) == 1:
            proc.finish(1)
        else:
            proc.update(sid, "agent_message_chunk", content={"text": "ACP"})
            proc.complete()

    processes = _mock_acp(monkeypatch, on_prompt)

    def fallback(cmd, *, cwd, prompt, **_kwargs):
        assert cmd[1] == "exec"
        prompt_file = Path(cwd) / "system_prompt.txt"
        assert cmd[-2:] == ["--system-prompt-file", str(prompt_file)]
        assert prompt_file.read_text(encoding="utf-8") == RESEARCH_ASSISTANT_IDENTITY_PROMPT + "\n\ns"
        assert prompt == "u"
        yield json.dumps({"type": "exec.completed", "result": {"output": "回退"}})
        return 0, "", False

    monkeypatch.setattr(cli, "_stream_subprocess", fallback)
    client = cli.CLIAgentClient("minimax_code")
    assert client.chat(RESEARCH_ASSISTANT_IDENTITY_PROMPT + "\n\ns", "u") == "回退"
    assert client.chat("s", "u") == "ACP"
    assert len(processes) == 2


def test_acp_failure_after_first_delta_does_not_mix_transports(monkeypatch, pool):
    def on_prompt(proc, sid):
        proc.update(sid, "agent_message_chunk", content={"text": "部分输出"})
        proc.output({"jsonrpc": "2.0", "id": proc.prompt_id, "error": {"code": -32603}})

    processes = _mock_acp(monkeypatch, on_prompt)
    monkeypatch.setattr(cli, "_stream_subprocess", lambda *a, **kw: pytest.fail("流中途不得拼接新回复"))
    with closing(cli.CLIAgentClient("minimax_code").iter_chat_full("s", "u")) as stream:
        assert next(stream)["text"] == "部分输出"
        with pytest.raises(RuntimeError, match="-32603"):
            next(stream)
    assert processes[0].stopped.is_set()
    assert processes[0].methods[-1] == "session/close"


@pytest.mark.parametrize(("message", "data", "category"), [
    ("已达到 Token Plan 用量上限 (2056)", "too many requests", "quota_exhausted"),
    ("执行失败", {"detail": "unknown model private-acp-diagnostic", "extra": 42}, "invalid_model"),
    ("执行失败", "too many requests private-acp-diagnostic", "rate_limited"),
])
def test_acp_error_keeps_rpc_code_and_safe_category(monkeypatch, pool, message, data, category):
    def on_prompt(proc, sid):
        proc.update(sid, "agent_message_chunk", content={"text": "部分输出"})
        proc.output({"jsonrpc": "2.0", "id": proc.prompt_id, "error": {
            "code": -32603, "message": f"{message} private-acp-diagnostic", "data": data,
        }})

    _mock_acp(monkeypatch, on_prompt)
    with closing(cli.CLIAgentClient("minimax_code").iter_chat_full("s", "u")) as stream:
        assert next(stream)["text"] == "部分输出"
        with pytest.raises(RuntimeError) as exc:
            next(stream)
    assert str(exc.value) == f"MiniMax ACP session/prompt 失败（错误码 -32603）：{category}"


def test_pool_wait_times_out_without_exceeding_worker_limit(monkeypatch):
    def on_prompt(proc, sid):
        proc.update(sid, "agent_message_chunk", content={"text": "开始"})

    processes = _mock_acp(monkeypatch, on_prompt)
    with closing(acp.MiniMaxACPPool(max_workers=1)) as instance:
        with closing(instance.iter_prompt("/fixtures/mcode", "first")) as first:
            assert next(first)["text"] == "开始"
            with pytest.raises(TimeoutError, match="等待 MiniMax ACP"):
                next(instance.iter_prompt("/fixtures/mcode", "second", timeout=0.01))
            assert len(processes) == 1
            processes[0].complete()
            assert list(first) == []
        with closing(instance.iter_prompt("/fixtures/mcode", "third")) as third:
            assert next(third)["text"] == "开始"
            assert len(processes) == 1


def test_acp_idle_ttl_reaps_worker_without_a_new_call(monkeypatch):
    processes = _mock_acp(monkeypatch, lambda proc, _sid: proc.complete())
    with closing(acp.MiniMaxACPPool(idle_ttl=0.01)) as instance:
        assert not list(instance.iter_prompt("/fixtures/mcode", "prompt"))
        assert processes[0].stopped.wait(2)


def test_exec_fallback_yields_live_deltas_and_preserves_usage(monkeypatch):
    monkeypatch.setenv("RA_MINIMAX_TRANSPORT", "acp")
    monkeypatch.setenv("RA_MINIMAX_ACP_DISABLE", "1")
    stdin = []

    def on_input(prompt):
        stdin.append(prompt)
        proc.output({"type": "item.started", "item": {"id": "r", "type": "reasoning", "contentDelta": "想"}})
        proc.output({"type": "item.updated", "item": {"id": "a", "type": "agent_message", "contentDelta": "A"}})

    proc = _Process(on_input)

    def launch(cmd, *, cwd, **_kwargs):
        prompt_file = Path(cwd) / "system_prompt.txt"
        assert cmd == [
            "/fixtures/mcode", "exec", "--input", "-", "--mode", "lightweight", "--permission", "off",
            "--max-steps", "1", "--output-format", "stream-json", "--timeout", "240s", "--effort", "xhigh",
            "--system-prompt-file", str(prompt_file),
        ]
        assert prompt_file.read_text(encoding="utf-8") == RESEARCH_ASSISTANT_IDENTITY_PROMPT + "\n\ns"
        return proc

    monkeypatch.setattr(cli.subprocess, "Popen", launch)
    client = cli.CLIAgentClient("minimax_code")
    with closing(client.iter_chat_full("s", "u", reasoning_effort="xhigh")) as stream:
        assert next(stream)["thinking"] == "想"
        assert next(stream)["text"] == "A"
        assert not proc.stopped.is_set()
        proc.output({"type": "item.completed", "item": {"id": "r", "type": "reasoning", "content": "想"}})
        proc.output({"type": "item.completed", "item": {"id": "a", "type": "agent_message", "content": "AB"}})
        proc.output({"type": "turn.completed", "usage": {
            "inputTokens": 11, "outputTokens": 7, "cacheReadTokens": 5, "totalTokens": 20,
        }, "model": {"providerId": "minimax", "modelId": "MiniMax-M3.1-Flash"}})
        proc.output({"type": "exec.completed", "result": {"output": "AB"}})
        proc.finish()
        tail = list(stream)
    assert len(tail) == 2 and tail[0]["text"] == "B"
    assert tail[1]["reported_model"] == "minimax/MiniMax-M3.1-Flash"
    assert tail[1]["usage"]["total_tokens"] == 20
    assert tail[1]["usage"]["cache_read_tokens"] == 5
    assert stdin == [b"u"]


def test_patched_subprocess_ndjson_retries_sqlite_lock(monkeypatch):
    success = "\n".join(json.dumps(event) for event in [
        {"type": "item.completed", "item": {"type": "agent_message", "content": "完成"}},
        {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 2}},
    ])
    replies = iter([(1, "", "database is locked", False), (0, success, "", False)])
    monkeypatch.setattr(cli, "_run_subprocess", lambda *_, **__: next(replies))
    monkeypatch.setattr(cli.random, "uniform", lambda *_: -1.2)
    client = cli.CLIAgentClient("minimax_code")
    result = client.chat_full("s", "u")
    assert result["text"] == "完成"
    assert result["usage"]["prompt_tokens"] == 3
    assert result["usage"]["completion_tokens"] == 2


@pytest.mark.parametrize("source", ["turn", "receipt", "both"])
def test_exec_quota_error_is_safe_and_does_not_retry_as_a_lock(monkeypatch, source):
    monkeypatch.setenv("RA_MINIMAX_TRANSPORT", "exec")
    raw = "已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056) private-exec-diagnostic"
    error = {"category": "runtime", "message": raw, "retryable": True}
    calls = []

    def fail(cmd, **_kwargs):
        calls.append(cmd)
        if source in ("turn", "both"):
            yield json.dumps({"schemaVersion": 1, "sequence": 4, "type": "turn.failed", "status": "failed", "error": error})
        if source in ("receipt", "both"):
            yield json.dumps({"schemaVersion": 1, "sequence": 5, "type": "exec.completed", "result": {
                "schemaVersion": 1, "type": "exec.result", "status": "failed", "error": error,
                "requestedModel": {"providerId": "minimax", "modelId": "minimax-m3.1flash"},
                "usageSource": "unavailable", "usageIncomplete": True, "durationMs": 639,
            }})
        stderr = f"mcode exec failed: The run failed: {raw}." if source == "both" else ""
        return 4, f"{stderr} Retry after the connection recovers.", False

    monkeypatch.setattr(cli, "_stream_subprocess", fail)
    monkeypatch.setattr(cli.time, "sleep", lambda *_: pytest.fail("额度用尽时不得自动重试"))
    stream = cli.CLIAgentClient("minimax_code").iter_chat_full("s", "u")
    with pytest.raises(RuntimeError) as exc:
        next(stream)
    assert str(exc.value) == "MiniMax Code 调用失败（退出码 4）：quota_exceeded：模型服务额度已用尽"
    assert len(calls) == 1


def test_exec_unknown_failure_keeps_original_safe_message(monkeypatch):
    monkeypatch.setattr(cli, "_run_subprocess", lambda *_, **__: (4, "private-stdout", "private-stderr", False))
    stream = cli.CLIAgentClient("minimax_code").iter_chat_full("s", "u")
    with pytest.raises(RuntimeError) as exc:
        next(stream)
    assert str(exc.value) == "MiniMax Code 调用失败（退出码 4）"


def test_probe_reads_only_model_lists(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(cli.subprocess, "check_output", lambda *_args, **_kwargs: b"0.8.0\n")
    config = tmp_path / ".minimax" / "config.yaml"
    config.parent.mkdir()
    config.write_text(
        "model_order: ['MiniMax-M3.1-Flash', minimax/MiniMax-M3]\n"
        "whitelist:\n  - MiniMax-M3\n  - MiniMax-M2.7\n"
        "ignored:\n  - MiniMax-NotAListedModel\n", encoding="utf-8",
    )
    info = cli.probe_agent("minimax_code")
    assert info["version"] == "0.8.0"
    assert info["models"] == 3
    assert info["model_names"] == ["minimax/MiniMax-M3.1-Flash", "minimax/MiniMax-M3", "minimax/MiniMax-M2.7"]


def _raw_search(url):
    return {"content": [{"type": "text", "text": json.dumps({"results": [
        {"title": "原始标题", "link": url, "snippet": "原始摘要", "source": "来源", "content": "正文"},
        {"title": "无效链接", "link": "file:///not-a-result"},
    ]})}]}


def test_acp_search_only_approves_web_tools_and_caches_verified_rows(monkeypatch, pool):
    def on_prompt(proc, sid):
        for tool in ("web_search", "web_fetch", "shell"):
            proc.request_permission(sid, f"permission-{tool}", tool)
        proc.request_permission("wrong-session", "wrong-session", "web_search")
        proc.request_permission(sid, "write-text", "web_search", method="fs/write_text_file")
        proc.update(sid, "agent_message_chunk", content={"text": json.dumps(_raw_search("https://unverified.test"))})
        proc.update(sid, "tool_call", toolCallId="1", name="web_search")
        proc.update(sid, "tool_call_update", toolCallId="1", status="completed",
                    rawOutput=_raw_search("https://verified.test/r"))
        proc.update(sid, "tool_call", toolCallId="2", name="web_fetch")
        proc.update(sid, "tool_call_update", toolCallId="2", status="completed",
                    rawOutput=_raw_search("https://different-tool.test/r"))
        proc.complete()

    processes = _mock_acp(monkeypatch, on_prompt)
    result = acp.minimax_acp_web_search("  Transformer  ", max_results=2)
    assert result == [{"url": "https://verified.test/r", "title": "原始标题", "snippet": "原始摘要",
                       "source": "来源", "content": "正文"}]
    result[0]["url"] = "mutated"
    assert acp.minimax_acp_web_search("transformer", max_results=2)[0]["url"] == "https://verified.test/r"
    proc, = processes
    assert proc.sessions == 1
    replies = {m["id"]: m["result"]["outcome"] for m in proc.messages if "result" in m}
    assert replies["permission-web_search"] == replies["permission-web_fetch"] == {
        "outcome": "selected", "optionId": "once",
    }
    assert replies["permission-shell"] == replies["wrong-session"] == replies["write-text"] == {
        "outcome": "cancelled",
    }
    prompt = next(m["params"]["prompt"][0]["text"] for m in proc.messages if m.get("method") == "session/prompt")
    assert '"query": "Transformer", "count": 2' in prompt


def test_web_exec_fallback_uses_tool_output_only(monkeypatch):
    urls = ("https://assistant-prose.test", "https://wrong-tool.test", "https://verified.test")
    calls = []

    def fallback(cmd, **_kwargs):
        calls.append(cmd)
        return 0, "\n".join(json.dumps(event) for event in [
            {"type": "exec.completed", "result": {"output": json.dumps(_raw_search(urls[0]))}},
            *({"type": "item.completed", "item": {"type": "tool_call", "toolCall": {
                "name": name, "output": _raw_search(url),
            }}} for name, url in zip(("other_tool", "web_search"), urls[1:])),
        ]), "", False

    monkeypatch.setattr(cli, "_run_subprocess", fallback)
    assert [row["url"] for row in acp.minimax_acp_web_search("search query", timeout=3.5)] == [urls[-1]]
    assert calls[0][1:] == [
        "exec", "--input", "-", "--mode", "standard", "--permission", "full", "--effort", "low",
        "--max-steps", "2", "--output-format", "stream-json", "--timeout", "3500ms",
    ]


def test_skills_router_and_orchestrator_use_injected_client(monkeypatch):
    from agents.orchestrator import Orchestrator
    from skills import email_draft, router, translate

    calls = []

    class Client:
        def __bool__(self):
            return False

        def chat_full(self, system, user, **kwargs):
            calls.append(kwargs)
            if user == "路由":
                return {"text": '{"selected_skill": null}'}
            if "points" in user:
                return {"text": '{"subject":"邮件","body":"正文"}'}
            return {"text": "翻译"}

    client = Client()
    monkeypatch.setattr(router, "_CLIENT_FACTORY", lambda: client)
    assert Orchestrator().llm is client
    assert Orchestrator(llm_client=client).llm is client
    assert translate.run(translate.TranslateInput("body", "zh")).result["text"] == "翻译"
    assert email_draft.run(email_draft.EmailDraftInput(points=["draft"])).result["body"] == "正文"
    assert router.SkillRouter(llm_client=client).plan("路由")["source"] == "llm"
    assert all(call["thinking"] is False and call["reasoning_effort"] == "low" for call in calls)
    assert calls[-1]["max_tokens"] == 512


def test_workflow_forwards_optional_effort_and_keeps_truncation_and_duck_typing():
    from workflows.engine import _llm_prompt

    class Full:
        def chat_full(self, system, user, *, reasoning_effort):
            assert (system, user, reasoning_effort) == ("s", "u", "high")
            return {"text": "产出", "truncated": True, "output_tokens": 512, "max_tokens": 512}

    class Minimal:
        def chat(self, prompt):
            return prompt

    text, meta = _llm_prompt(Full(), "s", "u", thinking=True, reasoning_effort="high")
    assert text == "产出"
    assert meta == {"truncated": True, "output_tokens": 512, "max_tokens": 512}
    assert _llm_prompt(Minimal(), "s", "u", thinking=False, reasoning_effort="low") == ("u", {})
