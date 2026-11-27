"""临时库与假 agent 验证两步流程、权限、失败、停止和幂等。"""
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest

from executors.runner import Executor
from router import state
from router.cli import router_cli
from router.engine import evaluate_thread, intake, run_pass
from router.flows import (
    INPUT_FILES, MAX_WORK_FILE_BYTES, PROMPTS, _prepare, _read_file, _write_file,
    advance, process_effects, serve_pass,
)
from router.records import OutboxMessage, now_ts
from router.sources import manual_trigger, scan_server_log

RULES_FILE = Path(__file__).resolve().parents[2] / "router/rules_v0.json"
AGENT_WAIT_SECONDS = 120
SUMMARY = "本次任务运行了十项测试。结果全部通过，成功率为百分之百。没有需要人工处理的问题。"
STATUS = "# 任务\n\n## 1. 当前\n进行中\n\n## 2. 计划\n测试\n\n## 3. 记录\n- 原有记录\n"
APPEND_CODE = ("from pathlib import Path; p=Path('STATUS.draft.md'); "
               "s=Path('summary.md').read_text(encoding='utf-8'); "
               "p.write_text(p.read_text(encoding='utf-8')+'- 服务器任务摘要（路由器）：'+s, encoding='utf-8')")


def approve_rules(conn):
    rules = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    state.add_artifact_version(conn, "router-rules", "workflow_config", json.dumps(rules, ensure_ascii=False))
    state.approve_artifact(conn, "router-rules", 1, "user", "测试规则")
    return rules


def write_config(tmp_path, summarize=None):
    task = tmp_path / "task"
    task.mkdir()
    (task / "STATUS.md").write_text(STATUS, encoding="utf-8", newline="\n")
    log = tmp_path / "server.log"
    log.write_bytes(b"ten tests passed\nTEST_EXIT=0\n")
    config_path = tmp_path / "config.json"
    content = {"state_dir": str(tmp_path / "router"), "db": str(tmp_path / "state.db"),
               "tick_seconds": 1, "server_log": {"interval_seconds": 1, "files": [
                   {"node": "test", "path": str(log), "task_dir": str(task)}]},
               "executor": {"agent": "fake", "fake_scripts": {
                   "summarize": summarize if summarize is not None else {"steps": [{"message": SUMMARY}]},
                   "append": {"steps": [{"command": [sys.executable, "-c", APPEND_CODE]}]}}}}
    config_path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    return config_path


class FlowCase:
    """测试驱动每遍处理；只轮询已落库状态，不接执行者内存通知。"""

    def __init__(self, conn, config):
        self.conn, self.config = conn, config
        self.executor = Executor(config["db"], Path(config["state_dir"]) / "runs")
        self.last_scan = {}
        self.ticket_id = None

    def tick(self, now=None):
        now = time.time() if now is None else now
        result = run_pass(self.conn, self.config, now, self.last_scan)
        self.last_scan = result["last_scan"]
        progress = serve_pass(self.conn, self.config, self.executor, int(now * 1000))
        tickets = state.all_tickets(self.conn)
        if tickets:
            self.ticket_id = tickets[0].ticket_id
        return {**result, **progress}

    def ticket(self):
        return state.get_ticket(self.conn, self.ticket_id)

    def wait(self, target):
        deadline = time.monotonic() + AGENT_WAIT_SECONDS
        while time.monotonic() < deadline:
            self.tick()
            ticket = self.ticket()
            if target == "gate" and ticket.steps[1].decision_id and not state.pending_messages(self.conn):
                return ticket
            if target == "ended" and ticket.state == "ended" and not state.pending_messages(self.conn):
                return ticket
            time.sleep(0.02)
        pytest.fail(f"假执行者未到达 {target}：{self.ticket().to_dict()}")


def ledger(conn, name):
    return conn.execute("SELECT run_id FROM run_events WHERE name=? ORDER BY rowid", (name,)).fetchall()


