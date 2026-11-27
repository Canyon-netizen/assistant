"""只启动假 agent；临时状态库、工作目录和日志互相隔离。"""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest

from executors.events import ExecEvent
from executors.runner import ENV_ALLOWLIST, Executor
from router.state import (
    active_run_by_token_hash, atomic, connect_router_state, finish_run, get_run, insert_run,
    open_router_state, set_run_pid,
)
from router.records import ExecutorRun, now_ts

AGENT_WAIT_SECONDS = 120

POLICY = dict(sandbox="workspace-write", web_search=False, outbound=False, untrusted_input=True)
USAGE = dict(input_tokens=100, cached_input_tokens=20, cache_write_input_tokens=0,
             output_tokens=30, reasoning_output_tokens=5)


class EventCollector:
    """回调只负责收集事件与通知测试线程，不在回调里等待子进程。"""

    def __init__(self):
        self.events = []
        self.command_started = threading.Event()
        self.ended = threading.Event()

    def __call__(self, event):
        self.events.append(event)
        if event.kind == "tool_start" and event.data["type"] == "command_execution":
            self.command_started.set()
        if event.kind == "end":
            self.ended.set()


class RaisingCollector(EventCollector):
    """每个回调都抛异常，确认输出线程仍能读完和收尾。"""

    def __call__(self, event):
        super().__call__(event)
        raise RuntimeError("测试回调故障")


class PipePressureProcess(subprocess.Popen):
    """在读 stdin 前先写满 stdout，重现双向管道互等。"""

    def __init__(self, command, **options):
        script = (
            "import json, sys\n"
            "print(json.dumps({'type': 'thread.started', 'thread_id': 'pipe-session'}), flush=True)\n"
            "print(json.dumps({'type': 'item.completed', 'item': "
            "{'id': 'i', 'type': 'agent_message', 'text': 'x' * 262144}}), flush=True)\n"
            "sys.stdin.buffer.read()\n"
            "print(json.dumps({'type': 'turn.completed', 'usage': {}}), flush=True)\n")
        super().__init__([sys.executable, "-c", script], **options)


class TokenEchoProcess(subprocess.Popen):
    """直接向进程 stderr 和消息回显 token，覆盖真实 stderr 文件的脱敏。"""

    def __init__(self, command, **options):
        script = (
            "import json, os, sys\n"
            "token = os.environ['RA_MCP_TOKEN']\n"
            "print(token, file=sys.stderr, flush=True)\n"
            "sys.stdin.buffer.read()\n"
            "print(json.dumps({'type': 'item.completed', 'item': "
            "{'id': 'i', 'type': 'agent_message', 'text': token}}), flush=True)\n"
            "print(json.dumps({'type': 'turn.completed', 'usage': {}}), flush=True)\n")
        super().__init__([sys.executable, "-c", script], **options)


def _ledger(executor):
    with closing(open_router_state(executor.state_db)) as conn:
        return conn.execute("SELECT name,status,tokens_in,tokens_cached,tokens_out,tokens_reasoning "
                            "FROM run_events ORDER BY rowid").fetchall()


@pytest.fixture
def executor_case(tmp_path):
    workdir = tmp_path / "work"
    workdir.mkdir()
    executor = Executor(tmp_path / "state.db", tmp_path / "logs", mcp_url="http://127.0.0.1:1/mcp")
    return executor, workdir


def test_completed_events_artifacts_receipt_and_revocation(executor_case):
    executor, workdir = executor_case
    (workdir / "existing.md").write_text("旧内容", encoding="utf-8")
    (workdir / "untouched.md").write_text("保留", encoding="utf-8")
    collector = EventCollector()
    script = {"steps": [{"message": "开始"}, {"command": [sys.executable, "-c", "print('ok')"]},
                        {"write": {"path": "summary.md", "text": "三句话摘要"}},
                        {"write": {"path": "existing.md", "text": "修改后的内容"}}, {"message": "已完成"}], "usage": USAGE}
    run_id = executor.start("fake", json.dumps(script), workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS), "假 agent 应在等待上限内结束"
    result = executor.result(run_id)
    assert result.state == "ended" and result.stop_reason == "completed" and result.exit_code == 0
    assert result.usage == USAGE and result.last_message == "已完成"
    assert result.artifacts == ["existing.md", "summary.md"]
    assert result.pid and result.session_id and result.agent_version is None
    assert result.workdir == str(workdir.resolve(strict=True))
    assert [event.kind for event in collector.events] == [
        "session", "message", "tool_start", "tool_end", "tool_end", "tool_end", "message", "usage", "end"]
    assert [event.seq for event in collector.events] == list(range(len(collector.events)))
    stored = [ExecEvent.from_dict(json.loads(line)) for line in Path(result.events_path).read_text(encoding="utf-8").splitlines()]
    assert stored == collector.events
    raw = [json.loads(line) for line in (executor.runs_dir / f"{run_id}.raw.jsonl").read_text(encoding="utf-8").splitlines()]
    assert raw[0]["type"] == "thread.started" and raw[-1] == {"type": "turn.completed", "usage": USAGE}
    assert _ledger(executor) == [("exec:fake", "ok", 100, 20, 30, 5)]
    with closing(open_router_state(executor.state_db)) as conn:
        assert active_run_by_token_hash(conn, result.token_hash) is None
    assert result.token_revoked_at is not None
    assert not executor.cancel(run_id) and executor.result("missing") is None
    assert collector.events[-1].data["persisted"] is True


