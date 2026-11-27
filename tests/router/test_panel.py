"""面板只读、静默、固定行与旧文件兼容验收。"""
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from router import panel, state
from router.config import load_config
from router.records import Decision, OutboxMessage, Ticket, message_id_for
from tests.router.test_records import TS, mandate


def write_task(tmp_path, name, text):
    directory = tmp_path / name
    directory.mkdir()
    (directory / "STATUS.md").write_text(text, encoding="utf-8", newline="\n")
    return str(directory)


def write_config(tmp_path, directories):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"db": str(tmp_path / "state.db"),
                                "state_dir": str(tmp_path / "router"),
                                "task_status": {"task_dirs": directories}}, ensure_ascii=False), encoding="utf-8")
    return path


def snapshot(tmp_path):
    return {str(path.relative_to(tmp_path)): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in tmp_path.rglob("*") if path.is_file()}


def test_all_normal_is_silent_in_real_module_and_json(tmp_path):
    directories = [
        write_task(tmp_path, "fixed", "## 1. 当前\n进行中\n## 4. 下一步\n- 在等我决定：无\n"),
        write_task(tmp_path, "finished", "## 1. 当前\n已完成\n## 4. 下一步\n- 要不要继续\n"),
        write_task(tmp_path, "legacy", "## 1. 当前\n进行中\n## 4. 下一步\n本任务没有待你决定的事\n"),
    ]
    config_path = write_config(tmp_path, directories)
    before = snapshot(tmp_path)
    for arguments, expected in (([], ""), (["--json"], '{"items": []}\n')):
        process = subprocess.run(
            [sys.executable, "-m", "router.panel", "--config", str(config_path), *arguments],
            cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True,
            encoding="utf-8", timeout=30)
        assert process.returncode == 0 and process.stderr == ""
        assert process.stdout == expected
    assert snapshot(tmp_path) == before
    assert not (tmp_path / "state.db").exists()


def test_gate_question_fallback_order_and_ended_ticket(tmp_path):
    task = write_task(tmp_path, "task", "## 4. 下一步\n- 在等我决定：保留服务器吗\n")
    config = load_config(write_config(tmp_path, [task]))
    ticket = Ticket("3f2a1b4c-ticket", "服务器任务结束", "small", "accept", mandate(),
                    str(tmp_path), TS, TS)
    decision = Decision("gate-decision", "gate", "router-rules@1", TS,
                        ticket_id=ticket.ticket_id, step_id="approve")
    with closing(state.connect_router_state(config["db"])) as conn:
        state.insert_ticket(conn, ticket)
        state.insert_decision(conn, decision)
    # 任务目录保持逐字节不变，数据库正文和 mtime 也不得被面板修改。
    before = snapshot(Path(task))
    db = Path(config["db"])
    db_before = (db.read_bytes(), db.stat().st_mtime_ns)
    result = panel.collect(config)
    assert snapshot(Path(task)) == before
    assert (db.read_bytes(), db.stat().st_mtime_ns) == db_before
    assert [item["kind"] for item in result["items"]] == ["gate", "status"]
    gate = result["items"][0]
    assert gate["question"] == ("工单 3f2a1b4c（服务器任务结束）在等你批第二步："
                                "python -m router approve gate-dec")
    question = "摘要全文\n要不要追加？批：python -m router approve gate-dec"
    with closing(state.open_router_state(config["db"])) as conn:
        state.send_message(conn, OutboxMessage(message_id_for(ticket.ticket_id, "ask", decision.decision_id),
                           "ask", question, TS, ticket_id=ticket.ticket_id, decision_id=decision.decision_id))
    assert panel.collect(config)["items"][0] == {
        "kind": "gate", "ticket_id": ticket.ticket_id, "decision_id": decision.decision_id,
        "title": ticket.title, "question": question, "since": TS}
    text = panel.render(panel.collect(config))
    assert "待批闸门：" in text and question in text and TS in text
    with closing(state.open_router_state(config["db"])) as conn:
        ticket.state = "ended"
        ticket.ended = {"at": TS, "by": "human", "outcome": "stopped", "reason": "先停"}
        state.save_ticket(conn, ticket)
    assert [item["kind"] for item in panel.collect(config)["items"]] == ["status"]


def test_fixed_lines_override_completion_and_keyword_guesses(tmp_path):
    task = write_task(tmp_path, "task", "\ufeff更新：2026-11-23 15:0x\n更新：不会取第二行\n"
                      "## 1. 当前\n已完成\n## 4. 下一步\n- 在等我决定：无\n"
                      "* 在等我决定: 保留旧工作树\n - 在等我决定：等服务器空闲\n"
                      "- 要不要忽略这条旧式提示\n## 5. 其他\n- 在等我决定：不在第4节\n")
    result = panel.collect(load_config(write_config(tmp_path, [task])))
    item = result["items"][0]
    assert item == {"kind": "status", "task_dir": task, "status_path": str(Path(task) / "STATUS.md"),
                    "lines": ["保留旧工作树", "等服务器空闲"],
                    "status_updated_at": "2026-11-23 15:0x", "guessed": False, "error": None}
    assert "按关键词猜的" not in panel.render(result)