def test_completed_flow_copy_receipts_attention_and_hashes(flow_case):
    case = flow_case
    original = Path(case.config["server_log"]["files"][0]["task_dir"]) / "STATUS.md"
    before = original.read_bytes()
    result = case.tick()
    assert result["steps"] == {"launched": 1, "done": 0, "failed": 0}
    ticket = case.wait("gate")
    workdir = Path(ticket.workdir)
    assert (workdir / "summary.md").read_bytes() == (SUMMARY + "\n").encode("utf-8")
    step = ticket.steps[0]
    hashes = [sha256((workdir / name).read_bytes()).hexdigest() for name in INPUT_FILES[step.step_id]]
    expected = json.dumps([step.step_id, PROMPTS[step.step_id], *hashes], ensure_ascii=False)
    assert step.input_hash == sha256(expected.encode("utf-8")).hexdigest()
    gate = state.pending_gates(case.conn)[0]
    assert gate.reason == [{"code": "gateBeforeStep", "values": {"step": "append"}}]
    assert gate.policy_version == ticket.mandate["policy_version"] and gate.outcome is None
    asks = case.conn.execute("SELECT message_id,status,text FROM outbox WHERE purpose='ask'").fetchall()
    assert len(asks) == 1 and asks[0][1] == "sent"
    assert SUMMARY in asks[0][2] and "task 的 STATUS.md 草稿" in asks[0][2]
    inbox = Path(case.config["state_dir"]) / "inbox.md"
    assert inbox.read_text(encoding="utf-8").count(f"<!-- message_id: {asks[0][0]} -->") == 1
    for _ in range(3):
        advance(case.conn, ticket, case.config, int(time.time() * 1000))
    assert len(state.runs_for_step(case.conn, ticket.ticket_id, "summarize")) == 1
    assert len(state.pending_gates(case.conn)) == 1 and not state.due_effects(case.conn, "launch", 10**15, 100)
    state.decide_gate(case.conn, gate.decision_id, "approved", by="user")
    ticket = case.wait("ended")
    assert ticket.ended["outcome"] == "completed" and ticket.ended["by"] == "router"
    assert [step.status for step in ticket.steps] == ["done", "done", "done"]
    draft = workdir / "STATUS.draft.md"
    assert SUMMARY.split("。", 1)[0] in draft.read_text(encoding="utf-8")
    assert original.read_bytes() == before
    assert ticket.steps[2].input_hash and ticket.steps[2].output_ref == {
        "path": "STATUS.draft.md", "sha256": sha256(draft.read_bytes()).hexdigest()}
    assert len(ledger(case.conn, "exec:fake")) == 2
    assert len(ledger(case.conn, "ask")) == len(ledger(case.conn, "notify")) == 1
    assert state.attention_summary(case.conn) == [{"ticket_id": ticket.ticket_id, "messages": 2,
                                                 "asks": 1, "unnecessary": 0}]
    assert case.conn.execute("SELECT purpose,status FROM outbox ORDER BY rowid").fetchall() == [
        ("ask", "sent"), ("notify", "sent")]
    runs = state.runs_for_step(case.conn, ticket.ticket_id, "summarize") + state.runs_for_step(case.conn, ticket.ticket_id, "append")
    assert [run.policy["sandbox"] for run in runs] == ["read-only", "workspace-write"]
    assert all(run.policy["untrusted_input"] and not run.policy["outbound"] and not run.policy["web_search"] for run in runs)
    assert case.tick()["steps"] == {"launched": 0, "done": 0, "failed": 0}
    assert inbox.read_text(encoding="utf-8").count("<!-- message_id:") == 2


def test_reject_skips_append_without_notify(flow_case):
    case = flow_case
    ticket = case.wait("gate")
    state.decide_gate(case.conn, ticket.steps[1].decision_id, "rejected", by="user")
    ticket = case.wait("ended")
    assert ticket.ended["outcome"] == "rejected" and ticket.ended["by"] == "human"
    assert ticket.ended["reason"] == "你驳回了"
    assert [step.status for step in ticket.steps] == ["done", "rejected", "skipped"]
    assert not state.runs_for_step(case.conn, ticket.ticket_id, "append")
    assert len(ledger(case.conn, "exec:fake")) == 1 and not ledger(case.conn, "notify")


@pytest.mark.parametrize("failure, attempts", [("测试明确失败", 1), ("429 Too Many Requests", 3)])
def test_failure_and_three_consecutive_infra_errors(flow_case, failure, attempts):
    case = flow_case
    case.config["executor"]["fake_scripts"]["summarize"] = {"fail": failure}
    ticket = case.wait("ended")
    runs = state.runs_for_step(case.conn, ticket.ticket_id, "summarize")
    assert len(runs) == ticket.steps[0].attempts == attempts
    assert ticket.ended["outcome"] == "failed" and ticket.ended["by"] == "executor"
    assert ticket.steps[0].status == "failed" and failure in ticket.steps[0].error
    text = case.conn.execute("SELECT text FROM outbox WHERE purpose='notify'").fetchone()[0]
    assert failure in text and runs[-1].run_id in text and "summarize" in text
    assert len(ledger(case.conn, "notify")) == 1


