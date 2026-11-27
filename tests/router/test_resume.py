"""真实常驻进程被 SIGKILL 后重启；全部执行者为本地假 agent。"""
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from router import state
from router.cli import router_cli
from router.config import load_config
from router.engine import evaluate_thread, intake
from router.flows import recover, serve_pass
from router.records import ExecutorRun, now_ts
from router.rules import check_rules
from router.sources import scan_server_log
from tests.router.test_flows import SUMMARY, approve_rules, write_config

REPO = Path(__file__).resolve().parents[2]
AGENT_WAIT_SECONDS = 120


class RouterProcess:
    """日志写临时文件，避免无人读取的 PIPE 阻塞常驻进程。"""

    def __init__(self, config_path):
        self.config_path = config_path
        self.config = load_config(config_path)
        self.process = None
        self.output = None

    def start(self):
        environment = dict(os.environ)
        environment["ASSISTANT_DATA_DIR"] = str(self.config_path.parent)
        self.output = (self.config_path.parent / "serve.log").open("ab", buffering=0)
        self.process = subprocess.Popen(
            [sys.executable, "-m", "router", "serve", "--config", str(self.config_path)],
            cwd=REPO, env=environment, stdout=self.output, stderr=subprocess.STDOUT)

    def kill(self):
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=10)
        if self.output is not None:
            self.output.close()

    def stop(self):
        try:
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=10)
        finally:
            if self.output is not None:
                self.output.close()

    def wait(self, target, marker=None):
        deadline = time.monotonic() + AGENT_WAIT_SECONDS
        while time.monotonic() < deadline:
            assert self.process.poll() is None, (self.config_path.parent / "serve.log").read_text(encoding="utf-8")
            with closing(state.open_router_state(self.config["db"])) as conn:
                tickets = state.all_tickets(conn)
                if tickets:
                    ticket = tickets[0]
                    if target == "gate" and ticket.steps[1].decision_id:
                        return ticket
                    if target == "completed" and ticket.ended and ticket.ended["outcome"] == "completed":
                        return ticket
                    if (target == "running" and ticket.steps[0].status == "running"
                            and marker is not None and marker.exists()):
                        return ticket
            time.sleep(0.5)
        pytest.fail("常驻进程未到达 " + target + "：" + (self.config_path.parent / "serve.log").read_text(encoding="utf-8"))


def prepare_server(tmp_path, summarize=None):
    config_path = write_config(tmp_path, summarize)
    config = load_config(config_path)
    state.connect_router_state(config["db"]).close()
    with closing(state.open_router_state(config["db"])) as conn:
        approve_rules(conn)
    # 常驻进程启动后再写结束行。
    Path(config["server_log"]["files"][0]["path"]).write_bytes(b"running\n")
    return config_path, config


def finish_log(config):
    with Path(config["server_log"]["files"][0]["path"]).open("ab") as destination:
        destination.write(b"TEST_EXIT=0\n")
        destination.flush()
        os.fsync(destination.fileno())


def wait_inbox(config, count):
    """工单完成和消息送达属于同一遍的两个阶段，允许它们之间短暂空窗。"""
    path = Path(config["state_dir"]) / "inbox.md"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if path.exists() and path.read_text(encoding="utf-8").count("<!-- message_id:") == count:
            return path.read_text(encoding="utf-8")
        time.sleep(0.1)
    pytest.fail("收件箱未送达预期消息数")


