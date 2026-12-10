"""M8 后台任务、用量账本和外观接口的离线回归测试。"""
from __future__ import annotations

import io
import json
import os
import sqlite3
from contextlib import closing
from subprocess import TimeoutExpired, run
from threading import Event, Thread
from time import monotonic, sleep, time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import agent_hub, appearance_api, chat
from core import cli_agents, usage_analytics

JOBS = "/api/cli-agents/jobs"
USAGE = "/api/analytics/usage"
APPEARANCE = "/api/ui/appearance"
EXACT_USAGE = {
    "input_tokens": 12, "output_tokens": 7, "thinking_tokens": 2, "total_tokens": 21,
    "source": "exact_cli_json", "available": True, "estimated": False,
}


@pytest.fixture(autouse=True)
def local_data(monkeypatch, tmp_path):
    data = tmp_path / "data"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(data))
    monkeypatch.delenv("RA_DISABLE_USAGE_ANALYTICS", raising=False)
    return data


@pytest.fixture
def git_calls(monkeypatch):
    calls = []
    options = [
        "--no-pager", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
        "-c", "diff.external=", "-c", "core.quotepath=false",
    ]
    outputs = {
        "symbolic-ref": b"m8\n", "config": b"", "diff-files": b":100644 100644 abc 000 M\0notes.md\0",
        "diff": b"", "ls-files": b"new.txt\0",
    }

    class GitProcess:
        returncode = 0

        def __init__(self, cmd, **kwargs):
            assert cmd[:2] == ["git", "-C"] and cmd[3:12] == options
            assert kwargs["start_new_session"] is (os.name != "nt")
            env = kwargs["env"]
            assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_CONFIG_GLOBAL"] == os.devnull
            assert env["GIT_OPTIONAL_LOCKS"] == "0" and env["GIT_TERMINAL_PROMPT"] == "0"
            self.args = cmd[12:]
            calls.append(self.args)
            self.stdout = io.BytesIO()

        def communicate(self, *, timeout):
            assert 0 < timeout <= 4
            return outputs[self.args[0]], None

    monkeypatch.setattr(agent_hub.subprocess, "Popen", GitProcess)
    return calls


@pytest.fixture
def client(monkeypatch, git_calls):
    monkeypatch.setattr(agent_hub, "find_agent_binary", lambda agent: f"/bin/{agent}")
    with _client() as client:
        yield client


def _client() -> TestClient:
    app = FastAPI()
    agent_hub.register_agent_hub_routes(app)
    appearance_api.register_appearance_routes(app)
    return TestClient(app)


def _start(client, tmp_path, **overrides):
    body = {"agent": "codex_cli", "task": "原始科研任务", "workdir": str(tmp_path), **overrides}
    return client.post(JOBS, json=body)


def _wait_for(client, key, status):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        response = client.get(f"{JOBS}/{key}")
        assert response.status_code == 200
        job = response.json()["job"]
        if job["status"] == status:
            return job
        sleep(0.005)
    pytest.fail(f"任务 {key} 未进入 {status}，最后状态：{job['status']}")


def _wait_for_usage(client, calls, **params):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        summary = client.get(USAGE, params=params).json()
        if summary["totals"]["calls"] == calls:
            return summary
        sleep(0.005)
    pytest.fail(f"用量账本未记录 {calls} 次调用")