@pytest.mark.parametrize("script, error", [
    ({"steps": []}, "非空摘要"),
    ({"steps": [{"message": ""}]}, "非空摘要"),
])
def test_empty_summary_fails_validation(flow_case, script, error):
    flow_case.config["executor"]["fake_scripts"]["summarize"] = script
    ticket = flow_case.wait("ended")
    assert error in ticket.steps[0].error and not state.pending_gates(flow_case.conn)


@pytest.mark.parametrize("script, error", [
    ({"steps": []}, "哈希没有变化"),
    ({"steps": [{"write": {"path": "STATUS.draft.md", "text": "无关内容"}}]}, "第一句原文"),
])
def test_append_validation(flow_case, script, error):
    case = flow_case
    ticket = case.wait("gate")
    case.config["executor"]["fake_scripts"]["append"] = script
    state.decide_gate(case.conn, ticket.steps[1].decision_id, "approved", by="user")
    ticket = case.wait("ended")
    assert ticket.steps[2].status == "failed" and error in ticket.steps[2].error


def test_authorization_ceiling_from_rules(flow_case):
    case = flow_case
    rules = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    rules["rules"][0]["ticket"]["sandbox_max"] = "read-only"
    state.add_artifact_version(case.conn, "router-rules", "workflow_config", json.dumps(rules))
    state.approve_artifact(case.conn, "router-rules", 2, "user", "只读")
    ticket = case.wait("gate")
    assert ticket.mandate["limits"]["sandbox_max"] == "read-only"
    state.decide_gate(case.conn, ticket.steps[1].decision_id, "approved", by="user")
    ticket = case.wait("ended")
    assert ticket.steps[2].status == "failed" and "超过工单授权上限" in ticket.steps[2].error
    assert "read-only" in ticket.steps[2].error and not state.runs_for_step(case.conn, ticket.ticket_id, "append")


def test_log_truncation(flow_case):
    case = flow_case
    spec = case.config["server_log"]["files"][0]
    log = Path(spec["path"])
    log.write_bytes(b"x" * (1024 * 1024 + 100) + b"\nTEST_EXIT=0\n")
    ticket = case.wait("gate")
    content = (Path(ticket.workdir) / "input/log.txt").read_bytes()
    marker = "（日志已截断，仅保留最后 1 MB）\n".encode("utf-8")
    assert content == marker + log.read_bytes()[-1024 * 1024:]
    assert len(state.runs_for_step(case.conn, ticket.ticket_id, "summarize")) == 1


def test_unreadable_log_fails_before_launch(flow_case):
    case = flow_case
    event = scan_server_log(case.conn, case.config["server_log"]["files"][0])[0]
    intake(case.conn, event)
    rules = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    decision = evaluate_thread(case.conn, event.thread, rules, "router-rules@1", case.config["state_dir"])
    Path(case.config["server_log"]["files"][0]["path"]).unlink()
    ticket = state.get_ticket(case.conn, decision.ticket_id)
    advance(case.conn, ticket, case.config, int(time.time() * 1000))
    ticket = state.get_ticket(case.conn, decision.ticket_id)
    assert ticket.steps[0].status == "failed" and "日志读不到" in ticket.steps[0].error
    assert not state.runs_for_step(case.conn, ticket.ticket_id, "summarize")


def test_no_task_directory_makes_empty_draft(flow_case):
    case = flow_case
    case.config["server_log"]["files"][0].pop("task_dir")
    ticket = case.wait("gate")
    state.decide_gate(case.conn, ticket.steps[1].decision_id, "approved", by="user")
    ticket = case.wait("ended")
    assert ticket.ended["outcome"] == "completed"
    assert (Path(ticket.workdir) / "STATUS.draft.md").read_text(encoding="utf-8").startswith(
        "# STATUS 草稿\n\n## 3. 新结果\n\n")