def cleanup_agents(config):
    """只清理本测试临时库中仍在跑的假 agent 进程组，覆盖断言中途失败。"""
    with closing(state.open_router_state(config["db"])) as conn:
        runs = state.running_runs(conn)
    for run in runs:
        if run.agent == "fake" and run.pid is not None:
            try:
                os.killpg(run.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.skipif(os.name == "nt", reason="要求用 Linux SIGKILL 验证崩溃恢复")
def test_killed_at_gate_resumes_without_summary_redo(tmp_path):
    config_path, config = prepare_server(tmp_path)
    first, second = RouterProcess(config_path), RouterProcess(config_path)
    try:
        first.start()
        finish_log(config)
        ticket = first.wait("gate")
        wait_inbox(config, 1)
        first.kill()
        assert first.process.returncode == -signal.SIGKILL
        with closing(state.open_router_state(config["db"])) as conn:
            runs = state.runs_for_step(conn, ticket.ticket_id, "summarize")
            assert len(runs) == 1 and runs[0].stop_reason == "completed"
            gate_before = state.get_decision(conn, ticket.steps[1].decision_id).to_dict()
            summary_before = state.get_ticket(conn, ticket.ticket_id).steps[0].to_dict()
        second.start()
        second.wait("gate")
        with closing(state.open_router_state(config["db"])) as conn:
            assert state.get_decision(conn, ticket.steps[1].decision_id).to_dict() == gate_before
            assert state.get_ticket(conn, ticket.ticket_id).steps[0].to_dict() == summary_before
        assert router_cli(["approve", ticket.steps[1].decision_id[:8], "--config", str(config_path)]) == 0
        completed = second.wait("completed")
        text = wait_inbox(config, 2)
        assert [step.status for step in completed.steps] == ["done", "done", "done"]
        assert text.count(" · 问你 · ") == text.count(" · 通知 · ") == 1
        with closing(state.open_router_state(config["db"])) as conn:
            assert len(state.runs_for_step(conn, ticket.ticket_id, "summarize")) == 1
            assert len(state.runs_for_step(conn, ticket.ticket_id, "append")) == 1
            assert conn.execute("SELECT name FROM run_events WHERE name='exec:fake'").fetchall() == [
                ("exec:fake",), ("exec:fake",)]
            assert len(conn.execute("SELECT name FROM run_events WHERE name IN ('ask','notify')").fetchall()) == 2
    finally:
        first.stop()
        second.stop()
        cleanup_agents(config)


@pytest.mark.skipif(os.name == "nt", reason="要求用 Linux SIGKILL 和进程组清理验证崩溃恢复")
def test_killed_mid_summary_revokes_token_and_relaunches(tmp_path):
    marker = tmp_path / "first-attempt"
    # 第一次写标记后睡眠，第二次看到同一个标记就立即完成；不更改重启配置。
    code = ("from pathlib import Path; import time; "
            f"p=Path({str(marker)!r}); seen=p.exists(); p.touch(); time.sleep(0 if seen else 30)")
    script = {"steps": [{"command": [sys.executable, "-c", code]}, {"message": SUMMARY}]}
    config_path, config = prepare_server(tmp_path, script)
    content = json.loads(config_path.read_text(encoding="utf-8"))
    # 只生成令牌，不发 MCP 请求；保留一个不可访问的本地地址。
    content["executor"]["mcp_url"] = "http://127.0.0.1:1/mcp"
    config_path.write_text(json.dumps(content), encoding="utf-8")
    first, second = RouterProcess(config_path), RouterProcess(config_path)
    orphan_pid = None
    try:
        first.start()
        finish_log(config)
        ticket = first.wait("running", marker)
        first.kill()
        with closing(state.open_router_state(config["db"])) as conn:
            original = state.get_run(conn, ticket.steps[0].run_id)
            orphan_pid = original.pid
            assert original.state == "running" and original.token_hash and original.token_revoked_at is None
        second.start()
        ticket = second.wait("gate")
        with closing(state.open_router_state(config["db"])) as conn:
            runs = state.runs_for_step(conn, ticket.ticket_id, "summarize")
            assert len(runs) == 2 and runs[0].stop_reason == "interrupted"
            assert runs[0].token_revoked_at is not None
            assert state.active_run_by_token_hash(conn, runs[0].token_hash) is None
            assert runs[1].stop_reason == "completed"
            assert ticket.steps[0].attempts == 2 and ticket.steps[0].status == "done"
        assert router_cli(["approve", ticket.steps[1].decision_id, "--config", str(config_path)]) == 0
        completed = second.wait("completed")
        assert [step.status for step in completed.steps] == ["done", "done", "done"]
        wait_inbox(config, 2)
    finally:
        first.stop()
        second.stop()
        cleanup_agents(config)
        # 生产恢复明确不杀遗留进程；测试拥有刚创建的假 agent 组，在此清理睡眠子进程。
        if orphan_pid is not None:
            try:
                os.killpg(orphan_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def open_log_ticket(conn, config):
    event = scan_server_log(conn, config["server_log"]["files"][0])[0]
    intake(conn, event)
    rules = state.latest_approved(conn, "router-rules")[1]
    decision = evaluate_thread(conn, event.thread, check_rules(rules), "router-rules@1", config["state_dir"])
    return state.get_ticket(conn, decision.ticket_id)


def test_recover_catches_run_before_step_link_and_is_idempotent(tmp_path):
    config_path, config = prepare_server(tmp_path)
    finish_log(config)
    with closing(state.open_router_state(config["db"])) as conn:
        ticket = open_log_ticket(conn, config)
        run = ExecutorRun("orphan-run", "fake", ticket.workdir,
                          {"sandbox": "read-only", "web_search": False, "outbound": False, "untrusted_input": True},
                          now_ts(), ticket_id=ticket.ticket_id, step_id="summarize", token_hash="a" * 64)
        state.insert_run(conn, run)
        recover(conn, time.time())
        recovered = state.get_ticket(conn, ticket.ticket_id)
        assert recovered.steps[0].status == "pending" and recovered.steps[0].attempts == 1
        assert state.get_run(conn, run.run_id).stop_reason == "interrupted"
        assert state.get_run(conn, run.run_id).token_revoked_at is not None
        snapshot = recovered.to_dict()
        recover(conn, time.time())
        assert state.get_ticket(conn, ticket.ticket_id).to_dict() == snapshot


def test_recover_preserves_start_failure_backoff(tmp_path):
    config_path, config = prepare_server(tmp_path)
    finish_log(config)
    with closing(state.open_router_state(config["db"])) as conn:
        ticket = open_log_ticket(conn, config)
        now_ms = int(time.time() * 1000)
        serve_pass(conn, config, None, now_ms)
        effect = state.get_effect(conn, "launch", f"{ticket.ticket_id}:summarize")
        state.fail_effect(conn, effect, "启动失败", now_ms, 5000, 300_000)
        failed = state.get_effect(conn, "launch", effect.key)
        recover(conn, time.time())
        assert state.get_effect(conn, "launch", effect.key) == failed


def test_recover_adopts_completed_run_before_step_link(tmp_path):
    config_path, config = prepare_server(tmp_path)
    finish_log(config)
    with closing(state.open_router_state(config["db"])) as conn:
        ticket = open_log_ticket(conn, config)
        serve_pass(conn, config, None, int(time.time() * 1000))
        run = ExecutorRun("completed-orphan", "fake", ticket.workdir,
                          {"sandbox": "read-only", "web_search": False, "outbound": False, "untrusted_input": True},
                          now_ts(), ticket_id=ticket.ticket_id, step_id="summarize")
        state.insert_run(conn, run)
        state.finish_run(conn, run.run_id, "completed", last_message=SUMMARY)
        recover(conn, time.time())
        serve_pass(conn, config, None, int(time.time() * 1000))
        ticket = state.get_ticket(conn, ticket.ticket_id)
        assert ticket.steps[0].status == "done" and ticket.steps[0].attempts == 1
        assert len(state.runs_for_step(conn, ticket.ticket_id, "summarize")) == 1
        assert ticket.steps[1].decision_id and state.get_effect(conn, "launch", f"{ticket.ticket_id}:summarize") is None


@pytest.mark.skipif(os.name == "nt", reason="真实进程验证 POSIX flock 与 SIGKILL 后锁释放")
def test_second_serve_cannot_interrupt_first_process(tmp_path):
    marker = tmp_path / "running-marker"
    code = ("from pathlib import Path; import time; "
            f"Path({str(marker)!r}).touch(); time.sleep(240)")
    config_path, config = prepare_server(tmp_path, {
        "steps": [{"command": [sys.executable, "-c", code]}, {"message": SUMMARY}]})
    content = json.loads(config_path.read_text(encoding="utf-8"))
    content["executor"]["mcp_url"] = "http://127.0.0.1:1/mcp"
    config_path.write_text(json.dumps(content), encoding="utf-8")
    first, second = RouterProcess(config_path), RouterProcess(config_path)
    try:
        first.start()
        finish_log(config)
        ticket = first.wait("running", marker)
        run_id = ticket.steps[0].run_id
        with closing(state.open_router_state(config["db"])) as conn:
            before = state.get_run(conn, run_id)
            assert before.token_hash and before.token_revoked_at is None
        second.start()
        assert second.process.wait(timeout=30) != 0
        assert "这个状态目录已经有一个 serve 在跑，先停掉它再起" in (
            tmp_path / "serve.log").read_text(encoding="utf-8")
        assert first.process.poll() is None
        with closing(state.open_router_state(config["db"])) as conn:
            run = state.get_run(conn, run_id)
            assert run.state == "running" and run.token_revoked_at is None
            assert state.active_run_by_token_hash(conn, run.token_hash) is not None
            assert len(state.runs_for_step(conn, ticket.ticket_id, "summarize")) == 1
            assert state.get_ticket(conn, ticket.ticket_id).steps[0].run_id == run_id
    finally:
        first.stop()
        second.stop()
        cleanup_agents(config)