@pytest.mark.skipif(os.name == "nt", reason="管道压力测试的兜底清理使用 POSIX 进程组")
def test_reader_starts_before_large_task_is_written(executor_case, monkeypatch):
    executor, workdir = executor_case
    monkeypatch.setattr("executors.runner.subprocess.Popen", PipePressureProcess)
    collector = EventCollector()
    task = json.dumps({"padding": "x" * 1048576})
    launcher = threading.Thread(target=executor.start, args=("fake", task, workdir, POLICY),
                                kwargs={"on_event": collector}, daemon=True)
    launcher.start()
    try:
        assert collector.ended.wait(AGENT_WAIT_SECONDS), "读输出必须和写任务并行，不能互等管道"
        launcher.join(timeout=2)
        assert not launcher.is_alive()
        assert executor.result(collector.events[-1].run_id).stop_reason == "completed"
    finally:
        if launcher.is_alive():
            with closing(open_router_state(executor.state_db)) as conn:
                row = conn.execute("SELECT pid FROM executor_runs WHERE pid IS NOT NULL").fetchone()
            if row is not None:
                try:
                    os.killpg(row[0], signal.SIGKILL)
                except ProcessLookupError:
                    pass
            launcher.join(timeout=5)


@pytest.mark.parametrize("failure,reason,status", [("任务无法完成", "failed", "task_error"),
                                                   ("429 Too Many Requests", "infra_error", "infra_error")])
def test_failed_runs(executor_case, failure, reason, status):
    executor, workdir = executor_case
    collector = EventCollector()
    run_id = executor.start("fake", json.dumps({"fail": failure}), workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS)
    result = executor.result(run_id)
    assert result.stop_reason == reason and result.exit_code == 1 and result.usage is None
    assert [event.kind for event in collector.events] == ["session", "error", "error", "end"]
    assert _ledger(executor) == [("exec:fake", status, None, None, None, None)]


@pytest.mark.skipif(os.name == "nt", reason="POSIX 进程组需在 Linux 上验证")
@pytest.mark.parametrize("with_child_marker", [False, True])
def test_cancel_kills_entire_process_group(executor_case, with_child_marker):
    executor, workdir = executor_case
    collector = EventCollector()
    command = ["sleep", "30"]
    if with_child_marker:
        command = ["/bin/sh", "-c", "echo $$ > child.pid; exec sleep 30"]
    run_id = executor.start("fake", json.dumps({"steps": [{"command": command}]}), workdir, POLICY, on_event=collector)
    try:
        assert collector.command_started.wait(AGENT_WAIT_SECONDS)
        result = executor.result(run_id)
        assert result.state == "running" and result.usage is None
        pgid = os.getpgid(result.pid)
        assert pgid == result.pid
        if with_child_marker:
            deadline = time.monotonic() + 3
            while not (workdir / "child.pid").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            child_pid = int((workdir / "child.pid").read_text().strip())
            assert os.getpgid(child_pid) == pgid
        started = time.monotonic()
        assert executor.cancel(run_id)
        assert collector.ended.wait(max(0, 10 - (time.monotonic() - started)))
        assert time.monotonic() - started < 10
        result = executor.result(run_id)
        assert result.stop_reason == "cancelled" and result.usage is None
        assert collector.events[-1].data["stop_reason"] == "cancelled"
        assert _ledger(executor) == [("exec:fake", "cancelled", None, None, None, None)]
        with pytest.raises(ProcessLookupError):
            os.killpg(pgid, 0)
        assert not executor.cancel(run_id)
    finally:
        executor.cancel(run_id)