def test_stop_running_summary_cancels_and_skips(flow_case):
    case = flow_case
    case.config["executor"]["fake_scripts"]["summarize"] = {
        "steps": [{"command": [sys.executable, "-c", "import time; time.sleep(30)"]}, {"message": SUMMARY}]}
    case.tick()
    ticket = case.ticket()
    run_id = ticket.steps[0].run_id
    assert state.get_run(case.conn, run_id).state == "running"
    intake(case.conn, manual_trigger("停止", stop=ticket.ticket_id))
    case.tick()
    deadline = time.monotonic() + 10
    while state.get_run(case.conn, run_id).state != "ended" and time.monotonic() < deadline:
        case.tick()
        time.sleep(0.02)
    assert state.get_run(case.conn, run_id).stop_reason == "cancelled"
    assert case.ticket().ended["outcome"] == "stopped"
    assert case.ticket().steps[0].status == "skipped"
    assert not ledger(case.conn, "notify") and not state.get_effect(case.conn, "cancel", run_id)


def test_start_exceptions_backoff_survives_advance_and_fail_third(flow_case):
    case = flow_case
    executor = Mock()
    executor.start.side_effect = OSError("无法启动测试执行者")
    now = time.time() + 1
    run_pass(case.conn, case.config, now, {})
    serve_pass(case.conn, case.config, executor, int(now * 1000))
    ticket = state.open_tickets(case.conn)[0]
    effect_key = f"{ticket.ticket_id}:summarize"
    first = state.get_effect(case.conn, "launch", effect_key)
    assert first.attempts == 1 and first.due_ms == int(now * 1000) + 5000
    advance(case.conn, ticket, case.config, int(now * 1000) + 1000)
    assert state.get_effect(case.conn, "launch", effect_key) == first
    serve_pass(case.conn, case.config, executor, int((now + 5) * 1000))
    second = state.get_effect(case.conn, "launch", effect_key)
    assert second.attempts == 2 and second.due_ms == int((now + 5) * 1000) + 10_000
    result = serve_pass(case.conn, case.config, executor, int((now + 15) * 1000))
    assert result["steps"]["failed"] == 1 and executor.start.call_count == 3
    assert state.get_ticket(case.conn, ticket.ticket_id).ended["outcome"] == "failed"
    assert state.get_effect(case.conn, "launch", effect_key) is None


def test_gate_cli_full_prefix_ambiguous_and_pending_only(flow_case, capsys):
    case = flow_case
    ticket = case.wait("gate")
    decision_id = ticket.steps[1].decision_id
    config_path = Path(case.config["db"]).parent / "config.json"
    assert router_cli(["approve", "missing", "--config", str(config_path)]) == 2
    assert "待批闸门" in capsys.readouterr().err
    gate = state.get_decision(case.conn, decision_id)
    other_id = decision_id[:8] + ("1" if decision_id[8] != "1" else "2") + decision_id[9:]
    state.insert_decision(case.conn, replace(gate, decision_id=other_id))
    assert router_cli(["approve", decision_id[:8], "--config", str(config_path)]) == 2
    assert "前缀不唯一" in capsys.readouterr().err
    assert router_cli(["reject", other_id, "--config", str(config_path)]) == 0
    assert "已驳回，下一遍处理" in capsys.readouterr().out
    assert router_cli(["approve", decision_id[:8], "--config", str(config_path)]) == 0
    assert "已批准，下一遍处理" in capsys.readouterr().out
    assert router_cli(["reject", decision_id, "--config", str(config_path)]) == 2
    assert "待批闸门" in capsys.readouterr().err


def test_infra_error_then_success_keeps_attempts(flow_case):
    case = flow_case
    case.config["executor"]["fake_scripts"]["summarize"] = {"fail": "429 Too Many Requests"}
    case.tick()
    deadline = time.monotonic() + AGENT_WAIT_SECONDS
    run_id = case.ticket().steps[0].run_id
    while state.get_run(case.conn, run_id).state == "running" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert state.get_run(case.conn, run_id).stop_reason == "infra_error"
    case.config["executor"]["fake_scripts"]["summarize"] = {"steps": [{"message": SUMMARY}]}
    ticket = case.wait("gate")
    assert ticket.steps[0].attempts == 2 and ticket.steps[0].status == "done"
    assert not ledger(case.conn, "notify")