def test_usage_ledger_empty_aggregation_and_clear(local_data):
    empty = usage_analytics.query_usage_summary(days=900, recent_limit=0)
    assert empty["days"] == 365
    assert set(empty["totals"].values()) == {0}
    assert empty["by_agent"] == empty["by_model"] == empty["by_project"] == empty["recent"] == []
    assert empty["preferences"]["summary"].startswith("暂无调用记录")
    assert usage_analytics.clear_usage() == {"status": "ok", "deleted": 0}
    assert not local_data.exists()

    record = usage_analytics.record_usage
    now = time()
    record("chat", "openai", "model-a", "p1", "chat", 15, 5, 4, "exact_api", 30, ts=now - 2)
    record("agent_hub:codex_cli", "codex_cli", "model-b", "p2", "cli_task",
           20, 7, 1, "exact_cli_json", 10, ts=now - 1)
    record("other", "openai", "model-a", "p1", "chat", 10, 2, 0, "estimated", 20, "error", ts=now)
    record("chat", "ollama", "old-model", input_tokens=50, ts=now - 400 * 86400)

    summary = usage_analytics.query_usage_summary(recent_limit=2)
    assert summary["totals"] == {
        "calls": 3, "input_tokens": 45, "output_tokens": 14, "thinking_tokens": 5,
        "total_tokens": 64, "exact_calls": 2, "estimated_calls": 1,
    }
    assert summary["by_agent"][0] == {
        "caller_agent": "agent_hub:codex_cli", "label": "协同台 · Codex CLI", "calls": 1,
        "input_tokens": 20, "output_tokens": 7, "thinking_tokens": 1, "total_tokens": 28,
        "avg_latency_ms": 10.0, "share_pct": 43.75,
    }
    assert summary["by_agent"][1]["label"] == "科研对话"
    assert summary["by_agent"][2]["label"] == "other"
    assert summary["by_model"][0] == {
        "software_runtime": "openai", "software_label": "OpenAI 兼容 API", "model_name": "model-a",
        "calls": 2, "total_tokens": 36, "share_pct": 56.25, "success_rate": 0.5,
    }
    assert summary["by_project"] == [{"project_id": "p1", "calls": 2, "total_tokens": 36},
                                     {"project_id": "p2", "calls": 1, "total_tokens": 28}]
    assert summary["preferences"]["top_model"] == "model-a"
    assert summary["preferences"]["top_software"] == "OpenAI 兼容 API"
    assert summary["preferences"]["top_agent"] == "协同台 · Codex CLI"
    assert [row["usage_source"] for row in summary["recent"]] == ["estimated", "exact_cli_json"]
    assert not ({"prompt", "output", "secret"} & summary["recent"][0].keys())
    project = usage_analytics.query_usage_summary(days=-5, project_id="p2")
    assert project["days"] == 1 and project["totals"]["calls"] == 1
    with sqlite3.connect(local_data / "usage_analytics.db") as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert usage_analytics.clear_usage() == {"status": "ok", "deleted": 4}
    assert usage_analytics.query_usage_summary(days=365) == empty


def test_usage_ledger_disablement_and_write_failure(local_data, monkeypatch, caplog):
    monkeypatch.setenv("RA_DISABLE_USAGE_ANALYTICS", "1")
    usage_analytics.record_usage("chat", "ollama", "fixture")
    assert not local_data.exists()
    monkeypatch.delenv("RA_DISABLE_USAGE_ANALYTICS")
    local_data.mkdir()
    (local_data / "usage_analytics.db").write_text("invalid sqlite")
    usage_analytics.record_usage("chat", "ollama", "fixture")
    assert "本机用量记录写入失败" in caplog.text


def test_usage_ledger_clamps_oversized_counts_and_latency():
    oversized = 10**400
    for latency in (oversized, -oversized):
        usage_analytics.record_usage(
            "chat", "openai", "fixture", input_tokens=oversized, output_tokens=-oversized,
            thinking_tokens=oversized, latency_ms=latency,
        )
    summary = usage_analytics.query_usage_summary()
    assert summary["status"] == "ok"
    assert summary["totals"]["total_tokens"] == 4_000_000_000
    for row, latency in zip(summary["recent"], (0, 86_400_000), strict=True):
        assert row["input_tokens"] == row["thinking_tokens"] == 1_000_000_000
        assert row["output_tokens"] == 0
        assert row["latency_ms"] == latency


def test_usage_ledger_recovers_a_transient_lock_during_initial_write(local_data, monkeypatch):
    local_data.mkdir()
    path = local_data / "usage_analytics.db"
    contended, released = Event(), Event()
    connect = sqlite3.connect

    class ObservedConnection(sqlite3.Connection):
        def executescript(self, sql):
            try:
                return super().executescript(sql)
            except sqlite3.OperationalError as exc:
                assert "locked" in str(exc)
                contended.set()
                assert released.wait(3)
                raise

    with closing(connect(path)) as blocker:
        blocker.execute("PRAGMA journal_mode=WAL")
        blocker.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: connect(
            *args, **kwargs, factory=ObservedConnection,
        ))
        writer = Thread(
            target=usage_analytics.record_usage,
            args=("agent_hub:codex_cli", "codex_cli", "fixture"),
            kwargs={"input_tokens": 12, "output_tokens": 7, "status": "cancelled"},
        )
        writer.start()
        try:
            assert contended.wait(3), "首次初始化没有遇到 SQLite 写锁"
        finally:
            blocker.rollback()
            released.set()
            writer.join(3)
        assert not writer.is_alive()

    summary = usage_analytics.query_usage_summary()
    assert summary["status"] == "ok"
    assert summary["totals"]["calls"] == 1
    row, = summary["recent"]
    assert row["status"] == "cancelled" and row["total_tokens"] == 19