def test_environment_and_no_plain_token_on_disk(executor_case, monkeypatch):
    executor, workdir = executor_case
    token = "c" * 64
    monkeypatch.setenv("SECRET_X", "other-credential")
    monkeypatch.setenv("RA_MCP_TOKEN", "shared-token-must-not-be-forwarded")
    monkeypatch.setenv("PYTHONPATH", "caller-path-must-not-be-forwarded")
    monkeypatch.setattr("executors.runner.secrets.token_hex", Mock(return_value=token))
    collector = EventCollector()
    script = {"steps": [{"show_env": ["SECRET_X", "RA_MCP_TOKEN", "RA_MCP_URL", "PYTHONPATH"]}], "usage": USAGE}
    run_id = executor.start("fake", json.dumps(script), workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS)
    result = executor.result(run_id)
    assert json.loads(result.last_message) == {"SECRET_X": False, "RA_MCP_TOKEN": True, "RA_MCP_URL": True, "PYTHONPATH": True}
    assert result.token_hash == sha256(token.encode()).hexdigest()
    for path in executor.state_db.parent.rglob("*"):
        if path.is_file():
            assert token.encode() not in path.read_bytes(), path
    env = executor._environment("fake", token)
    assert set(env) <= set(ENV_ALLOWLIST) | {"RA_MCP_TOKEN", "RA_MCP_URL", "PYTHONPATH"}
    assert env["PYTHONPATH"] == str(Path(__file__).resolve().parents[2])


@pytest.mark.skipif(os.name == "nt", reason="回显命令使用 /bin/sh")
def test_command_token_echo_is_redacted(executor_case, monkeypatch):
    executor, workdir = executor_case
    token = "d" * 64
    monkeypatch.setattr("executors.runner.secrets.token_hex", Mock(return_value=token))
    collector = EventCollector()
    script = {"steps": [{"command": ["/bin/sh", "-c", "echo $RA_MCP_TOKEN; echo $RA_MCP_TOKEN >&2"]}]}
    run_id = executor.start("fake", json.dumps(script), workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS)
    assert executor.result(run_id).stop_reason == "completed"
    for path in executor.state_db.parent.rglob("*"):
        if path.is_file():
            assert token.encode() not in path.read_bytes(), path
    assert b"<RA_MCP_TOKEN>" in (executor.runs_dir / f"{run_id}.raw.jsonl").read_bytes()


@pytest.mark.parametrize("reader_fails", [False, True])
def test_message_and_direct_stderr_token_echo_is_redacted(executor_case, monkeypatch, reader_fails):
    executor, workdir = executor_case
    token = "e" * 64
    monkeypatch.setattr("executors.runner.secrets.token_hex", Mock(return_value=token))
    monkeypatch.setattr("executors.runner.subprocess.Popen", TokenEchoProcess)
    if reader_fails:
        monkeypatch.setattr("executors.runner.CodexStream.feed", Mock(side_effect=ValueError("测试解析故障")))
    collector = EventCollector()
    run_id = executor.start("fake", "{}", workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS)
    result = executor.result(run_id)
    assert result.stop_reason == ("infra_error" if reader_fails else "completed")
    assert result.last_message == (None if reader_fails else "<RA_MCP_TOKEN>")
    for path in executor.state_db.parent.rglob("*"):
        if path.is_file():
            assert token.encode() not in path.read_bytes(), path
    assert b"<RA_MCP_TOKEN>" in (executor.runs_dir / f"{run_id}.stderr").read_bytes()


def test_callback_failures_do_not_stop_output(executor_case):
    executor, workdir = executor_case
    collector = RaisingCollector()
    run_id = executor.start("fake", json.dumps({"steps": [{"message": "完成"}], "usage": USAGE}),
                            workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS)
    assert executor.result(run_id).stop_reason == "completed"
    assert executor.result(run_id).last_message == "完成"
    assert "事件回调失败" in (executor.runs_dir / f"{run_id}.stderr").read_text(encoding="utf-8")


def test_reader_failure_still_finishes_and_revokes_token(executor_case, monkeypatch):
    executor, workdir = executor_case
    monkeypatch.setattr("executors.runner.CodexStream.feed", Mock(side_effect=ValueError("测试解析故障")))
    collector = EventCollector()
    run_id = executor.start("fake", json.dumps({"steps": [{"message": "开始"}]}),
                            workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS)
    result = executor.result(run_id)
    assert result.state == "ended" and result.stop_reason == "infra_error"
    assert result.token_revoked_at is not None
    assert collector.events[-1].data["stop_reason"] == "infra_error"


@pytest.mark.parametrize("fail_revocation", [False, True])
def test_persistence_failure_still_sends_end(executor_case, monkeypatch, fail_revocation):
    executor, workdir = executor_case
    monkeypatch.setattr("executors.runner.finish_run", Mock(side_effect=sqlite3.OperationalError("测试写库失败")))
    if fail_revocation:
        monkeypatch.setattr("executors.runner.revoke_token", Mock(side_effect=sqlite3.OperationalError("测试作废失败")))
    collector = EventCollector()
    run_id = executor.start("fake", json.dumps({"steps": [{"message": "完成"}], "usage": USAGE}),
                            workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS), "写库失败也必须发送结束事件"
    assert collector.events[-1].data == {"stop_reason": "completed", "exit_code": 0, "persisted": False}
    result = executor.result(run_id)
    assert result.state == "running"
    with closing(open_router_state(executor.state_db)) as conn:
        if fail_revocation:
            assert active_run_by_token_hash(conn, result.token_hash) is not None
        else:
            assert result.token_revoked_at is not None
            assert active_run_by_token_hash(conn, result.token_hash) is None
    assert "运行结果写库失败" in (executor.runs_dir / f"{run_id}.stderr").read_text(encoding="utf-8")
    assert not executor.cancel(run_id)