def test_scan_only_intakes_and_evaluates_without_flow_or_delivery(flow_case, monkeypatch, capsys):
    recover_call = Mock(side_effect=AssertionError("scan 不应恢复其他进程的运行"))
    create_executor = Mock(side_effect=AssertionError("scan 不应创建执行者"))
    progress = Mock(side_effect=AssertionError("scan 不应推进流程或处理副作用"))
    monkeypatch.setattr("router.cli.flows.recover", recover_call)
    monkeypatch.setattr("router.cli.flows.serve_pass", progress)
    monkeypatch.setattr("router.cli._executor", create_executor)
    state.enqueue_effect(flow_case.conn, "cancel", "other-process-run", {})
    state.send_message(flow_case.conn, OutboxMessage("scan-notify", "notify", "等待常驻进程送信", now_ts()))
    config_path = Path(flow_case.config["db"]).parent / "config.json"
    assert router_cli(["scan", "--config", str(config_path)]) == 0
    recover_call.assert_not_called()
    create_executor.assert_not_called()
    progress.assert_not_called()
    ticket = state.open_tickets(flow_case.conn)[0]
    assert state.get_effect(flow_case.conn, "launch", f"{ticket.ticket_id}:summarize") is None
    assert ticket.steps[0].status == "pending" and ticket.steps[0].input_hash is None
    assert flow_case.conn.execute("SELECT COUNT(*) FROM executor_runs").fetchone()[0] == 0
    assert state.get_effect(flow_case.conn, "cancel", "other-process-run") is not None
    assert state.get_message(flow_case.conn, "scan-notify").status == "pending"
    assert not (Path(flow_case.config["state_dir"]) / "inbox.md").exists()
    assert "推进流程、派执行者和送信要等常驻的 serve 处理" in capsys.readouterr().out


def test_serve_work_query_includes_open_flows_and_any_effect(flow_case):
    case = flow_case
    assert not state.has_serve_work(case.conn)
    state.send_message(case.conn, OutboxMessage("pending-reply", "notify", "待送消息", now_ts()))
    assert state.has_serve_work(case.conn)
    state.mark_dropped(case.conn, "pending-reply", "测试清理")
    assert not state.has_serve_work(case.conn)
    run_pass(case.conn, case.config, time.time(), {})
    assert state.has_serve_work(case.conn)
    ticket = state.open_tickets(case.conn)[0]
    ticket.state = "ended"
    ticket.ended = {"at": now_ts(), "by": "human", "outcome": "stopped", "reason": "测试清理"}
    state.save_ticket(case.conn, ticket)
    assert not state.has_serve_work(case.conn)
    state.enqueue_effect(case.conn, "cancel", "future-cancel", {}, now_ms=0, due_ms=10**15)
    assert state.has_serve_work(case.conn)


def test_serve_pass_only_reads_open_flow_snapshot(flow_case, monkeypatch):
    case = flow_case
    run_pass(case.conn, case.config, time.time(), {})
    ticket = state.open_tickets(case.conn)[0]
    historical = replace(ticket, ticket_id="ended-history", state="ended",
                         steps=[replace(step, status="done") for step in ticket.steps],
                         ended={"at": now_ts(), "by": "router", "outcome": "completed", "reason": None})
    state.insert_ticket(case.conn, historical)
    read_ticket = Mock(wraps=state.get_ticket)
    monkeypatch.setattr("router.flows.state.get_ticket", read_ticket)
    monkeypatch.setattr("router.flows.state.all_tickets", Mock(side_effect=AssertionError("不得遍历历史工单")))
    result = serve_pass(case.conn, case.config, None, int(time.time() * 1000))
    assert result == {"steps": {"launched": 0, "done": 0, "failed": 0},
                      "messages": {"sent": 0}, "errors": []}
    assert read_ticket.call_count >= 1
    assert all(call.args[1] == ticket.ticket_id for call in read_ticket.call_args_list)


class SlowLogRead:
    """模拟三秒远端读取，让另一个连接在准备期间实际写入。"""

    def __init__(self, conn):
        self.conn = conn
        self.entered = threading.Event()

    def __call__(self, spec):
        assert not self.conn.in_transaction
        self.entered.set()
        time.sleep(3)
        return b"TEST_EXIT=0\n"


class ConcurrentIntake(threading.Thread):
    def __init__(self, db, entered):
        super().__init__(daemon=True)
        self.db, self.entered = db, entered
        self.elapsed = None
        self.errors = []

    def run(self):
        try:
            with closing(state.open_router_state(self.db)) as conn:
                conn.execute("PRAGMA busy_timeout=1000")
                assert self.entered.wait(10)
                started = time.monotonic()
                assert intake(conn, manual_trigger("准备期间也能提交事件")) == "stored"
                self.elapsed = time.monotonic() - started
        except Exception as exc:
            self.errors.append(exc)


