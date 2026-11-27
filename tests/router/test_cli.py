"""直接调用 CLI；临时配置和本地状态库，执行者仅使用假 agent。"""
import json
import signal
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from router import state
from router.cli import _summary, _ticket, router_cli

RULES_FILE = Path(__file__).resolve().parents[2] / "router" / "rules_v0.json"


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"state_dir": str(tmp_path / "router"),
                                "db": str(tmp_path / "state.db"), "tick_seconds": 1,
                                "executor": {"agent": "fake", "fake_scripts": {
                                    "summarize": {"steps": [{"message": "任务完成。测试通过。无需处理。"}]},
                                    "append": {"steps": []}}}}), encoding="utf-8")
    return path


def call(config, *arguments):
    return router_cli([*arguments, "--config", str(config)])


def test_rules_lifecycle_and_config_positions(config, capsys):
    assert router_cli(["--config", str(config), "rules", "show"]) == 0
    assert "还没有批准的规则" in capsys.readouterr().out
    assert call(config, "rules", "load", str(RULES_FILE)) == 0
    assert "router-rules@1，状态 candidate" in capsys.readouterr().out
    assert call(config, "rules", "show") == 0
    assert "还没有批准的规则" in capsys.readouterr().out
    assert call(config, "rules", "approve", "1", "--by", "用户", "--note", "确认") == 0
    assert "已批准 router-rules@1" in capsys.readouterr().out
    assert call(config, "rules", "show") == 0
    output = capsys.readouterr().out
    assert "server_task_end" in output and "manual_request" in output


def test_event_scan_why_ticket_followup_and_stop(config, capsys):
    assert call(config, "rules", "load", str(RULES_FILE)) == 0
    assert call(config, "rules", "approve", "1", "--by", "用户", "--note", "确认") == 0
    capsys.readouterr()
    assert call(config, "event", "请处理", "--thread", "one") == 0
    trigger_id = capsys.readouterr().out.strip()
    assert len(trigger_id) == 32
    assert call(config, "scan") == 0
    assert "开单 1" in capsys.readouterr().out
    assert call(config, "why", trigger_id) == 0
    assert "开成了工单" in capsys.readouterr().out
    with closing(state.open_router_state(config.parent / "state.db")) as conn:
        ticket = state.open_tickets(conn)[0]
    assert call(config, "tickets") == 0
    assert ticket.ticket_id[:8] in capsys.readouterr().out
    assert call(config, "event", "新进度", "--ticket", ticket.ticket_id[:8]) == 0
    followup = capsys.readouterr().out.strip()
    assert call(config, "scan") == 0
    capsys.readouterr()
    assert call(config, "why", followup) == 0
    assert "并进了工单" in capsys.readouterr().out
    assert call(config, "stop", ticket.ticket_id[:8], "--note", "先停") == 0
    output = capsys.readouterr().out
    assert "已提交停止请求" in output
    with closing(state.open_router_state(config.parent / "state.db")) as conn:
        assert state.get_ticket(conn, ticket.ticket_id).state == "open"
    assert call(config, "scan") == 0
    assert "停止 1" in capsys.readouterr().out
    assert call(config, "tickets") == 0
    assert "没有工单" in capsys.readouterr().out
    assert call(config, "tickets", "--all") == 0
    assert f"{ticket.ticket_id[:8]}\tsmall\tended" in capsys.readouterr().out
    assert call(config, "why", trigger_id[:8]) == 0
    assert "开成了工单" in capsys.readouterr().out


def test_new_task(config, capsys):
    call(config, "rules", "load", str(RULES_FILE))
    call(config, "rules", "approve", "1", "--by", "用户", "--note", "确认")
    capsys.readouterr()
    assert call(config, "event", "研究要求", "--new-task", "研究任务") == 0
    capsys.readouterr()
    assert call(config, "scan") == 0
    with closing(state.open_router_state(config.parent / "state.db")) as conn:
        ticket = state.open_tickets(conn)[0]
        assert ticket.title == "研究任务" and ticket.kind == "task"
        assert (Path(ticket.workdir) / "TASK.md").is_file()


def test_ticket_explicitly_attaches_to_log_ticket(config, tmp_path, capsys):
    log = tmp_path / "log"
    log.write_bytes(b"TEST_EXIT=0\n")
    content = json.loads(config.read_text(encoding="utf-8"))
    content["server_log"] = {"files": [{"node": "n", "path": str(log), "ssh": None}]}
    config.write_text(json.dumps(content), encoding="utf-8")
    call(config, "rules", "load", str(RULES_FILE))
    call(config, "rules", "approve", "1", "--by", "用户", "--note", "确认")
    assert call(config, "scan") == 0
    capsys.readouterr()
    with closing(state.open_router_state(config.parent / "state.db")) as conn:
        ticket = state.open_tickets(conn)[0]
    assert call(config, "event", "进度", "--ticket", ticket.ticket_id[:8]) == 0
    trigger_id = capsys.readouterr().out.strip()
    assert call(config, "scan") == 0
    capsys.readouterr()
    with closing(state.open_router_state(config.parent / "state.db")) as conn:
        trigger = state.get_trigger(conn, trigger_id)
        assert trigger.source == "manual" and trigger.thread.startswith("manual:")
        assert trigger.thread not in ticket.threads and trigger.meta == {"ticket": ticket.ticket_id}
        assert len(state.get_ticket(conn, ticket.ticket_id).inputs) == 2
        disposition = state.get_disposition(conn, trigger_id)
        decision = state.get_decision(conn, disposition.decision_id)
        assert disposition.fanout == [ticket.ticket_id] and decision.reason[0]["code"] == "forwarded"
        assert len(state.all_tickets(conn)) == 1
    assert call(config, "why", trigger_id[:8]) == 0
    assert f"并进了工单 {ticket.ticket_id[:8]}" in capsys.readouterr().out