def test_usage_ledger_locked_database_returns_promptly(local_data, caplog):
    usage_analytics.record_usage("chat", "openai", "fixture")
    db = sqlite3.connect(local_data / "usage_analytics.db")
    try:
        db.execute("BEGIN IMMEDIATE")
        started = monotonic()
        usage_analytics.record_usage("chat", "openai", "fixture")
        assert monotonic() - started < 2
        assert "database is locked" in caplog.text
    finally:
        db.close()
    assert usage_analytics.query_usage_summary()["totals"]["calls"] == 1


def test_cli_usage_reads_exact_json_and_estimates_plain_text():
    usage_line = '{"type":"turn.completed","usage":{"prompt_tokens":12,"completion_tokens":7,"reasoning_output_tokens":2}}'
    prose_usage = '{"usage":{"input_tokens":900,"output_tokens":700}}'
    nested = '{"usage":' + "[" * 2000 + "0" + "]" * 2000 + "}"
    raw = "\n".join(("progress", usage_line, prose_usage, nested, "{bad JSON}"))
    assert cli_agents.extract_cli_usage("codex_cli", raw, "abcd", "研究") == EXACT_USAGE
    result = '{"session_id":"local","usage":{"input_tokens":0,"output_tokens":0}}'
    assert cli_agents.extract_cli_usage("claude_code", result, "", "") == {
        **EXACT_USAGE, "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "total_tokens": 0,
    }
    for text in ("plain log", "Here is a usage example:\n" + prose_usage, nested):
        assert cli_agents.extract_cli_usage("minimax_code", text, "abcd", "研究", "想 a") == {
            "input_tokens": 1, "output_tokens": 3, "thinking_tokens": 2, "total_tokens": 6,
            "source": "estimated", "available": False, "estimated": True,
        }
    assert usage_analytics.estimate_tokens("") == 0


@pytest.mark.parametrize("provider, own_key", [
    ("codex_cli", "OPENAI_API_KEY"), ("claude_code", "ANTHROPIC_API_KEY"), ("minimax_code", "MINIMAX_API_KEY"),
])
def test_cli_environment_keeps_only_own_credentials(monkeypatch, provider, own_key):
    keys = {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "MINIMAX_API_KEY", "GEMINI_API_KEY", "CLAUDECODE"}
    for key in keys:
        monkeypatch.setenv(key, "fixture")
    env = cli_agents.build_agent_env(provider)
    assert keys.intersection(env) == {own_key}
    assert env[own_key] == "fixture"


@pytest.mark.parametrize("failure", ["cancel_at_spawn", "thread_start", "timeout"])
def test_cli_subprocess_kills_and_reaps_after_spawn(monkeypatch, failure):
    cancel, cleanup = Event(), []

    class Process:
        stdin, stdout, stderr = io.BytesIO(), io.BytesIO(), io.BytesIO()
        returncode = -9

        def wait(self, timeout):
            cleanup.append(("wait", timeout))

        def poll(self):
            return None

    proc = Process()

    def spawn(*args, **kwargs):
        if failure == "cancel_at_spawn":
            cancel.set()
        return proc

    def start_thread(*args):
        if failure == "cancel_at_spawn":
            pytest.fail("应先检查取消状态，再启动管道线程")
        raise RuntimeError("pipe thread unavailable")

    monkeypatch.setattr(cli_agents.subprocess, "Popen", spawn)
    monkeypatch.setattr(cli_agents, "_kill_process_group", lambda child: cleanup.append(("kill", child)))
    if failure != "timeout":
        monkeypatch.setattr(cli_agents.threading.Thread, "start", start_thread)

    if failure == "cancel_at_spawn":
        assert cli_agents._run_subprocess(["fixture"], prompt="task", cancel_event=cancel) == (-9, "", "", True)
    elif failure == "thread_start":
        with pytest.raises(RuntimeError, match="pipe thread unavailable"):
            cli_agents._run_subprocess(["fixture"], prompt="task", cancel_event=cancel)
    else:
        ticks = iter((0, 10, 10, 10, 10, 10))
        monkeypatch.setattr(cli_agents, "time", type("Clock", (), {"monotonic": staticmethod(lambda: next(ticks))}))
        with pytest.raises(TimeoutError):
            cli_agents._run_subprocess(["fixture"], prompt="task", timeout=5)

    assert cleanup == [("kill", proc), ("wait", 2)]
    assert proc.stdin.closed and proc.stdout.closed and proc.stderr.closed