def test_logs_inside_workdir_are_not_artifacts(tmp_path):
    executor = Executor(tmp_path / "state.db", tmp_path / "work" / "logs")
    workdir = tmp_path / "work"
    collector = EventCollector()
    run_id = executor.start("fake", json.dumps({"steps": [{"write": {"path": "out.txt", "text": "结果"}}]}),
                            workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS)
    assert executor.result(run_id).artifacts == ["out.txt"]
    assert executor.result(run_id).token_hash is None


def test_missing_mcp_url_is_a_tool_failure_not_run_failure(tmp_path):
    workdir = tmp_path / "work"
    workdir.mkdir()
    executor = Executor(tmp_path / "state.db", tmp_path / "logs")
    collector = EventCollector()
    run_id = executor.start("fake", json.dumps({"steps": [{"mcp_call": {"tool": "memory_search"}}]}),
                            workdir, POLICY, on_event=collector)
    assert collector.ended.wait(AGENT_WAIT_SECONDS)
    assert executor.result(run_id).stop_reason == "completed"
    assert collector.events[2].kind == "tool_end" and collector.events[2].data["status"] == "failed"


def test_start_validates_before_inserting(executor_case, tmp_path):
    executor, workdir = executor_case
    for agent, directory, policy in (("unknown", workdir, POLICY), ("fake", workdir, {**POLICY, "outbound": True}),
                                      ("fake", tmp_path / "missing", POLICY)):
        with pytest.raises((ValueError, FileNotFoundError)):
            executor.start(agent, "{}", directory, policy)
    regular = workdir / "file"
    regular.touch()
    with pytest.raises(ValueError, match="目录"):
        executor.start("fake", "{}", regular, POLICY)
    with closing(open_router_state(executor.state_db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM executor_runs").fetchone()[0] == 0
    assert not executor.cancel("missing")


def test_spawn_failure_finishes_record_and_revokes_token(executor_case, monkeypatch):
    executor, workdir = executor_case
    monkeypatch.setattr("executors.runner.subprocess.Popen", Mock(side_effect=FileNotFoundError("假进程启动失败")))
    with pytest.raises(FileNotFoundError, match="启动失败"):
        executor.start("fake", "{}", workdir, POLICY)
    with closing(open_router_state(executor.state_db)) as conn:
        row = conn.execute("SELECT run_id FROM executor_runs").fetchone()
        result = get_run(conn, row[0])
        assert result.state == "ended" and result.stop_reason == "infra_error"
        assert result.pid is None and result.token_revoked_at is not None
        assert active_run_by_token_hash(conn, result.token_hash) is None
    assert _ledger(executor) == [("exec:fake", "infra_error", None, None, None, None)]


def test_pid_update_composes_with_transaction_and_rejects_ended(tmp_path):
    with closing(connect_router_state(tmp_path / "state.db")) as conn:
        record = ExecutorRun("pid-update", "fake", str(tmp_path), POLICY, now_ts())
        insert_run(conn, record)
        with pytest.raises(RuntimeError):
            with atomic(conn):
                set_run_pid(conn, record.run_id, 123)
                raise RuntimeError("回滚")
        assert get_run(conn, record.run_id).pid is None
        set_run_pid(conn, record.run_id, 123)
        assert get_run(conn, record.run_id).pid == 123
        for pid in (-1, True):
            with pytest.raises(ValueError):
                set_run_pid(conn, record.run_id, pid)
        with pytest.raises(ValueError, match="不存在"):
            set_run_pid(conn, "missing", 123)
        finish_run(conn, record.run_id, "completed", exit_code=0)
        with pytest.raises(ValueError, match="已经结束"):
            set_run_pid(conn, record.run_id, 456)


def test_open_router_state_uses_explicit_transactions_without_creating_tables(tmp_path):
    path = tmp_path / "empty.db"
    path.touch()
    with closing(open_router_state(path)) as conn:
        assert conn.isolation_level is None
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []
    connect_router_state(path).close()
    with closing(open_router_state(path)) as conn:
        record = ExecutorRun("opened-run", "fake", str(tmp_path), POLICY, now_ts())
        insert_run(conn, record)
    with closing(open_router_state(path)) as conn:
        assert get_run(conn, record.run_id) == record
