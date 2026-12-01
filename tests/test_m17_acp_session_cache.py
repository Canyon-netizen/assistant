"""M17 粘性 ACP 会话的离线协议回归。"""
import logging
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from core import cli_agents as cli
from core import minimax_acp as acp
from core import usage_analytics
from tests.test_m12_minimax_engine import _ACPProcess, _mock_acp


BINARY = "/fixtures/mcode"
KEY = "conversation-a"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(cli, "find_agent_binary", lambda _: BINARY)
    monkeypatch.setattr(cli, "_kill_process_group", lambda proc: proc.finish(-15))
    monkeypatch.setattr(cli, "_stagger_minimax_launch", lambda: None)
    monkeypatch.setattr(cli, "_stream_subprocess", lambda *args, **kwargs: pytest.fail("意外回退到 exec"))
    monkeypatch.setenv("RA_MINIMAX_TRANSPORT", "acp")
    monkeypatch.delenv("RA_MINIMAX_ACP_DISABLE", raising=False)
    monkeypatch.setenv("RA_DISABLE_USAGE_ANALYTICS", "1")


@pytest.fixture
def pool(monkeypatch):
    with closing(acp.MiniMaxACPPool(max_workers=2)) as instance:
        monkeypatch.setattr(acp, "_POOL", instance)
        yield instance


def _params(proc, method):
    return [msg["params"] for msg in proc.messages if msg.get("method") == method]


def _ids(proc, method):
    return [params["sessionId"] for params in _params(proc, method)]


def _reply(proc, sid):
    proc.update(sid, "agent_message_chunk", content={"text": "正文"})
    if _params(proc, "session/prompt")[-1]["prompt"][0]["text"] != "hold":
        proc.complete()


def _error(proc, request_id, code, **fields):
    proc.output({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, **fields}})


def test_empty_key_keeps_fresh_sessions(monkeypatch, pool):
    processes = _mock_acp(monkeypatch, _reply)
    assert pool.prompt_full(BINARY, "one", session_key="")["text"] == "正文"
    assert pool.prompt_full(BINARY, "two")["text"] == "正文"
    proc, = processes
    assert _ids(proc, "session/prompt") == _ids(proc, "session/close") == ["session-1", "session-2"]
    directories = {Path(params["cwd"]) for params in _params(proc, "session/new")}
    assert len(directories) == 2
    assert not any(path.exists() for path in directories)


def test_three_turns_prefer_older_matching_worker(monkeypatch, pool):
    processes = _mock_acp(monkeypatch, _reply)
    with closing(acp.prompt_stream(BINARY, "hold", session_key=KEY)) as first:
        assert next(first)["text"] == "正文"
        with closing(pool.prompt_stream(BINARY, "hold", session_key="conversation-b")) as other:
            assert next(other)["text"] == "正文"
            alpha, beta = processes
            alpha.complete()
            assert list(first) == []
            beta.complete()
            assert list(other) == []

    assert acp.prompt_full(BINARY, "second", session_key=KEY)["text"] == "正文"
    assert pool.prompt_full(BINARY, "third", session_key=KEY)["stopReason"] == "end_turn"
    assert alpha.sessions == beta.sessions == 1
    assert _ids(alpha, "session/prompt") == ["session-1"] * 3
    assert _ids(beta, "session/prompt") == ["session-1"]
    assert alpha.methods.count("session/set_config_option") == 1
    assert "session/close" not in alpha.methods + beta.methods
    assert Path(_params(alpha, "session/new")[0]["cwd"]).is_dir()


def test_unkeyed_request_between_turns_closes_only_its_own_session(monkeypatch, pool):
    processes = _mock_acp(monkeypatch, _reply)
    pool.prompt_full(BINARY, "first", session_key=KEY)
    pool.prompt_full(BINARY, "independent")
    pool.prompt_full(BINARY, "follow-up", session_key=KEY)
    proc, = processes
    assert _ids(proc, "session/prompt") == ["session-1", "session-2", "session-1"]
    assert _ids(proc, "session/close") == ["session-2"]