def test_running_cli_stops_while_writing_stdin(monkeypatch):
    entered, stopped, cancel = Event(), Event(), Event()

    class Input(io.BytesIO):
        def write(self, prompt):
            entered.set()
            assert stopped.wait(3)
            raise BrokenPipeError

    class Process:
        stdin, stdout, stderr = Input(), io.BytesIO(b"partial"), io.BytesIO()
        pid = 123

        def poll(self):
            return -15 if stopped.is_set() else None

        def wait(self, timeout=None):
            assert stopped.wait(3)
            return self.returncode

        @property
        def returncode(self):
            return self.poll()

    monkeypatch.setattr(cli_agents.subprocess, "Popen", lambda *a, **kw: Process())
    signals = []

    def kill_group(pid, signal):
        assert pid == 123
        signals.append(signal)
        stopped.set()

    monkeypatch.setattr(cli_agents.os, "killpg", kill_group)
    results = []
    worker = Thread(target=lambda: results.append(cli_agents._run_subprocess(
        ["fixture"], prompt="task", cancel_event=cancel,
    )), daemon=True)
    worker.start()
    assert entered.wait(3)
    cancel.set()
    worker.join(3)
    assert not worker.is_alive()
    assert signals[0] == cli_agents.signal.SIGTERM
    assert results == [(-15, "partial", "", True)]


def test_jobs_complete_capture_git_and_survive_restart(client, tmp_path, monkeypatch, git_calls):
    def run(agent, task, **kwargs):
        assert agent == "codex_cli" and task == "原始科研任务"
        return {"ok": True, "output": "完成" * 4000, "returncode": 0, "usage": EXACT_USAGE}

    monkeypatch.setattr(agent_hub, "run_agent_task", run)
    response = _start(client, tmp_path, project_id="p1", model="fixture-model")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    started = response.json()["job"]
    assert started["status"] == "running"
    job = _wait_for(client, started["job_id"], "done")
    assert 16380 <= len(job["output"].encode()) <= 16384
    assert job["git_receipt"] == {
        "is_git_repo": True, "branch": "m8", "changed_files": ["notes.md", "new.txt"],
        "diff_stat": "M\tnotes.md",
    }
    assert [args[0] for args in git_calls] == ["symbolic-ref", "config", "diff-files", "diff", "ls-files"]
    assert job["usage"] == EXACT_USAGE
    summary = _wait_for_usage(client, 1, project_id="p1")
    assert summary["totals"]["exact_calls"] == 1
    assert summary["recent"][0]["model_name"] == "fixture-model"
    assert summary["recent"][0]["caller_agent"] == "agent_hub:codex_cli"
    assert client.get(JOBS, params={"project_id": "other"}).json()["jobs"] == []
    with _client() as restarted:
        assert restarted.get(JOBS, params={"project_id": "p1", "limit": 1}).json() == {
            "status": "ok", "active_count": 0, "jobs": [job],
        }
        assert restarted.get(f"{JOBS}/{job['job_id']}").json()["job"] == job