def test_slow_preparation_releases_database_writer(flow_case, monkeypatch):
    case = flow_case
    reader = SlowLogRead(case.conn)
    worker = ConcurrentIntake(case.config["db"], reader.entered)
    monkeypatch.setattr("router.flows.read_log", reader)
    worker.start()
    try:
        run_pass(case.conn, case.config, time.time(), {})
        serve_pass(case.conn, case.config, None, int(time.time() * 1000))
    finally:
        worker.join(5)
    assert not worker.is_alive() and not worker.errors
    assert worker.elapsed is not None and worker.elapsed < 1
    assert state.queued_by_thread(case.conn)


def test_non_owner_keeps_cancel_for_owner(flow_case):
    case = flow_case
    case.config["executor"]["fake_scripts"]["summarize"] = {
        "steps": [{"command": [sys.executable, "-c", "import time; time.sleep(30)"]}]}
    case.tick()
    run_id = case.ticket().steps[0].run_id
    now_ms = int(time.time() * 1000)
    state.enqueue_effect(case.conn, "cancel", run_id, {}, now_ms=now_ms)
    non_owner = Executor(case.config["db"], Path(case.config["state_dir"]) / "runs")
    process_effects(case.conn, case.config, non_owner, now_ms)
    effect = state.get_effect(case.conn, "cancel", run_id)
    assert effect is not None and effect.due_ms == now_ms + 5000
    assert state.get_run(case.conn, run_id).state == "running"


@pytest.mark.skipif(sys.platform == "win32", reason="假 agent 创建符号链接需 POSIX 权限")
def test_append_link_rejected_and_repreparation_does_not_follow_it(flow_case, tmp_path):
    case = flow_case
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"outside must stay unchanged\n")
    before = outside.read_bytes()
    code = ("from pathlib import Path; p=Path('STATUS.draft.md'); p.unlink(); "
            f"p.symlink_to({str(outside)!r})")
    case.config["executor"]["fake_scripts"]["append"] = {"steps": [{"command": [sys.executable, "-c", code]}]}
    ticket = case.wait("gate")
    state.decide_gate(case.conn, ticket.steps[1].decision_id, "approved", by="user")
    ticket = case.wait("ended")
    assert ticket.steps[2].status == "failed" and "产物是指向工作目录外的链接，拒绝" in ticket.steps[2].error
    assert outside.read_bytes() == before
    assert not case.conn.in_transaction
    _prepare(case.conn, ticket, ticket.steps[2], case.config)
    assert outside.read_bytes() == before
    assert not (Path(ticket.workdir) / "STATUS.draft.md").is_symlink()


@pytest.mark.parametrize("filename", ["summary.md", "input/log.txt"])
def test_reading_work_files_rejects_links(flow_case, tmp_path, filename):
    case = flow_case
    ticket = case.wait("gate")
    target = tmp_path / "external-summary"
    target.write_bytes(b"private external data")
    path = Path(ticket.workdir) / filename
    path.unlink()
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("当前环境不允许创建符号链接")
    with pytest.raises(ValueError, match="产物是指向工作目录外的链接，拒绝"):
        _read_file(Path(ticket.workdir), filename)
    assert target.read_bytes() == b"private external data"


def test_append_cannot_replace_approved_summary(flow_case):
    case = flow_case
    script = {"steps": [
        {"write": {"path": "summary.md", "text": "伪造的摘要。"}},
        {"write": {"path": "STATUS.draft.md", "text": "## 3. 新结果\n- 伪造的摘要。"}}]}
    ticket = case.wait("gate")
    case.config["executor"]["fake_scripts"]["append"] = script
    state.decide_gate(case.conn, ticket.steps[1].decision_id, "approved", by="user")
    ticket = case.wait("ended")
    assert ticket.steps[2].status == "failed" and "第二步改动了已批准的摘要" in ticket.steps[2].error


def test_stop_closes_pending_gate_drops_question_and_refuses_approval(flow_case, capsys):
    case = flow_case
    case.tick()
    ticket = case.ticket()
    deadline = time.monotonic() + AGENT_WAIT_SECONDS
    while state.get_run(case.conn, ticket.steps[0].run_id).state == "running" and time.monotonic() < deadline:
        time.sleep(0.02)
    advance(case.conn, ticket, case.config, int(time.time() * 1000))
    ticket = case.ticket()
    gate_id = ticket.steps[1].decision_id
    assert gate_id and state.pending_messages(case.conn)[0].purpose == "ask"
    intake(case.conn, manual_trigger("停掉待批工单", stop=ticket.ticket_id))
    run_pass(case.conn, case.config, time.time(), case.last_scan)
    gate = state.get_decision(case.conn, gate_id)
    assert gate.outcome == "rejected" and gate.decided_by == "router"
    assert not state.pending_gates(case.conn)
    message = case.conn.execute("SELECT status,dropped_reason FROM outbox WHERE purpose='ask'").fetchone()
    assert message == ("dropped", "工单已结束")
    config_path = Path(case.config["db"]).parent / "config.json"
    assert router_cli(["approve", gate_id[:8], "--config", str(config_path)]) == 2
    assert "工单已结束，不能再批" in capsys.readouterr().err