@pytest.mark.parametrize("arguments", [
    ["why", "missing"], ["event", "x", "--ticket", "missing"],
    ["rules", "approve", "99", "--by", "用户", "--note", "确认"],
    ["rules", "approve", "bad", "--by", "用户", "--note", "确认"],
    ["event", "x", "--thread", "t", "--ticket", "id"], ["unknown"],
])
def test_errors_return_two_and_explain_next_step(config, capsys, arguments):
    assert call(config, *arguments) == 2
    assert "请" in capsys.readouterr().err


def test_invalid_rules_and_config(config, tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert call(config, "rules", "load", str(bad)) == 2
    assert "规则" in capsys.readouterr().err
    config.write_text('{"tick_seconds": 0}', encoding="utf-8")
    assert call(config, "scan") == 2
    assert "tick_seconds" in capsys.readouterr().err


def test_serve_finishes_current_pass_and_restores_handlers(config, monkeypatch, capsys):
    handlers = {}
    previous = {signal.SIGINT: object(), signal.SIGTERM: object()}
    monkeypatch.setattr("router.cli.signal.signal", _HandlerInstaller(handlers, previous))
    # 本测试通过可调用对象在一次处理中设停止标志，不发送进程级信号。
    scanner = _OnePass(handlers)
    monkeypatch.setattr("router.cli.engine.run_pass", scanner)
    assert call(config, "serve") == 0
    assert scanner.finished and scanner.count == 1
    assert handlers == previous
    assert "当前一遍已处理完" in capsys.readouterr().out


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"), OSError("测试文件不可写")])
def test_serve_retries_storage_error_and_finishes_next_pass(config, monkeypatch, capsys, error):
    handlers = {}
    previous = {signal.SIGINT: object(), signal.SIGTERM: object()}
    monkeypatch.setattr("router.cli.signal.signal", _HandlerInstaller(handlers, previous))
    scanner = Mock(return_value={"scanned": [], "last_scan": {}, "rules": None,
                                 "triggers": {"stored": 0, "duplicate": 0, "filtered": 0},
                                 "decisions": {"accept": 0, "ignore": 0, "stop": 0}})
    progress = _RetryServePass(handlers, error)
    recovery = Mock()
    monkeypatch.setattr("router.cli.engine.run_pass", scanner)
    monkeypatch.setattr("router.cli.flows.serve_pass", progress)
    monkeypatch.setattr("router.cli.flows.recover", recovery)
    assert call(config, "serve") == 0
    assert scanner.call_count == progress.count == 2
    recovery.assert_called_once()
    assert handlers == previous
    output = capsys.readouterr()
    assert f"这一遍出错：{error}；下一遍再试" in output.err
    assert "当前一遍已处理完" in output.out
    assert "派出 1 步、完成 0 步、失败 0 步、送出 1 条消息" in output.out


def test_serve_does_not_swallow_programming_error(config, monkeypatch):
    monkeypatch.setattr("router.cli.flows.serve_pass", Mock(side_effect=RuntimeError("模拟程序错误")))
    with pytest.raises(RuntimeError, match="模拟程序错误"):
        call(config, "serve")


def test_summary_is_chinese_and_lists_errors(tmp_path, capsys):
    result = {"scanned": ["server_log", "task_status"],
              "triggers": {"stored": 2, "duplicate": 0, "filtered": 0},
              "decisions": {"accept": 1, "ignore": 1, "stop": 0}, "rules": "router-rules@1"}
    _summary(result)
    assert capsys.readouterr().out.strip() == (
        "扫了 server_log、task_status；新事件 2 条（重复 0、范围外 0）；开单 1、忽略 1、停止 0；规则 router-rules@1")
    result["errors"] = [{"thread": "manual:bad", "message": "占位符缺失"}]
    _summary(result)
    assert "\n评估出错的线程：manual:bad（占位符缺失）" in capsys.readouterr().out
    result["rules"] = None
    result["decisions"] = {"accept": 0, "ignore": 0, "stop": 0}
    _summary(result)
    assert "还没有批准的规则，事件都在排队" in capsys.readouterr().out
    result["decisions"]["stop"] = 1
    _summary(result)
    assert "停止请求已处理，其余事件都在排队" in capsys.readouterr().out


def test_ticket_prefix_checks_ended_candidates_too(config, capsys):
    call(config, "rules", "load", str(RULES_FILE))
    call(config, "rules", "approve", "1", "--by", "用户", "--note", "确认")
    call(config, "event", "工单")
    call(config, "scan")
    with closing(state.open_router_state(config.parent / "state.db")) as conn:
        ticket = state.open_tickets(conn)[0]
    call(config, "stop", ticket.ticket_id)
    call(config, "scan")
    capsys.readouterr()
    with closing(state.open_router_state(config.parent / "state.db")) as conn:
        before = state.find_trigger_ids(conn, "")
        assert _ticket(conn, ticket.ticket_id[:8]).state == "ended"
    assert call(config, "event", "迟到进度", "--ticket", ticket.ticket_id[:8]) == 2
    assert "已结束" in capsys.readouterr().err
    with closing(state.open_router_state(config.parent / "state.db")) as conn:
        assert state.find_trigger_ids(conn, "") == before


def test_ticket_check_and_intake_share_lock_against_concurrent_stop(config, monkeypatch, capsys):
    call(config, "rules", "load", str(RULES_FILE))
    call(config, "rules", "approve", "1", "--by", "用户", "--note", "确认")
    call(config, "event", "工单")
    call(config, "scan")
    path = config.parent / "state.db"
    with closing(state.open_router_state(path)) as conn:
        ticket = state.open_tickets(conn)[0]
    capsys.readouterr()
    worker = _EndTicketWorker(path, ticket.ticket_id)
    with monkeypatch.context() as patch:
        patch.setattr("router.cli._ticket", _DuringTicketLookup(_ticket, worker))
        try:
            assert call(config, "event", "并发进度", "--ticket", ticket.ticket_id[:8]) == 0
            trigger_id = capsys.readouterr().out.strip()
        finally:
            if worker.ident is not None:
                worker.join(5)
    assert not worker.is_alive() and not worker.errors
    assert call(config, "scan") == 0
    with closing(state.open_router_state(path)) as conn:
        assert len(state.all_tickets(conn)) == 1 and not state.open_tickets(conn)
        assert state.get_disposition(conn, trigger_id).fanout == [ticket.ticket_id]
        disposition = state.get_disposition(conn, trigger_id)
        assert state.get_decision(conn, disposition.decision_id).reason[0]["code"] == "forwarded"
        assert len(state.get_ticket(conn, ticket.ticket_id).inputs) == 2


class _HandlerInstaller:
    def __init__(self, handlers, previous):
        self.handlers = handlers
        self.previous = previous

    def __call__(self, signum, handler):
        old = self.handlers.get(signum, self.previous[signum])
        self.handlers[signum] = handler
        return old


class _OnePass:
    def __init__(self, handlers):
        self.handlers = handlers
        self.count = 0
        self.finished = False

    def __call__(self, conn, config, now, last_scan):
        self.count += 1
        self.handlers[signal.SIGINT](signal.SIGINT, None)
        self.finished = True
        return {"last_scan": last_scan, "triggers": {"stored": 0, "duplicate": 0, "filtered": 0},
                "decisions": {"accept": 0, "ignore": 0, "stop": 0}}


class _RetryServePass:
    def __init__(self, handlers, error):
        self.handlers, self.error = handlers, error
        self.count = 0

    def __call__(self, conn, config, executor, now_ms):
        self.count += 1
        if self.count == 1:
            raise self.error
        self.handlers[signal.SIGTERM](signal.SIGTERM, None)
        return {"steps": {"launched": 1, "done": 0, "failed": 0},
                "messages": {"sent": 1}, "errors": []}


class _EndTicketWorker(threading.Thread):
    def __init__(self, path, ticket_id):
        super().__init__(daemon=True)
        self.path = path
        self.ticket_id = ticket_id
        self.attempted = threading.Event()
        self.finished = threading.Event()
        self.errors = []

    def trace(self, statement):
        if statement == "BEGIN IMMEDIATE":
            self.attempted.set()

    def run(self):
        try:
            with closing(state.open_router_state(self.path)) as conn:
                conn.set_trace_callback(self.trace)
                with state.atomic(conn):
                    ticket = state.get_ticket(conn, self.ticket_id)
                    ticket.state = "ended"
                    ticket.ended = {"at": ticket.updated_at, "by": "human", "outcome": "stopped", "reason": "并发停止"}
                    state.save_ticket(conn, ticket)
        except Exception as exc:
            self.errors.append(exc)
        finally:
            self.finished.set()


class _DuringTicketLookup:
    def __init__(self, original, worker):
        self.original = original
        self.worker = worker

    def __call__(self, conn, prefix):
        ticket = self.original(conn, prefix)
        assert conn.in_transaction
        self.worker.start()
        assert self.worker.attempted.wait(5)
        assert not self.worker.finished.is_set()
        return ticket