def test_job_capacity_and_cancel(client, tmp_path, monkeypatch):
    release, cancelled = Event(), Event()

    def run(agent, task, *, cancel_event, **kwargs):
        if task == "cancel this":
            assert cancel_event.wait(3)
            cancelled.set()
            return {"cancelled": True, "output": "", "returncode": -15}
        assert release.wait(3)
        return {"ok": True, "output": "done"}

    monkeypatch.setattr(agent_hub, "run_agent_task", run)
    first = _start(client, tmp_path, task="cancel this").json()["job"]["job_id"]
    second = _start(client, tmp_path).json()["job"]["job_id"]
    try:
        assert _start(client, tmp_path).status_code == 429
        assert client.get(JOBS).json()["active_count"] == 2
        # 重启后，中途任务有明确终态且不会占用新实例的容量。
        with _client() as restarted:
            assert restarted.get(JOBS).json()["active_count"] == 0
            assert restarted.get(f"{JOBS}/{first}").json()["job"]["status"] == "failed"
        assert client.post(f"{JOBS}/{first}/cancel").json()["job"]["status"] in {"cancelling", "cancelled"}
        assert cancelled.wait(3)
        _wait_for(client, first, "cancelled")
        assert client.post(f"{JOBS}/{first}/cancel").json()["job"]["status"] == "cancelled"
        assert client.get(JOBS).json()["active_count"] == 1
    finally:
        release.set()
    _wait_for(client, second, "done")
    assert {row["status"] for row in _wait_for_usage(client, 2)["recent"]} == {"ok", "cancelled"}


def test_job_releases_slot_despite_receipt_and_ledger_failure(client, tmp_path, monkeypatch):
    ledger_entered, release_ledger = Event(), Event()

    def fail_receipt(workdir):
        raise RuntimeError("git unavailable")

    def fail_ledger(*args, **kwargs):
        ledger_entered.set()
        assert release_ledger.wait(3)
        raise sqlite3.OperationalError("ledger unavailable")

    monkeypatch.setattr(agent_hub._AgentJobManager, "MAX_ACTIVE_JOBS", 1)
    monkeypatch.setattr(agent_hub, "run_agent_task", lambda *a, **kw: {"ok": True, "output": "完成"})
    monkeypatch.setattr(agent_hub, "_collect_git_receipt", fail_receipt)
    monkeypatch.setattr(usage_analytics, "record_usage", fail_ledger)
    first = _start(client, tmp_path).json()["job"]
    try:
        assert ledger_entered.wait(3)
        job = _wait_for(client, first["job_id"], "done")
        assert job["output"] == "完成" and job["git_receipt"] is None
        assert client.get(JOBS).json()["active_count"] == 0
        second = _start(client, tmp_path)
        assert second.status_code == 200
        _wait_for(client, second.json()["job"]["job_id"], "done")
    finally:
        release_ledger.set()


def test_handoff_rejects_running_and_cancelling_sources(client, tmp_path, monkeypatch):
    release = Event()

    def run_agent(*args, **kwargs):
        assert release.wait(3)
        return {"ok": True}

    monkeypatch.setattr(agent_hub, "run_agent_task", run_agent)
    source = _start(client, tmp_path).json()["job"]
    url = f"{JOBS}/{source['job_id']}"
    try:
        body = {"target_agent": "claude_code"}
        response = client.post(f"{url}/handoff", json=body)
        assert response.status_code == 409
        assert response.json()["detail"] == "源任务仍在运行中，请等待结束或先取消后再发起跨 Agent 接力，避免并发修改同一工作区"
        assert client.post(f"{url}/cancel").json()["job"]["status"] == "cancelling"
        assert client.post(f"{url}/handoff", json=body).status_code == 409
    finally:
        release.set()
    _wait_for(client, source["job_id"], "cancelled")
    _wait_for_usage(client, 1)


def test_handoff_relays_original_task_output_failure_and_git(client, tmp_path, monkeypatch):
    calls = []

    def run(agent, task, **kwargs):
        calls.append((agent, task, kwargs))
        if agent == "codex_cli":
            return {"ok": False, "output": "已检查数据", "stderr": "输入尚缺字段", "returncode": 1}
        return {"ok": True, "output": "交接完成"}

    monkeypatch.setattr(agent_hub, "run_agent_task", run)
    source = _start(client, tmp_path, project_id="lab", allow_write=True).json()["job"]
    _wait_for(client, source["job_id"], "failed")
    response = client.post(f"{JOBS}/{source['job_id']}/handoff", json={
        "target_agent": "claude_code", "extra_instruction": "只补缺失字段",
        "allow_write": False, "model": "claude-fixture", "timeout": 45,
    })
    assert response.status_code == 200
    target = response.json()["job"]
    assert target["handoff_from_job_id"] == source["job_id"]
    assert target["workdir"] == source["workdir"] and target["project_id"] == "lab"
    _wait_for(client, target["job_id"], "done")
    agent, prompt, options = calls[-1]
    assert agent == "claude_code"
    for fragment in (
        "原始科研任务", "codex_cli", "failed", "已检查数据", "输入尚缺字段", "m8",
        "notes.md", "M\tnotes.md", "只补缺失字段",
        "Continue seamlessly from the current workspace state without repeating completed work.",
    ):
        assert fragment in prompt
    assert options["workdir"] == str(tmp_path)
    assert options["allow_write"] is False and options["model"] == "claude-fixture" and options["timeout"] == 45
    assert client.get(JOBS).json()["jobs"][0]["job_id"] == target["job_id"]
    assert {row["task_type"] for row in _wait_for_usage(client, 2)["recent"]} == {"cli_task", "handoff"}