class StopDuringPreparation:
    """准备期间在另一连接停单，覆盖成功和失败结果的二次复核。"""

    def __init__(self, db, fail):
        self.db, self.fail = db, fail

    def __call__(self, conn, ticket, step, config):
        assert not conn.in_transaction
        with closing(state.open_router_state(self.db)) as other:
            request = manual_trigger("准备期间停单", stop=ticket.ticket_id)
            intake(other, request)
            rules = json.loads(state.latest_approved(other, "router-rules")[1])
            evaluate_thread(other, request.thread, rules, "router-rules@1", config["state_dir"])
        if self.fail:
            raise OSError("模拟准备输入失败")
        return _prepare(conn, ticket, step, config)


@pytest.mark.parametrize("fail", [False, True])
def test_stop_during_preparation_discards_result(flow_case, monkeypatch, fail):
    case = flow_case
    monkeypatch.setattr("router.flows._prepare", StopDuringPreparation(case.config["db"], fail))
    run_pass(case.conn, case.config, time.time(), {})
    result = serve_pass(case.conn, case.config, None, int(time.time() * 1000))
    ticket = state.all_tickets(case.conn)[0]
    assert ticket.ended["outcome"] == "stopped" and ticket.steps[0].status == "skipped"
    assert ticket.steps[0].input_hash is None
    assert state.get_effect(case.conn, "launch", f"{ticket.ticket_id}:summarize") is None
    assert result["steps"]["failed"] == 0
    assert case.conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0


class FailFirstRunningSave:
    """只让 start 成功之后的步骤回填失败，运行本身仍由执行者落库。"""

    def __init__(self, original, step_id):
        self.original, self.step_id = original, step_id
        self.failed = False

    def __call__(self, conn, ticket, at=None):
        step = next(item for item in ticket.steps if item.step_id == self.step_id)
        if not self.failed and step.status == "running" and step.run_id is not None:
            self.failed = True
            raise sqlite3.OperationalError("database is locked")
        return self.original(conn, ticket, at=at)


@pytest.mark.parametrize("step_id", ["summarize", "append"])
def test_launch_attaches_run_after_step_save_was_busy(flow_case, monkeypatch, step_id):
    case = flow_case
    if step_id == "append":
        ticket = case.wait("gate")
        state.decide_gate(case.conn, ticket.steps[1].decision_id, "approved", by="user")
    else:
        run_pass(case.conn, case.config, time.time(), {})
        ticket = state.open_tickets(case.conn)[0]
        case.ticket_id = ticket.ticket_id
    now_ms = int(time.time() * 1000)
    serve_pass(case.conn, case.config, None, now_ms)
    saving = FailFirstRunningSave(state.save_ticket, step_id)
    start = Mock(wraps=case.executor.start)
    monkeypatch.setattr("router.flows.state.save_ticket", saving)
    monkeypatch.setattr(case.executor, "start", start)
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        serve_pass(case.conn, case.config, case.executor, now_ms)
    assert saving.failed and start.call_count == 1
    runs = state.runs_for_step(case.conn, ticket.ticket_id, step_id)
    assert len(runs) == 1
    pending = next(item for item in case.ticket().steps if item.step_id == step_id)
    assert pending.status == "pending" and pending.run_id is None
    result = serve_pass(case.conn, case.config, case.executor, now_ms + 301_000)
    attached = next(item for item in case.ticket().steps if item.step_id == step_id)
    assert result["steps"]["launched"] == 0 and start.call_count == 1
    assert attached.status == "running" and attached.run_id == runs[0].run_id and attached.attempts == 1
    assert attached.started_at == runs[0].started_at
    assert state.get_effect(case.conn, "launch", f"{ticket.ticket_id}:{step_id}") is None
    completed = case.wait("gate" if step_id == "summarize" else "ended")
    assert next(item for item in completed.steps if item.step_id == step_id).status == "done"
    assert len(state.runs_for_step(case.conn, ticket.ticket_id, step_id)) == start.call_count == 1