@pytest.mark.parametrize("heading", ["## 4. 下一步 / 等你决定", "## 4. 下一步，以及等用户决定的事",
                                     "## 4. 下一步，以及在等我决定的事"])
def test_legacy_keywords_and_negatives(tmp_path, heading):
    task = write_task(tmp_path, "task", "## 1. 当前\n进行中\n" + heading + "\n"
                      "- 等你决定甲\n* 等我决定乙\n 等用户决定丙\n- 要你决定丁\n"
                      "- 等你说戊\n- 要不要己\n- 没有等你决定的事\n"
                      "- 无需等我决定\n- 不需要等用户决定\n## 5. 其他\n- 要不要越界\n")
    result = panel.collect(load_config(write_config(tmp_path, [task])))
    assert result["items"][0]["lines"] == ["等你决定甲", "等我决定乙", "等用户决定丙",
                                            "要你决定丁", "等你说戊", "要不要己"]
    assert result["items"][0]["guessed"] is True
    assert "按关键词猜的" in panel.render(result)


@pytest.mark.parametrize("finished", ["已完成", "已收尾"])
def test_legacy_finished_skipped_and_fixed_none_suppresses_guesses(tmp_path, finished):
    done = write_task(tmp_path, "done", f"## 1. 当前\n{finished}\n## 4. 下一步\n- 要不要继续\n")
    fixed = write_task(tmp_path, "fixed", "## 4. 下一步\n- 在等我决定：无\n- 要不要忽略\n")
    assert panel.collect(load_config(write_config(tmp_path, [done, fixed]))) == {"items": []}


def test_unreadable_status_is_visible_and_ordered(tmp_path):
    missing = tmp_path / "missing"
    missing.mkdir()
    no_section = write_task(tmp_path, "no-section", "## 1. 当前\n已完成\n")
    invalid = tmp_path / "invalid"
    invalid.mkdir()
    (invalid / "STATUS.md").write_bytes(b"\xff\xfe")
    directories = [str(missing), no_section, str(invalid)]
    result = panel.collect(load_config(write_config(tmp_path, directories)))
    assert [item["task_dir"] for item in result["items"]] == directories
    assert [item["error"] for item in result["items"]] == [
        "没有 STATUS.md", "找不到第 4 节", "STATUS.md 不是合法 UTF-8，请修正编码"]
    assert all(item["lines"] == [] and item["guessed"] for item in result["items"])
    assert result["items"][0]["status_updated_at"] is None
    assert result["items"][2]["status_updated_at"] is None
    assert "读不到——找不到第 4 节" in panel.render(result)


def test_status_read_failure_is_visible(tmp_path, monkeypatch):
    task = write_task(tmp_path, "task", "## 4. 下一步\n")
    config = load_config(write_config(tmp_path, [task]))
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=PermissionError("拒绝访问")))
    item = panel.collect(config)["items"][0]
    assert "读 STATUS.md 失败" in item["error"]
    assert item["lines"] == [] and item["status_updated_at"] is None


def test_missing_update_uses_utc_file_mtime(tmp_path):
    task = write_task(tmp_path, "task", "## 4. 下一步\n- 在等我决定：要保留吗\n")
    path = Path(task) / "STATUS.md"
    os.utime(path, (1700000000, 1700000000))
    result = panel.collect(load_config(write_config(tmp_path, [task])))
    assert result["items"][0]["status_updated_at"] == datetime.fromtimestamp(
        path.stat().st_mtime, timezone.utc).isoformat(timespec="milliseconds")


def test_no_router_tables_is_empty_but_corrupt_database_errors(tmp_path, capsys):
    config_path = write_config(tmp_path, [])
    db = tmp_path / "state.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER)")
        conn.commit()
    before = snapshot(tmp_path)
    assert panel.collect(load_config(config_path)) == {"items": []}
    assert snapshot(tmp_path) == before
    db.write_bytes(b"not a SQLite database")
    with pytest.raises(sqlite3.DatabaseError):
        panel.collect(load_config(config_path))
    assert panel.panel_cli(["--config", str(config_path)]) == 2
    assert "面板出错" in capsys.readouterr().err