def test_handoff_and_persisted_results_redact_secrets(client, local_data, tmp_path, monkeypatch):
    secrets = ("sk-originaltask1234", "bearer.token.abcd123", "stderr-password-value", "extra-access-value")
    prompts = []

    def run_agent(agent, prompt, **kwargs):
        prompts.append(prompt)
        if agent == "codex_cli":
            return {"ok": False, "output": f"progress Bearer {secrets[1]}",
                    "stderr": f'failed {{"PASSWORD":"{secrets[2]}"}}'}
        return {"ok": True}

    monkeypatch.setattr(agent_hub, "run_agent_task", run_agent)
    original = f"review the configuration with {secrets[0]}"
    source = _start(client, tmp_path, task=original).json()["job"]
    job = _wait_for(client, source["job_id"], "failed")
    assert prompts[0] == original
    assert all("[REDACTED]" in job[field] for field in ("task", "output", "stderr", "error"))
    response = client.post(f"{JOBS}/{source['job_id']}/handoff", json={
        "target_agent": "claude_code", "extra_instruction": f"check ACCESS_TOKEN={secrets[3]}",
    })
    assert response.status_code == 200
    _wait_for(client, response.json()["job"]["job_id"], "done")
    _wait_for_usage(client, 2)
    assert "check [REDACTED]" in prompts[1] and "progress [REDACTED]" in prompts[1]
    history = (local_data / "agent_hub_jobs.json").read_text()
    assert all(secret not in prompts[1] and secret not in history for secret in secrets)


def test_job_validation(client, tmp_path, monkeypatch):
    assert _start(client, tmp_path, agent="openai").status_code == 422
    assert _start(client, tmp_path, workdir=str(tmp_path / "absent")).status_code == 422
    file = tmp_path / "file"
    file.touch()
    assert _start(client, tmp_path, workdir=str(file)).status_code == 422
    assert _start(client, tmp_path, task="  ").status_code == 422
    assert client.get(f"{JOBS}/unknown").status_code == 404
    assert client.post(f"{JOBS}/unknown/cancel").status_code == 404
    assert client.post(f"{JOBS}/unknown/handoff", json={"target_agent": "codex_cli"}).status_code == 404
    monkeypatch.setattr(agent_hub, "find_agent_binary", lambda agent: None)
    assert _start(client, tmp_path).status_code == 400


def test_non_git_receipt(tmp_path):
    assert agent_hub._collect_git_receipt(str(tmp_path)) == {
        "is_git_repo": False, "branch": "", "changed_files": [], "diff_stat": "",
    }


def test_git_receipt_does_not_run_clean_filter(tmp_path, monkeypatch):
    def git(*args):
        run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "--initial-branch=main")
    (tmp_path / ".gitattributes").write_text("*.txt filter=fixture\n")
    (tmp_path / "working.txt").write_text("original\n")
    git("add", ".gitattributes", "working.txt")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "Initial commit")
    (tmp_path / "staged.md").write_text("new file\n")
    git("add", "staged.md")
    git("config", "filter.fixture.clean", "echo invoked > filter-invoked; cat")
    (tmp_path / "working.txt").write_text("modified\n")
    (tmp_path / "new\nfile").write_text("untracked\n")
    index = tmp_path / ".git" / "index"
    original_index = index.read_bytes()
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "another-repo"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "100")

    receipt = agent_hub._collect_git_receipt(str(tmp_path))
    assert receipt == {
        "is_git_repo": True, "branch": "main", "changed_files": ["staged.md", "working.txt", "new\nfile"],
        "diff_stat": "A\tstaged.md\nM\tworking.txt",
    }
    assert not (tmp_path / "filter-invoked").exists()
    assert index.read_bytes() == original_index