@pytest.mark.parametrize("change", ["key", "model", "effort", "thinking", "max_turns", "idle_ttl"])
def test_config_or_retention_limit_replaces_session(monkeypatch, pool, change):
    processes = _mock_acp(monkeypatch, _reply)
    options = {"session_key": KEY, "model": "MiniMax-M3", "thinking": False, "effort": "low"}
    assert pool.prompt_full(BINARY, "first", **options)["text"] == "正文"
    if change == "max_turns":
        monkeypatch.setattr(acp, "STICKY_MAX_TURNS", 1)
    elif change == "idle_ttl":
        worker, = pool._workers
        worker._sticky_last_used -= acp.STICKY_IDLE_TTL
    else:
        option, value = {
            "key": ("session_key", "conversation-b"), "model": ("model", "MiniMax-M3.1-Flash"),
            "effort": ("effort", "high"), "thinking": ("thinking", True),
        }[change]
        options[option] = value
    assert pool.prompt_full(BINARY, "second", **options)["text"] == "正文"
    proc, = processes
    assert _ids(proc, "session/prompt") == ["session-1", "session-2"]
    assert _ids(proc, "session/close") == ["session-1"]
    lifecycle = [method for method in proc.methods if method in ("session/new", "session/close")]
    assert lifecycle == ["session/new", "session/close", "session/new"]
    old, new = (Path(params["cwd"]) for params in _params(proc, "session/new"))
    assert not old.exists() and new.is_dir()


def test_worker_checks_explicit_working_directory(monkeypatch, tmp_path):
    processes = _mock_acp(monkeypatch, _reply)
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    with closing(acp._ACPWorker(BINARY)) as worker:
        for cwd in (first, first, second):
            events = list(worker.iter_prompt(
                "prompt", cwd=str(cwd), deadline=time.monotonic() + 5, model="", thinking=None,
                effort=None, cancelled=lambda: False, allow_web_search=False, session_key=KEY,
            ))
            assert events[0]["text"] == "正文"
        proc, = processes
        assert _ids(proc, "session/prompt") == ["session-1", "session-1", "session-2"]
        assert _ids(proc, "session/close") == ["session-1"]
    assert first.is_dir() and second.is_dir()


@pytest.mark.parametrize("cancel_using", ["event", "close"])
def test_cancel_clears_sticky_session(monkeypatch, pool, cancel_using):
    processes = _mock_acp(monkeypatch, _reply)
    cancelled = threading.Event()
    assert pool.prompt_full(BINARY, "first", session_key=KEY)["text"] == "正文"
    worker, = pool._workers
    with closing(pool.prompt_stream(BINARY, "hold", session_key=KEY, cancel_event=cancelled)) as stream:
        assert next(stream)["text"] == "正文"
        if cancel_using == "event":
            cancelled.set()
            with pytest.raises(StopIteration) as done:
                next(stream)
            assert done.value.value["stopReason"] == "cancelled"
        else:
            stream.close()
    proc, = processes
    assert proc.methods[-2:] == ["session/cancel", "session/close"]
    assert worker._sticky_key == worker._sticky_sid == ""
    assert not Path(_params(proc, "session/new")[0]["cwd"]).exists()
    assert pool.prompt_full(BINARY, "third", session_key=KEY)["text"] == "正文"
    assert _ids(proc, "session/prompt") == ["session-1", "session-1", "session-2"]


@pytest.mark.parametrize("retry_succeeds", [True, False])
def test_expired_session_retries_once_before_output(monkeypatch, pool, retry_succeeds):
    def on_prompt(proc, sid):
        turn = len(_ids(proc, "session/prompt"))
        if turn == 2 or (turn == 3 and not retry_succeeds):
            _error(proc, proc.prompt_id, -32002, message="Resource not found", data={"uri": sid})
        else:
            _reply(proc, sid)

    reply = _ACPProcess.reply

    def reply_to_close(proc, request_id, result):
        if proc.methods[-1] == "session/close" and result == {}:
            _error(proc, request_id, -32002, data={"uri": _ids(proc, "session/close")[-1]})
        else:
            reply(proc, request_id, result)

    monkeypatch.setattr(_ACPProcess, "reply", reply_to_close)
    processes = _mock_acp(monkeypatch, on_prompt)
    assert pool.prompt_full(BINARY, "first", session_key=KEY)["text"] == "正文"
    worker, = pool._workers
    if retry_succeeds:
        assert pool.prompt_full(BINARY, "second", session_key=KEY)["text"] == "正文"
        assert worker._sticky_sid == "session-2" and worker._sticky_turns == 1
    else:
        with pytest.raises(RuntimeError, match="-32002"):
            pool.prompt_full(BINARY, "second", session_key=KEY)
        assert worker._sticky_sid == ""
    proc, = processes
    assert _ids(proc, "session/prompt") == ["session-1", "session-1", "session-2"]
    assert _ids(proc, "session/close") == (["session-1"] if retry_succeeds else ["session-1", "session-2"])