@pytest.mark.skipif(os.name == "nt", reason="本条在 POSIX 验证根符号链接；Windows 目录联接由专用用例验收")
def test_linked_work_root_rejects_both_read_and_write(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    original = outside / "file.md"
    original.write_bytes(b"outside data")
    workdir = tmp_path / "work"
    workdir.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="产物是指向工作目录外的链接，拒绝"):
        _read_file(workdir, "file.md")
    with pytest.raises(ValueError, match="产物是指向工作目录外的链接，拒绝"):
        _write_file(workdir, "file.md", b"must not overwrite")
    assert original.read_bytes() == b"outside data"


@pytest.mark.skipif(os.name != "nt", reason="目录联接仅在 Windows/Python 3.12 验收，POSIX 跳过")
@pytest.mark.parametrize("location", ["root", "parent"])
def test_windows_junction_rejects_both_read_and_write(tmp_path, location):
    outside = tmp_path / "outside"
    outside.mkdir()
    original = outside / "file.md"
    original.write_bytes(b"outside data")
    workdir = tmp_path / "work"
    if location == "parent":
        workdir.mkdir()
    junction = workdir if location == "root" else workdir / "input"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                   check=True, capture_output=True)
    name = "file.md" if location == "root" else "input/file.md"
    try:
        with pytest.raises(ValueError, match="产物是指向工作目录外的链接，拒绝"):
            _read_file(workdir, name)
        with pytest.raises(ValueError, match="产物是指向工作目录外的链接，拒绝"):
            _write_file(workdir, name, b"must not overwrite")
        assert original.read_bytes() == b"outside data"
    finally:
        # rmdir 只移除本测试创建的联接入口，不遍历目标目录。
        os.rmdir(junction)


def test_work_file_hard_link_is_rejected(tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"external file")
    workdir = tmp_path / "work"
    workdir.mkdir()
    try:
        os.link(outside, workdir / "summary.md")
    except OSError:
        pytest.skip("当前文件系统不支持创建硬链接")
    with pytest.raises(ValueError, match="硬链接"):
        _read_file(workdir, "summary.md")
    assert outside.read_bytes() == b"external file"


class OpenDifferentFile:
    def __init__(self, original, other):
        self.original, self.other = original, other
        self.descriptor = None

    def __call__(self, path, flags):
        self.descriptor = self.original(self.other, flags)
        return self.descriptor


def test_work_file_opened_identity_must_match_lstat(tmp_path, monkeypatch):
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "summary.md").write_bytes(b"expected file")
    outside = tmp_path / "other.md"
    outside.write_bytes(b"unexpected file")
    opener = OpenDifferentFile(os.open, outside)
    monkeypatch.setattr("router.flows.os.open", opener)
    with pytest.raises(ValueError, match="产物在检查后被替换，拒绝"):
        _read_file(workdir, "summary.md")
    with pytest.raises(OSError):
        os.fstat(opener.descriptor)


def test_append_oversized_draft_fails(flow_case):
    case = flow_case
    ticket = case.wait("gate")
    code = ("from pathlib import Path; "
            f"Path('STATUS.draft.md').write_bytes(b'x' * {MAX_WORK_FILE_BYTES + 1})")
    case.config["executor"]["fake_scripts"]["append"] = {"steps": [{"command": [sys.executable, "-c", code]}]}
    state.decide_gate(case.conn, ticket.steps[1].decision_id, "approved", by="user")
    failed = case.wait("ended")
    assert failed.ended["outcome"] == "failed"
    assert failed.steps[2].status == "failed" and "产物超过 4 MB，拒绝读取" in failed.steps[2].error


class OpenAfterGrowingFile:
    def __init__(self, original):
        self.original = original

    def __call__(self, path, flags):
        with path.open("ab") as destination:
            destination.write(b"x" * MAX_WORK_FILE_BYTES)
        return self.original(path, flags)


def test_work_file_growth_after_lstat_is_bounded(tmp_path, monkeypatch):
    (tmp_path / "summary.md").write_bytes(b"x")
    monkeypatch.setattr("router.flows.os.open", OpenAfterGrowingFile(os.open))
    with pytest.raises(ValueError, match="产物超过 4 MB，拒绝读取"):
        _read_file(tmp_path, "summary.md")