def test_git_receipt_timeout_uses_remaining_budget_and_kills_group(tmp_path, monkeypatch):
    timeouts, cleanup = [], []
    clock = [100.0]

    class Process:
        returncode = 0

        def __init__(self, cmd, **kwargs):
            self.cmd, self.stdout = cmd, io.BytesIO()

        def communicate(self, *, timeout):
            timeouts.append(timeout)
            if len(timeouts) == 1:
                clock[0] += 3.5
                return b"main\n", None
            raise TimeoutExpired(self.cmd, timeout)

        def wait(self, *, timeout):
            cleanup.append(("wait", timeout))

    monkeypatch.setattr(agent_hub, "monotonic", lambda: clock[0])
    monkeypatch.setattr(agent_hub.subprocess, "Popen", Process)
    monkeypatch.setattr(agent_hub, "_kill_process_group",
                        lambda proc, *, grace_period: cleanup.append(("kill", grace_period)))
    assert not agent_hub._collect_git_receipt(str(tmp_path))["is_git_repo"]
    assert timeouts == [4.0, 0.5]
    assert cleanup[0] == ("kill", 0) and 0 < cleanup[1][1] <= 2


def test_job_records_usage_once_with_real_runner(client, tmp_path, monkeypatch):
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda agent: "/bin/fixture")
    monkeypatch.setattr(cli_agents, "_run_subprocess", lambda *a, **kw: (0, "完成", "", False))
    direct = cli_agents.run_agent_task("codex_cli", "老入口", workdir=tmp_path)
    assert direct["usage"]["source"] == "estimated"
    response = _start(client, tmp_path, project_id="laboratory")
    _wait_for(client, response.json()["job"]["job_id"], "done")
    _wait_for_usage(client, 2)
    assert client.get(USAGE, params={"project_id": "laboratory"}).json()["totals"]["calls"] == 1
    assert client.post(USAGE + "/clear").json() == {"status": "ok", "deleted": 2}
    assert client.get(USAGE).json()["totals"]["calls"] == 0


def test_appearance_defaults_presets_and_corrupt_storage(client, local_data):
    path = local_data / "ui_appearance.json"
    defaults = client.get(APPEARANCE).json()["appearance"]
    assert defaults == appearance_api.DEFAULT_APPEARANCE
    assert defaults["theme_mode"] == "light" and defaults["color_style"] == "monochrome"
    assert defaults["button_style"] == "soft_tactile"
    assert defaults["custom_colors"]["bg"] == "#ffffff"
    assert not path.exists()
    legacy = {"theme_mode": "dark", "color_style": "editorial_paper"}
    local_data.mkdir()
    path.write_text(json.dumps(legacy))
    assert client.get(APPEARANCE).json()["appearance"] == {**defaults, **legacy}
    assert json.loads(path.read_text()) == legacy
    for style in ("editorial_paper", "custom"):
        response = client.put(APPEARANCE, json={
            "theme_mode": "dark", "color_style": style, "custom_colors": {"accent": "#Aabc09"},
        })
        assert response.status_code == 200
        saved = response.json()["appearance"]
        assert saved == client.get(APPEARANCE).json()["appearance"] == json.loads(path.read_text())
        assert saved["theme_mode"] == "dark" and saved["color_style"] == style
        assert saved["button_style"] == "soft_tactile"
        assert saved["custom_colors"] == {**defaults["custom_colors"], "accent": "#Aabc09"}
    for corrupt in ("{invalid", "[" * 2000 + "0" + "]" * 2000):
        path.write_text(corrupt)
        assert client.get(APPEARANCE).json()["appearance"] == defaults
        assert path.read_text() == corrupt