@pytest.mark.parametrize("failure", ["generic", "expired_after_output", "process_exit"])
def test_error_discards_session_without_replaying_partial_turn(monkeypatch, pool, failure):
    def on_prompt(proc, sid):
        if len(_ids(proc, "session/prompt")) == 1:
            _reply(proc, sid)
        elif failure == "generic":
            _error(proc, proc.prompt_id, -32603)
        elif failure == "expired_after_output":
            proc.update(sid, "agent_thought_chunk", content={"text": "部分输出"})
            _error(proc, proc.prompt_id, -32002, data={"uri": sid})
        else:
            proc.finish(1)

    processes = _mock_acp(monkeypatch, on_prompt)
    pool.prompt_full(BINARY, "first", session_key=KEY)
    worker, = pool._workers
    with closing(pool.prompt_stream(BINARY, "second", session_key=KEY)) as stream:
        if failure == "expired_after_output":
            assert next(stream)["thinking"] == "部分输出"
        with pytest.raises(RuntimeError):
            next(stream)
    proc, = processes
    if failure != "process_exit":
        assert proc.methods[-2:] == ["session/cancel", "session/close"]
    assert _ids(proc, "session/prompt") == ["session-1", "session-1"]
    assert worker._sticky_sid == "" and proc.stopped.is_set()
    assert not Path(_params(proc, "session/new")[0]["cwd"]).exists()
    assert pool.prompt_full(BINARY, "third", session_key=KEY)["text"] == "正文"
    assert len(processes) == 2


def test_concurrent_same_key_waits_for_original_session(monkeypatch, pool):
    processes = _mock_acp(monkeypatch, _reply)
    with closing(pool.prompt_stream(BINARY, "hold", session_key=KEY)) as first:
        assert next(first)["text"] == "正文"
        with pytest.raises(TimeoutError, match="等待 MiniMax ACP 会话"):
            pool.prompt_full(BINARY, "concurrent", session_key=KEY, timeout=0.01)
        proc, = processes
        proc.complete()
        assert list(first) == []
    assert pool.prompt_full(BINARY, "again", session_key=KEY)["text"] == "正文"
    assert _ids(proc, "session/prompt") == ["session-1", "session-1"]


@pytest.mark.parametrize("shutdown", ["idle_timeout", "close", "close_active"])
def test_worker_shutdown_closes_retained_session(monkeypatch, shutdown):
    processes = _mock_acp(monkeypatch, _reply)
    idle_ttl = 0.03 if shutdown == "idle_timeout" else 300.0
    with closing(acp.MiniMaxACPPool(idle_ttl=idle_ttl)) as pool:
        if shutdown == "close_active":
            with closing(pool.prompt_stream(BINARY, "hold", session_key=KEY)) as stream:
                assert next(stream)["text"] == "正文"
                pool.close()
                assert processes[0].methods[-2:] == ["session/cancel", "session/close"]
        else:
            pool.prompt_full(BINARY, "first", session_key=KEY)
            if shutdown == "close":
                pool.close()
        proc, = processes
        assert proc.stopped.wait(2)
        assert _ids(proc, "session/close") == ["session-1"]


def test_cli_chat_entry_points_share_session_and_report_cache_tokens(monkeypatch, pool, caplog):
    processes = _mock_acp(monkeypatch, _reply)
    monkeypatch.delenv("RA_DISABLE_USAGE_ANALYTICS")
    monkeypatch.setattr(usage_analytics, "record_usage", lambda **kwargs: None)
    client = cli.CLIAgentClient("minimax_code")
    with caplog.at_level(logging.DEBUG, logger=cli.__name__):
        assert client.chat("s", "first", session_key=KEY) == "正文"
        assert client.chat_full("s", "second", session_key=KEY)["usage"]["cache_read_tokens"] == 5
        events = list(client.iter_chat_full("s", "third", session_key=KEY))
    assert events[-1]["usage"]["cache_read_tokens"] == 5
    assert sum("cache_read_tokens=5" in record.message for record in caplog.records) == 3
    proc, = processes
    assert proc.sessions == 1 and _ids(proc, "session/prompt") == ["session-1"] * 3


def test_cli_key_preserves_exec_fallback(monkeypatch, pool):
    def on_prompt(proc, sid):
        _error(proc, proc.prompt_id, -32603)

    def fallback(cmd, **kwargs):
        assert cmd[:2] == [BINARY, "exec"]
        assert "session_key" not in kwargs and KEY not in cmd
        yield '{"type":"exec.completed","result":{"output":"回退正文"}}'
        return 0, "", False

    processes = _mock_acp(monkeypatch, on_prompt)
    monkeypatch.setattr(cli, "_stream_subprocess", fallback)
    assert cli.CLIAgentClient("minimax_code").chat("s", "u", session_key=KEY) == "回退正文"
    assert processes[0].methods[-2:] == ["session/cancel", "session/close"]