def test_cli_config_and_argument_errors(tmp_path, capsys):
    config_path = tmp_path / "config.json"
    config_path.write_text("{", encoding="utf-8")
    assert panel.panel_cli(["--config", str(config_path)]) == 2
    assert "配置" in capsys.readouterr().err
    assert panel.panel_cli(["--unknown"]) == 2
    assert "命令参数错误" in capsys.readouterr().err


def add_pending_gate(conn, directory, suffix):
    ticket = Ticket(f"ticket-{suffix}", f"待批任务 {suffix}", "small", f"accept-{suffix}", mandate(),
                    str(directory), TS, TS)
    gate = Decision(f"gate-{suffix}", "gate", "router-rules@1", TS,
                    ticket_id=ticket.ticket_id, step_id="approve")
    state.insert_ticket(conn, ticket)
    state.insert_decision(conn, gate)
    state.send_message(conn, OutboxMessage(message_id_for(ticket.ticket_id, "ask", gate.decision_id),
                       "ask", f"问题 {suffix}", TS, ticket_id=ticket.ticket_id, decision_id=gate.decision_id))
    return ticket


def test_closed_wal_database_only_allows_sqlite_sidecars_to_appear(tmp_path):
    config = load_config(write_config(tmp_path, []))
    db = Path(config["db"])
    with closing(state.connect_router_state(db)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        ticket = add_pending_gate(conn, tmp_path, "wal")
    # 最后一个写连接已关闭，先确认没有旧辅助文件，再检查面板引起的差异。
    sidecars = {db.name + "-wal", db.name + "-shm"}
    before = {path.name: path.read_bytes() for path in db.parent.iterdir() if path.is_file()}
    assert not sidecars & before.keys()
    result = panel.collect(config)
    after = {path.name: path.read_bytes() for path in db.parent.iterdir() if path.is_file()}
    assert [item["ticket_id"] for item in result["items"]] == [ticket.ticket_id]
    assert before.keys() <= after.keys()
    assert after.keys() - before.keys() <= sidecars
    assert {name: after[name] for name in before} == before
    assert after[db.name] == before[db.name]


class StopTicketsBeforeFirstRead:
    """在闸门列表读完后，另一条连接提交停单，再继续读取工单和问题。"""

    def __init__(self, original, writer, tickets):
        self.original, self.writer, self.tickets = original, writer, tickets
        self.stopped = False

    def __call__(self, conn, ticket_id):
        if not self.stopped:
            with state.atomic(self.writer):
                for ticket in self.tickets:
                    ticket.state = "ended"
                    ticket.ended = {"at": TS, "by": "human", "outcome": "stopped", "reason": "并发停单"}
                    state.save_ticket(self.writer, ticket)
                    state.close_ticket_pending(self.writer, ticket.ticket_id, at=TS)
            self.stopped = True
        return self.original(conn, ticket_id)


def test_gate_reads_keep_one_snapshot_during_concurrent_stop(tmp_path, monkeypatch):
    config = load_config(write_config(tmp_path, []))
    with closing(state.connect_router_state(config["db"])) as writer:
        tickets = [add_pending_gate(writer, tmp_path, suffix) for suffix in ("a", "b")]
        stopping = StopTicketsBeforeFirstRead(state.get_ticket, writer, tickets)
        monkeypatch.setattr(state, "get_ticket", stopping)
        result = panel.collect(config)
        assert stopping.stopped
        assert [item["ticket_id"] for item in result["items"]] == [ticket.ticket_id for ticket in tickets]
        assert [item["question"] for item in result["items"]] == ["问题 a", "问题 b"]
        assert state.open_tickets(writer) == [] and state.pending_gates(writer) == []
        assert panel.collect(config) == {"items": []}


@pytest.mark.parametrize("fail", [False, True])
def test_read_snapshot_rolls_back_on_normal_and_exception_exit(tmp_path, fail):
    with closing(state.connect_router_state(tmp_path / "state.db")) as conn:
        statements = []
        conn.set_trace_callback(statements.append)
        try:
            with state.read_snapshot(conn):
                assert conn.in_transaction
                assert state.pending_gates(conn) == []
                if fail:
                    raise ValueError("模拟读取失败")
        except ValueError as exc:
            assert fail and str(exc) == "模拟读取失败"
        assert not conn.in_transaction
        assert statements[0] == "BEGIN DEFERRED" and statements[-1] == "ROLLBACK"
        assert "COMMIT" not in statements


def test_read_snapshot_rejects_existing_transaction_without_ending_it(tmp_path):
    with closing(state.connect_router_state(tmp_path / "state.db")) as conn:
        with state.atomic(conn):
            with pytest.raises(ValueError, match="读取快照不能嵌套事务"):
                with state.read_snapshot(conn):
                    pytest.fail("已有事务时不应进入读取快照")
            assert conn.in_transaction
        assert not conn.in_transaction