@pytest.mark.parametrize("style", [
    "claude_default", "cursor_default", "chatgpt_default", "vscode_default", "notion_default", "linear_default",
])
def test_appearance_persists_software_presets(client, local_data, style):
    for mode in ("light", "dark"):
        saved = {**appearance_api.DEFAULT_APPEARANCE, "theme_mode": mode, "color_style": style}
        response = client.put(APPEARANCE, json={"theme_mode": mode, "color_style": style})
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "appearance": saved}
        assert json.loads((local_data / "ui_appearance.json").read_text()) == saved
        with _client() as reopened:
            response = reopened.get(APPEARANCE)
            assert response.status_code == 200
            assert response.json() == {"status": "ok", "appearance": saved}


@pytest.mark.parametrize("style", ["soft_tactile", "airy_tint", "outline_clean", "solid_bold"])
def test_appearance_persists_button_styles(client, local_data, style):
    payload = {"theme_mode": "dark", "color_style": "slate_indigo", "button_style": style}
    saved = {**appearance_api.DEFAULT_APPEARANCE, **payload}
    response = client.put(APPEARANCE, json=payload)
    assert response.status_code == 200
    assert response.json()["appearance"] == saved
    assert json.loads((local_data / "ui_appearance.json").read_text()) == saved
    with _client() as reopened:
        assert reopened.get(APPEARANCE).json()["appearance"] == saved


@pytest.mark.parametrize("body", [
    {"theme_mode": "sepia"},
    {"color_style": "unknown"},
    {"button_style": "unknown"},
    {"custom_colors": {"accent": "red; background:url(x)"}},
    {"custom_colors": {"text": "#ffffff\n"}},
    {"custom_colors": {"border": "#123456"}},
])
def test_appearance_rejects_invalid_values(client, local_data, body):
    assert client.put(APPEARANCE, json=body).status_code == 422
    assert not local_data.exists()


def test_production_server_registers_both_modules(local_data):
    from app.backend.server import create_app

    client = TestClient(create_app())
    assert client.get(JOBS).json() == {"status": "ok", "active_count": 0, "jobs": []}
    assert client.get(USAGE).json()["totals"]["calls"] == 0
    assert client.get(APPEARANCE).json()["appearance"] == appearance_api.DEFAULT_APPEARANCE
    assert not (local_data / "usage_analytics.db").exists()
    assert not (local_data / "ui_appearance.json").exists()


def test_chat_records_exact_streaming_usage_and_estimates_sync(monkeypatch):
    class Model:
        model = "configured"
        _runtime_provider = "openai"

        def iter_chat_full(self, *a, **kw):
            yield {"text": "回答", "thinking": "思考"}
            yield {"done": True, "reported_model": "actual", "usage": {
                "available": True, "prompt_tokens": 0, "completion_tokens": 7,
                "completion_tokens_details": {"reasoning_tokens": 2},
            }}

        def chat_full(self, *a, **kw):
            return {"text": "回答", "thinking": "思考"}

    monkeypatch.setattr(chat, "build_llm_client", lambda: (Model(), ""))
    messages = [{"role": "user", "content": "问题"}]
    assert list(chat.iter_reply_deltas(messages, project_id="p1"))[0]["text"] == "回答"
    assert chat.generate_reply_full(messages) == ("回答", None, "思考")
    records = usage_analytics.query_usage_summary()["recent"]
    assert [(row["caller_agent"], row["model_name"], row["usage_source"]) for row in records] == [
        ("chat", "configured", "estimated"), ("project_chat", "actual", "exact_api"),
    ]
    assert [records[0][field] for field in ("output_tokens", "thinking_tokens")] == [3, 3]
    assert [records[1][field] for field in ("input_tokens", "output_tokens", "thinking_tokens")] == [0, 5, 2]


def test_cli_chat_is_counted_once_and_ledger_failure_is_isolated(monkeypatch):
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda agent: "/bin/fixture")
    monkeypatch.setattr(cli_agents, "_run_subprocess", lambda *a, **kw: (0, "回答", "", False))
    monkeypatch.setattr(chat, "build_llm_client", lambda: (cli_agents.CLIAgentClient("claude_code"), ""))
    messages = [{"role": "user", "content": "问题"}]
    assert chat.generate_reply_full(messages, project_id="p2") == ("回答", None, "")
    summary = usage_analytics.query_usage_summary()
    assert summary["totals"]["calls"] == 1
    assert summary["recent"][0]["project_id"] == "p2"

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("fixture")

    monkeypatch.setattr(usage_analytics, "record_usage", fail)
    assert chat.generate_reply_full(messages) == ("回答", None, "")
