"""临时状态库上的迁移、组合事务、去重、队列与台账测试。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, fields, replace
from unittest.mock import Mock

import pytest

from core.records import Artifact, RunEvent
from mcp_server.state import connect_state, write_event
from router import records as r
from router import state as s
from tests.router.test_records import HASH, TS, gate_data, record_data

LATER = "2026-11-23T01:02:05.125+00:00"


@pytest.fixture
def conn(tmp_path):
    with closing(s.connect_router_state(tmp_path / "state.db")) as connection:
        yield connection


def trigger(native_id="event", thread="manual:任务", at=TS, text="开始") -> r.Trigger:
    return r.new_trigger("manual", native_id, thread, "用户", True, text, at=at)


def ticket(ticket_id="ticket", created_at=TS, **changes) -> r.Ticket:
    return r.Ticket.from_dict({**record_data(r.Ticket), "ticket_id": ticket_id,
                              "created_at": created_at, **changes})


def message(message_id="message", ticket_id="ticket", purpose="notify", **changes) -> r.OutboxMessage:
    data = {**record_data(r.OutboxMessage), "message_id": message_id, "ticket_id": ticket_id, "purpose": purpose}
    if purpose == "ask":
        data["decision_id"] = "gate"
    return r.OutboxMessage.from_dict({**data, **changes})


def executor(run_id="exec-id", token_hash=HASH, **changes) -> r.ExecutorRun:
    return r.ExecutorRun.from_dict({**record_data(r.ExecutorRun), "run_id": run_id,
                                   "token_hash": token_hash, "ticket_id": "ticket", **changes})


def stored_event(conn, event_id) -> RunEvent | None:
    cursor = conn.execute("SELECT * FROM run_events WHERE event_id=?", (event_id,))
    row = cursor.fetchone()
    if row is None:
        return None
    data = dict(zip([column[0] for column in cursor.description], row))
    for name in ("artifacts", "tags"):
        data[name] = json.loads(data[name])
    return RunEvent.from_dict(data)


def effect(conn, kind="launch", effect_key="ticket") -> r.Effect:
    matches = s.due_effects(conn, kind, 10**15, 100)
    return next(item for item in matches if item.key == effect_key)


def test_schema_idempotent_tables_columns_indexes_and_defaults(tmp_path):
    path = tmp_path / "state.db"
    mapping = {
        "triggers": (r.Trigger, {"meta"}),
        "dispositions": (r.Disposition, {"fanout"}),
        "tickets": (r.Ticket, {"mandate", "steps", "threads", "inputs", "ended"}),
        "decisions": (r.Decision, {"trigger_ids", "reason"}),
        "effects": (r.Effect, {"payload"}),
        "outbox": (r.OutboxMessage, set()),
        "attention_feedback": (r.AttentionFeedback, set()),
        "executor_runs": (r.ExecutorRun, {"policy", "usage", "artifacts"}),
        "artifacts": (Artifact, {"receipts", "approvals"}),
    }
    expected_indexes = {
        "idx_triggers_thread_at", "idx_dispositions_queued", "idx_tickets_open",
        "idx_decisions_thread", "idx_decisions_pending_gate", "idx_effects_due",
        "idx_outbox_ticket", "idx_attention_feedback_message", "idx_executor_runs_ticket",
        "idx_effects_kind_key", "idx_executor_runs_token",
    }
    index_columns = {
        "idx_triggers_thread_at": ["thread", "at"], "idx_dispositions_queued": ["state"],
        "idx_tickets_open": ["state"], "idx_decisions_thread": ["thread"],
        "idx_decisions_pending_gate": ["kind"], "idx_effects_due": ["kind", "due_ms", "seq"],
        "idx_outbox_ticket": ["ticket_id"], "idx_attention_feedback_message": ["message_id"],
        "idx_executor_runs_ticket": ["ticket_id"],
        "idx_effects_kind_key": ["kind", "key"], "idx_executor_runs_token": ["token_hash"],
    }
    for _ in range(2):
        with closing(s.connect_router_state(path)) as connection:
            assert connection.isolation_level is None
            assert not connection.in_transaction
            assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
            names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert names == set(mapping) | {"paper_feedback", "paper_notes", "memory_items", "run_events", "sqlite_sequence"}
            for table, (cls, json_fields) in mapping.items():
                info = list(connection.execute(f"PRAGMA table_info({table})"))
                expected = {item.name for item in fields(cls)} - json_fields
                expected |= {name + "_json" for name in json_fields}
                if table == "artifacts":
                    expected |= {"content", "created_at"}
                assert {row[1] for row in info} == expected
            indexes = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            assert expected_indexes <= indexes
            for index_name, column_names in index_columns.items():
                assert [row[2] for row in connection.execute(f"PRAGMA index_info({index_name})")] == column_names
            index_sql = dict(connection.execute("SELECT name,sql FROM sqlite_master WHERE type='index'"))
            assert "WHERE state='queued'" in index_sql["idx_dispositions_queued"]
            assert "WHERE state='open'" in index_sql["idx_tickets_open"]
            assert "WHERE kind='gate' AND outcome IS NULL" in index_sql["idx_decisions_pending_gate"]
            for table in ("effects", "artifacts"):
                primary = [row[1] for row in connection.execute(f"PRAGMA table_info({table})") if row[5]]
                assert primary == (["seq"] if table == "effects" else ["artifact_id", "version"])
            definitions = dict(connection.execute("SELECT name,sql FROM sqlite_master WHERE type='table'"))
            for table in mapping:
                assert "CHECK" not in definitions[table].upper()
                assert "REFERENCES" not in definitions[table].upper()
                assert "UNIQUE" not in definitions[table].upper()
            assert "AUTOINCREMENT" in definitions["attention_feedback"]
            assert "AUTOINCREMENT" in definitions["effects"]
            for table, index_name in (("effects", "idx_effects_kind_key"),
                                      ("executor_runs", "idx_executor_runs_token")):
                unique = {row[1]: row[2] for row in connection.execute(f"PRAGMA index_list({table})")}
                assert unique[index_name] == 1
            defaults = {row[1]: row[4] for row in connection.execute("PRAGMA table_info(dispositions)")}
            assert defaults["requeued"] == "0" and defaults["fanout_json"] == "'[]'"


def test_old_connection_still_creates_only_old_tables(tmp_path):
    with closing(connect_state(tmp_path / "old.db")) as connection:
        names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert names == {"paper_feedback", "paper_notes", "memory_items", "run_events", "sqlite_sequence"}


def test_default_path_uses_existing_path_helper(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    with closing(s.connect_router_state()) as connection:
        assert s.receive_trigger(connection, trigger()) == "stored"
    assert (tmp_path / "assistant_state.db").is_file()


def test_add_column_migration_preserves_rows_and_extra_columns(tmp_path):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE dispositions (trigger_id TEXT PRIMARY KEY, state TEXT NOT NULL, "
                           "filtered_reason TEXT, decision_id TEXT, fanout_json TEXT NOT NULL DEFAULT '[]', "
                           "updated_at TEXT NOT NULL, legacy TEXT)")
        connection.execute("INSERT INTO dispositions (trigger_id,state,updated_at,legacy) VALUES ('e','queued',?,'保留')", (TS,))
        connection.commit()
    for _ in range(2):
        with closing(s.connect_router_state(path)) as connection:
            assert connection.execute("SELECT trigger_id,state,updated_at,requeued,legacy FROM dispositions").fetchone() == ("e", "queued", TS, 0, "保留")
            assert s.get_disposition(connection, "e") == r.Disposition("e", "queued", TS)


def test_token_hash_column_migration_and_unique_index(tmp_path):
    path = tmp_path / "without-token.db"
    legacy = r.ExecutorRun("legacy", "fake", "临时目录", executor().policy, TS)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "CREATE TABLE executor_runs (run_id TEXT NOT NULL PRIMARY KEY, ticket_id TEXT, step_id TEXT, "
            "agent TEXT NOT NULL, agent_version TEXT, workdir TEXT NOT NULL, policy_json TEXT NOT NULL, "
            "token_revoked_at TEXT, pid INTEGER, state TEXT NOT NULL DEFAULT 'running', stop_reason TEXT, "
            "exit_code INTEGER, usage_json TEXT, session_id TEXT, last_message TEXT, "
            "artifacts_json TEXT NOT NULL DEFAULT '[]', events_path TEXT, started_at TEXT NOT NULL, ended_at TEXT)")
        connection.execute(
            "INSERT INTO executor_runs (run_id,agent,workdir,policy_json,started_at) VALUES (?,?,?,?,?)",
            (legacy.run_id, legacy.agent, legacy.workdir, json.dumps(legacy.policy, ensure_ascii=False), TS))
        connection.commit()
    with closing(s.connect_router_state(path)) as connection:
        assert s.get_run(connection, "legacy") == legacy
        assert connection.execute("SELECT token_hash FROM executor_runs WHERE run_id='legacy'").fetchone()[0] is None
        indexes = {row[1]: row[2] for row in connection.execute("PRAGMA index_list(executor_runs)")}
        assert indexes["idx_executor_runs_token"] == 1
        s.insert_run(connection, executor())
        with pytest.raises(ValueError, match="重复"):
            s.insert_run(connection, executor("duplicate-token"))
        s.insert_run(connection, executor("another-null", token_hash=None))
    with closing(s.connect_router_state(path)) as connection:
        assert s.get_run(connection, "legacy") == legacy
        assert s.get_run(connection, "exec-id").token_hash == HASH


@pytest.mark.parametrize("table,column,columns", [
    ("triggers", "trigger_id", "source TEXT"),
    ("effects", "seq", "kind TEXT, key TEXT, payload_json TEXT"),
    ("artifacts", "version", "artifact_id TEXT"),
])
def test_missing_primary_key_column_has_chinese_error(tmp_path, table, column, columns):
    path = tmp_path / "without-primary.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(f"CREATE TABLE {table} ({columns})")
        connection.commit()
    with pytest.raises(ValueError, match=f"表 {table} 缺主键列 {column}，不能自动迁移"):
        s.connect_router_state(path)


def test_failed_initialization_closes_connection(tmp_path, monkeypatch):
    connection = connect_state(tmp_path / "bad.db")
    monkeypatch.setattr(s, "INDEXES", ["invalid SQL"])
    monkeypatch.setattr(s, "connect_state", Mock(return_value=connection))
    try:
        with pytest.raises(sqlite3.OperationalError):
            s.connect_router_state(tmp_path / "bad.db")
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")
    finally:
        connection.close()


def test_atomic_rolls_back_all_composed_writes(conn):
    with pytest.raises(RuntimeError, match="回滚"):
        with s.atomic(conn):
            s.receive_trigger(conn, trigger())
            s.insert_ticket(conn, ticket())
            s.send_message(conn, message())
            raise RuntimeError("回滚")
    for table in ("triggers", "dispositions", "tickets", "outbox", "effects"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert not conn.in_transaction


def test_nested_atomic_rolls_back_only_inner_and_outer_commits(conn):
    with s.atomic(conn):
        s.receive_trigger(conn, trigger("outer-before"))
        with pytest.raises(RuntimeError):
            with s.atomic(conn):
                s.send_message(conn, message())
                s.receive_trigger(conn, trigger("inner"))
                raise RuntimeError("只回滚内层")
        assert conn.in_transaction
        s.receive_trigger(conn, trigger("outer-after"))
    assert s.get_trigger(conn, r.key("manual", "outer-before")) is not None
    assert s.get_trigger(conn, r.key("manual", "outer-after")) is not None
    assert s.get_trigger(conn, r.key("manual", "inner")) is None
    assert s.get_message(conn, "message") is None
    assert conn.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0


def test_trigger_received_once_preserves_first_content(conn):
    event = trigger()
    assert s.receive_trigger(conn, event, at=TS) == "stored"
    assert s.receive_trigger(conn, replace(event, text="覆盖尝试"), filtered_reason="忽略", at=LATER) == "duplicate"
    assert s.get_trigger(conn, event.trigger_id) == event
    assert s.get_disposition(conn, event.trigger_id) == r.Disposition(event.trigger_id, "queued", TS)
    assert conn.execute("SELECT COUNT(*) FROM triggers").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM dispositions").fetchone()[0] == 1
    assert s.get_trigger(conn, "missing") is None
    assert s.get_disposition(conn, "missing") is None


def test_two_connections_receive_and_enqueue_same_ids_once(tmp_path):
    path = tmp_path / "shared.db"
    with closing(s.connect_router_state(path)) as first, closing(s.connect_router_state(path)) as second:
        event = trigger()
        assert s.receive_trigger(first, event) == "stored"
        assert s.receive_trigger(second, replace(event, text="第二进程")) == "duplicate"
        assert s.get_trigger(second, event.trigger_id).text == "开始"
        assert first.execute("SELECT COUNT(*) FROM triggers").fetchone()[0] == 1
        assert second.execute("SELECT COUNT(*) FROM dispositions").fetchone()[0] == 1
        assert s.send_message(first, message())
        assert not s.send_message(second, message(text="第二进程"))
        assert second.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1
        assert first.execute("SELECT COUNT(*) FROM effects WHERE kind='reply'").fetchone()[0] == 1
        assert s.mark_sent(second, "message", at=TS)
        assert not s.mark_sent(first, "message", at=LATER)
        assert second.execute("SELECT COUNT(*) FROM run_events").fetchone()[0] == 1


def test_trigger_filter_queue_order_mark_fanout_and_requeue(conn):
    events = [trigger("z", "manual:b", at="03"), trigger("a", "manual:a", at="02"),
              trigger("b", "manual:b", at="01"), trigger("c", "manual:a", at="02")]
    for event in events:
        assert s.receive_trigger(conn, event) == "stored"
    filtered = trigger("filtered", "manual:filtered", at="00")
    assert s.receive_trigger(conn, filtered, "噪声", at=TS) == "filtered"
    grouped = s.queued_by_thread(conn)
    assert list(grouped) == ["manual:b", "manual:a"]
    assert grouped["manual:b"] == [events[2], events[0]]
    assert grouped["manual:a"] == sorted([events[1], events[3]], key=trigger_sort_key)
    s.add_fanout(conn, events[0].trigger_id, ["t1", "t1", "t2"], at=TS)
    s.add_fanout(conn, events[0].trigger_id, ["t2", "t3"], at=LATER)
    assert s.get_disposition(conn, events[0].trigger_id).fanout == ["t1", "t2", "t3"]
    assert s.get_disposition(conn, events[0].trigger_id).updated_at == LATER
    ids = [event.trigger_id for event in events] + [filtered.trigger_id, "missing", events[0].trigger_id]
    assert s.mark_decided(conn, ids, "d", at=LATER) == 4
    assert s.mark_decided(conn, ids, "other", at=TS) == 0
    assert s.get_disposition(conn, events[0].trigger_id).decision_id == "d"
    assert s.get_disposition(conn, filtered.trigger_id).state == "filtered"
    for event in (events[0], filtered):
        s.requeue_trigger(conn, event.trigger_id, at=LATER)
        disposition = s.get_disposition(conn, event.trigger_id)
        assert disposition.state == "queued" and disposition.requeued is True
        assert disposition.decision_id is None and disposition.filtered_reason is None
    assert s.get_disposition(conn, events[0].trigger_id).fanout == ["t1", "t2", "t3"]


def trigger_sort_key(event):
    return event.at, event.trigger_id


def test_invalid_disposition_rolls_back_trigger_insert(conn):
    with pytest.raises(ValueError):
        s.receive_trigger(conn, trigger(), filtered_reason=42)
    assert s.get_trigger(conn, trigger().trigger_id) is None


def test_empty_filter_reason_rolls_back_trigger_insert(conn):
    with pytest.raises(ValueError, match="filtered_reason"):
        s.receive_trigger(conn, trigger(), filtered_reason="")
    assert s.get_trigger(conn, trigger().trigger_id) is None
    assert s.get_disposition(conn, trigger().trigger_id) is None


def test_ticket_insert_update_and_thread_queries(conn):
    first = ticket("first", created_at="01")
    ended = ticket("ended", created_at="02", state="ended",
                   ended={"at": TS, "by": "router", "outcome": "completed", "reason": None})
    other = ticket("other", created_at="03", threads=["manual:other"])
    for item in (other, ended, first):
        assert s.insert_ticket(conn, item)
    assert not s.insert_ticket(conn, replace(first, title="不覆盖"))
    assert s.get_ticket(conn, "first") == first
    assert s.get_ticket(conn, "missing") is None
    assert s.open_tickets(conn) == [first, other]
    assert s.tickets_on_thread(conn, "manual:任务") == [first, ended]
    assert s.tickets_on_thread(conn, "manual:任务", include_ended=False) == [first]
    assert s.tickets_on_thread(conn, "manual:missing") == []
    updated = s.save_ticket(conn, replace(first, title="新标题"), at=LATER)
    assert updated.title == "新标题" and updated.updated_at == LATER
    assert first.title == "核查" and first.updated_at == TS
    assert s.get_ticket(conn, "first") == updated
    with pytest.raises(ValueError, match="不存在"):
        s.save_ticket(conn, ticket("missing"))
    assert not s.insert_ticket(conn, updated)


def test_decisions_insert_once_and_gate_transition(conn):
    normal = r.Decision.from_dict(record_data(r.Decision))
    pending = r.Decision.from_dict({**gate_data(), "decision_id": "gate", "created_at": "01"})
    later_gate = replace(pending, decision_id="later", created_at="02")
    approved = replace(pending, decision_id="approved", outcome="approved", decided_by="用户", decided_at=TS)
    for item in (normal, later_gate, approved, pending):
        assert s.insert_decision(conn, item)
    assert not s.insert_decision(conn, replace(normal, reason=[{"code": "不覆盖"}]))
    assert s.get_decision(conn, normal.decision_id) == normal
    assert s.get_decision(conn, "missing") is None
    assert s.pending_gates(conn) == [pending, later_gate]
    with pytest.raises(ValueError):
        s.decide_gate(conn, "gate", "invalid", "用户", at=TS)
    assert s.get_decision(conn, "gate") == pending
    updated = s.decide_gate(conn, "gate", "approved", "用户", at=LATER)
    assert updated == replace(pending, outcome="approved", decided_by="用户", decided_at=LATER)
    for identity in ("gate", normal.decision_id, "missing"):
        with pytest.raises(ValueError):
            s.decide_gate(conn, identity, "rejected", "用户", at=TS)
    rejected = s.decide_gate(conn, "later", "rejected", "用户", at=TS)
    assert rejected.outcome == "rejected" and s.pending_gates(conn) == []


def test_effect_replacement_generation_and_queue_position(conn):
    s.enqueue_effect(conn, "launch", "ticket", {"版本": 1}, now_ms=100, due_ms=200)
    s.enqueue_effect(conn, "launch", "other", {}, now_ms=100, due_ms=100)
    first = effect(conn)
    assert first.seq == 1 and first.generation == 0 and first.due_ms == 200
    assert s.fail_effect(conn, first, "失败", 100, 10, 100)
    s.enqueue_effect(conn, "launch", "ticket", {"版本": 2}, now_ms=150, due_ms=999)
    updated = effect(conn)
    assert updated.seq == first.seq and updated.since == first.since
    assert updated.generation == 1 and updated.attempts == 0 and updated.error == ""
    assert updated.payload == {"版本": 2} and updated.due_ms == 150
    assert not s.complete_effect(conn, first)
    assert not s.fail_effect(conn, first, "旧失败", 500, 10, 100)
    assert not s.defer_effect(conn, first, 100, 500)
    assert effect(conn) == updated
    assert s.complete_effect(conn, updated)
    assert not s.complete_effect(conn, updated)
    assert s.cancel_effect(conn, "launch", "other")
    assert not s.cancel_effect(conn, "launch", "other")


def test_stale_effect_cannot_change_reenqueued_key_across_connections(tmp_path):
    path = tmp_path / "effects.db"
    with closing(s.connect_router_state(path)) as consumer, closing(s.connect_router_state(path)) as producer:
        s.enqueue_effect(producer, "launch", "ticket", {"版本": 1}, now_ms=0)
        stale = s.due_effects(consumer, "launch", 0, 1)[0]
        assert s.cancel_effect(producer, "launch", "ticket")
        s.enqueue_effect(producer, "launch", "ticket", {"版本": 2}, now_ms=0)
        fresh = s.due_effects(producer, "launch", 0, 1)[0]
        assert fresh.seq > stale.seq and fresh.generation == stale.generation == 0
        assert not s.complete_effect(consumer, stale)
        assert effect(producer) == fresh
        assert not s.fail_effect(consumer, stale, "旧消费者失败", 100, 10, 100)
        assert effect(producer) == fresh
        assert not s.defer_effect(consumer, stale, 100, 100)
        assert effect(producer) == fresh
        assert producer.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 1


def test_effect_sequence_is_not_reused_after_deleting_highest(conn):
    s.enqueue_effect(conn, "launch", "first", {}, now_ms=0)
    s.enqueue_effect(conn, "launch", "highest", {}, now_ms=0)
    original = s.due_effects(conn, "launch", 0, 10)
    highest = max(item.seq for item in original)
    assert s.cancel_effect(conn, "launch", "highest")
    s.enqueue_effect(conn, "launch", "third", {}, now_ms=0)
    third = effect(conn, effect_key="third")
    assert third.seq > highest
    assert s.cancel_effect(conn, "launch", "first")
    assert s.cancel_effect(conn, "launch", "third")
    s.enqueue_effect(conn, "launch", "first", {}, now_ms=0)
    assert effect(conn, effect_key="first").seq > third.seq


def test_due_effects_respect_deadline_kind_sequence_and_limit(conn):
    s.enqueue_effect(conn, "launch", "first", {}, now_ms=0, due_ms=100)
    s.enqueue_effect(conn, "launch", "second", {}, now_ms=0, due_ms=10)
    s.enqueue_effect(conn, "reply", "reply", {}, now_ms=0, due_ms=0)
    s.enqueue_effect(conn, "launch", "third", {}, now_ms=0, due_ms=50)
    assert [item.key for item in s.due_effects(conn, "launch", 50, 10)] == ["second", "third"]
    assert [item.key for item in s.due_effects(conn, "launch", 100, 2)] == ["first", "second"]
    assert s.due_effects(conn, "launch", 100, 0) == []
    assert s.due_effects(conn, "cancel", 100, 10) == []


def test_effect_exponential_backoff_cap_and_defer(conn):
    s.enqueue_effect(conn, "launch", "ticket", {}, now_ms=0)
    queued = effect(conn)
    for count, delay in enumerate((10, 20, 40, 50, 50), start=1):
        assert s.fail_effect(conn, queued, f"失败{count}", 100, 10, 50)
        current = effect(conn)
        assert current.attempts == count and current.due_ms == 100 + delay
        assert current.error == f"失败{count}"
    assert s.defer_effect(conn, queued, 200, 1000)
    current = effect(conn)
    assert current.attempts == 5 and current.due_ms == 1200 and current.error == "失败5"
    assert s.cancel_effect(conn, "launch", "ticket")
    assert not s.fail_effect(conn, queued, "失败", 0, 10, 50)


def test_message_queued_once_preserves_receipt_and_effect(conn):
    original = message()
    assert s.send_message(conn, original)
    queued = effect(conn, "reply", original.message_id)
    assert queued.payload == {}
    assert s.fail_effect(conn, queued, "重试中", 100, 10, 100)
    before = effect(conn, "reply", original.message_id)
    assert not s.send_message(conn, message(text="不覆盖"))
    assert s.get_message(conn, "message") == original
    assert effect(conn, "reply", original.message_id) == before
    assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM effects WHERE kind='reply'").fetchone()[0] == 1
    assert s.pending_messages(conn) == [original]
    assert s.get_message(conn, "missing") is None
    for item in (message("sent", status="sent", sent_at=TS),
                 message("dropped", status="dropped", dropped_reason="冗余")):
        with pytest.raises(ValueError, match="pending"):
            s.send_message(conn, item)


@pytest.mark.parametrize("ticket_id,purpose", [("ticket", "notify"), (None, "notify"), ("ticket", "ask")])
def test_mark_sent_writes_exact_attention_event_once(conn, ticket_id, purpose):
    item = message(ticket_id=ticket_id, purpose=purpose)
    s.send_message(conn, item)
    assert s.mark_sent(conn, item.message_id, at=LATER)
    assert s.get_message(conn, item.message_id) == replace(item, status="sent", sent_at=LATER)
    tags = ["attention"] if ticket_id is None else ["attention", f"ticket:{ticket_id}"]
    expected = RunEvent(event_id=r.key("attention", item.message_id), run_id=item.message_id,
                        ts=LATER, actor="router", kind="step", name=purpose, status="ok",
                        parent_run_id=ticket_id, tags=tags)
    assert stored_event(conn, expected.event_id) == expected
    assert not s.mark_sent(conn, item.message_id, at=TS)
    assert conn.execute("SELECT COUNT(*) FROM run_events").fetchone()[0] == 1
    assert s.pending_messages(conn) == []
    assert not s.mark_sent(conn, "missing", at=TS)


def test_mark_dropped_cancels_reply_and_cannot_be_sent(conn):
    s.send_message(conn, message())
    assert s.mark_dropped(conn, "message", "用户已处理")
    assert s.get_message(conn, "message").dropped_reason == "用户已处理"
    assert s.get_message(conn, "message").status == "dropped"
    assert s.due_effects(conn, "reply", 10**15, 10) == []
    assert s.pending_messages(conn) == []
    assert not s.mark_dropped(conn, "message", "不覆盖")
    assert not s.mark_dropped(conn, "missing", "不存在")
    with pytest.raises(ValueError):
        s.mark_sent(conn, "message", at=TS)
    s.send_message(conn, message("sent"))
    s.mark_sent(conn, "sent", at=TS)
    assert not s.mark_dropped(conn, "sent", "已发送")


def test_attention_summary_counts_ledger_and_latest_feedback(conn):
    assert s.attention_summary(conn) == []
    for identity, ticket_id, purpose in (("a", "t1", "notify"), ("b", "t1", "ask"),
                                         ("c", "t1", "notify"), ("d", "t2", "ask"), ("e", "t2", "ask")):
        s.send_message(conn, message(identity, ticket_id, purpose))
        s.mark_sent(conn, identity, at=TS)
    s.send_message(conn, message("unsent", "t1"))
    s.send_message(conn, message("dropped", "t1"))
    s.mark_dropped(conn, "dropped", "冗余")
    assert s.latest_feedback(conn, "a") is None
    earlier = r.AttentionFeedback("a", "necessary", "用户", LATER, note="开始有用")
    first_id = s.add_attention_feedback(conn, earlier)
    latest = r.AttentionFeedback("a", "unnecessary", "用户", TS, note="后续判断")
    second_id = s.add_attention_feedback(conn, latest)
    assert second_id > first_id
    assert s.latest_feedback(conn, "a") == replace(latest, id=second_id)
    # 最后一次改为 necessary，不能把历史 unnecessary 也累计进去。
    s.add_attention_feedback(conn, r.AttentionFeedback("d", "unnecessary", "用户", TS))
    s.add_attention_feedback(conn, r.AttentionFeedback("d", "necessary", "用户", TS))
    expected = [{"ticket_id": "t1", "messages": 3, "asks": 1, "unnecessary": 1},
                {"ticket_id": "t2", "messages": 2, "asks": 2, "unnecessary": 0}]
    assert s.attention_summary(conn) == expected
    assert s.attention_summary(conn, "t1") == expected[:1]
    assert s.attention_summary(conn, "missing") == []
    assert s.latest_feedback(conn, "missing") is None
    with pytest.raises(ValueError, match="不存在"):
        s.add_attention_feedback(conn, r.AttentionFeedback("missing", "necessary", "用户", TS))
    # 台账能独立于 outbox 计数；只凭名称而没有 attention 标签的事件不算。
    write_event(conn, RunEvent("extra", "external", TS, "router", "step", "notify", "ok", parent_run_id="t2", tags=["attention"]))
    write_event(conn, RunEvent("ordinary", "ordinary", TS, "router", "step", "ask", "ok", parent_run_id="t2", tags=["attention-extra"]))
    assert s.attention_summary(conn, "t2") == [{"ticket_id": "t2", "messages": 3, "asks": 2, "unnecessary": 0}]


def test_run_token_uniqueness_and_revoke(conn):
    item = executor()
    s.insert_run(conn, item)
    assert s.get_run(conn, item.run_id) == item
    assert s.active_run_by_token_hash(conn, HASH) == item
    assert s.active_run_by_token_hash(conn, "missing") is None
    assert s.get_run(conn, "missing") is None
    with pytest.raises(ValueError, match="重复"):
        s.insert_run(conn, executor("another"))
    with pytest.raises(ValueError, match="重复"):
        s.insert_run(conn, executor(token_hash="a" * 64))
    assert s.revoke_token(conn, item.run_id, at=TS)
    assert not s.revoke_token(conn, item.run_id, at=LATER)
    assert s.get_run(conn, item.run_id).token_revoked_at == TS
    assert s.active_run_by_token_hash(conn, HASH) is None
    assert not s.revoke_token(conn, "missing")
    # SQLite UNIQUE 允许多行 NULL；无令牌运行仍然可以并存。
    s.insert_run(conn, executor("without-1", token_hash=None))
    s.insert_run(conn, executor("without-2", token_hash=None))
    assert s.active_run_by_token_hash(conn, None) is None


def test_finish_run_preserves_earlier_token_revocation(conn):
    s.insert_run(conn, executor())
    assert s.revoke_token(conn, "exec-id", at=TS)
    updated = s.finish_run(conn, "exec-id", "completed", at=LATER)
    assert updated.ended_at == LATER and updated.token_revoked_at == TS
    assert s.get_run(conn, "exec-id").token_revoked_at == TS
    assert s.active_run_by_token_hash(conn, HASH) is None


@pytest.mark.parametrize("reason,status", [("completed", "ok"), ("failed", "task_error"),
                                           ("infra_error", "infra_error"), ("cancelled", "cancelled"),
                                           ("interrupted", "cancelled")])
def test_finish_run_revokes_token_and_writes_event(conn, reason, status):
    s.insert_run(conn, executor(usage=None))
    usage = dict(input_tokens=100, cached_input_tokens=40, cache_write_input_tokens=5,
                 output_tokens=30, reasoning_output_tokens=20) if reason == "completed" else None
    updated = s.finish_run(conn, "exec-id", reason, exit_code=0 if reason == "completed" else -1,
                           usage=usage, last_message="已结束", artifacts=["result@1"], session_id="session", at=LATER)
    assert updated.state == "ended" and updated.stop_reason == reason
    assert updated.ended_at == LATER and updated.token_revoked_at == LATER
    assert updated.usage == usage and updated.artifacts == ["result@1"] and updated.session_id == "session"
    assert updated.last_message == "已结束"
    assert s.get_run(conn, "exec-id") == updated
    assert s.active_run_by_token_hash(conn, HASH) is None
    event = stored_event(conn, r.key("exec", "exec-id"))
    assert event.run_id == "exec-id" and event.actor == "codex" and event.name == "exec:codex"
    assert event.kind == "step" and event.status == status and event.parent_run_id == "ticket"
    assert event.ts == LATER and event.latency_ms == 2125
    assert (event.tokens_in, event.tokens_cached, event.tokens_out, event.tokens_reasoning) == ((100, 40, 30, 20) if usage else (None, None, None, None))
    with pytest.raises(ValueError):
        s.finish_run(conn, "exec-id", reason, at=LATER)
    assert conn.execute("SELECT COUNT(*) FROM run_events").fetchone()[0] == 1


@pytest.mark.parametrize("started_at,ended_at,expected_latency", [("not-a-date", TS, None),
    (TS, "not-a-date", None), ("2026-11-23T01:02:03", TS, None), (LATER, TS, None), (TS, TS, 0)])
def test_finish_run_unknown_partial_usage_and_unparseable_time(conn, started_at, ended_at, expected_latency):
    s.insert_run(conn, executor(agent="fake", started_at=started_at, usage=None))
    s.finish_run(conn, "exec-id", "completed", usage={"output_tokens": 7}, at=ended_at)
    event = stored_event(conn, r.key("exec", "exec-id"))
    assert event.tokens_out == 7 and event.tokens_in is None and event.tokens_cached is None
    assert event.tokens_reasoning is None and event.latency_ms == expected_latency
    assert event.name == "exec:fake" and event.actor == "fake"


def test_invalid_finish_rolls_back_and_retains_active_token(conn):
    s.insert_run(conn, executor())
    for changes in ({"stop_reason": "unknown"}, {"stop_reason": "completed", "usage": {"output_tokens": -1}}):
        with pytest.raises(ValueError):
            s.finish_run(conn, "exec-id", at=LATER, **changes)
        assert s.active_run_by_token_hash(conn, HASH) is not None
    with pytest.raises(ValueError):
        s.finish_run(conn, "missing", "completed")
    assert conn.execute("SELECT COUNT(*) FROM run_events").fetchone()[0] == 0


def test_ledger_conflicts_rollback_receipt_and_executor_changes(conn):
    s.send_message(conn, message())
    s.insert_run(conn, executor())
    for event_id in (r.key("attention", "message"), r.key("exec", "exec-id")):
        write_event(conn, RunEvent(event_id, "collision", TS, "test", "step", "collision", "ok"))
    with pytest.raises(sqlite3.IntegrityError):
        s.mark_sent(conn, "message", at=LATER)
    assert s.get_message(conn, "message").status == "pending"
    assert s.get_message(conn, "message").sent_at is None
    with pytest.raises(sqlite3.IntegrityError):
        s.finish_run(conn, "exec-id", "completed", at=LATER)
    assert s.get_run(conn, "exec-id").state == "running"
    assert s.active_run_by_token_hash(conn, HASH) is not None


def test_outer_rollback_restores_sent_message_and_finished_executor(conn):
    s.send_message(conn, message())
    s.insert_run(conn, executor())
    with pytest.raises(RuntimeError):
        with s.atomic(conn):
            s.mark_sent(conn, "message", at=TS)
            s.finish_run(conn, "exec-id", "completed", at=LATER)
            raise RuntimeError("外层失败")
    assert s.get_message(conn, "message").status == "pending"
    assert s.get_run(conn, "exec-id").state == "running"
    assert conn.execute("SELECT COUNT(*) FROM run_events").fetchone()[0] == 0


def test_artifact_versions_approval_and_hash_integrity(conn):
    assert s.get_artifact(conn, "policy", 1) is None
    assert s.latest_approved(conn, "policy") is None
    first = s.add_artifact_version(conn, "policy", "workflow_config", "第一版", at=TS)
    second = s.add_artifact_version(conn, "policy", "workflow_config", "第二版", at=LATER)
    assert first.version == 1 and first.parent is None and first.status == "candidate"
    assert second.version == 2 and second.parent == 1 and second.status == "candidate"
    assert s.get_artifact(conn, "policy", 1) == (first, "第一版")
    assert s.latest_approved(conn, "policy") is None
    approved_first = s.approve_artifact(conn, "policy", 1, "用户", "通过", at=TS)
    assert approved_first.approvals == [{"by": "用户", "at": TS, "decision": "accept", "note": "通过"}]
    assert s.latest_approved(conn, "policy") == (approved_first, "第一版")
    approved_second = s.approve_artifact(conn, "policy", 2, "用户", "通过新版", at=LATER)
    assert s.latest_approved(conn, "policy") == (approved_second, "第二版")
    approved_first = s.approve_artifact(conn, "policy", 1, "另一位用户", "再确认", at=LATER)
    assert len(approved_first.approvals) == 2
    assert s.latest_approved(conn, "policy")[0].version == 2
    assert conn.execute("SELECT created_at FROM artifacts WHERE artifact_id='policy' AND version=2").fetchone()[0] == LATER
    with pytest.raises(ValueError, match="不存在"):
        s.approve_artifact(conn, "policy", 3, "用户", "缺失")
    conn.execute("UPDATE artifacts SET content='损坏' WHERE artifact_id='policy' AND version=2")
    with pytest.raises(ValueError, match="内容和哈希对不上"):
        s.get_artifact(conn, "policy", 2)
    with pytest.raises(ValueError, match="对不上"):
        s.latest_approved(conn, "policy")
    with pytest.raises(ValueError, match="对不上"):
        s.approve_artifact(conn, "policy", 2, "用户", "不能审批损坏内容")


def test_artifact_version_allocation_visible_to_second_connection(tmp_path):
    path = tmp_path / "versions.db"
    with closing(s.connect_router_state(path)) as first, closing(s.connect_router_state(path)) as second:
        assert s.add_artifact_version(first, "policy", "prompt", "一").version == 1
        assert s.add_artifact_version(second, "policy", "prompt", "二").version == 2
        assert s.add_artifact_version(first, "other", "prompt", "独立编号").version == 1


def test_json_text_and_boolean_encoding(conn):
    event = trigger(text="中文事件")
    event.meta["说明"] = ["中文", None]
    s.receive_trigger(conn, event)
    raw = conn.execute("SELECT human,meta_json FROM triggers").fetchone()
    assert raw[0] == 1 and "中文" in raw[1] and "\\u" not in raw[1]
    s.insert_run(conn, executor(usage=None))
    assert conn.execute("SELECT usage_json FROM executor_runs").fetchone()[0] is None
    assert s.get_trigger(conn, event.trigger_id) == event


@dataclass
class BooleanProbe:
    """用新字段名证明布尔解码依赖类型，不依赖生产字段名单。"""

    enabled: bool
    count: int

    @classmethod
    def from_dict(cls, d: dict) -> BooleanProbe:
        return cls(**d)


def test_boolean_columns_are_inferred_from_record_annotations(conn):
    assert s._boolean_fields(BooleanProbe) == {"enabled"}
    assert s._boolean_fields(r.Trigger) == {"human"}
    assert s._boolean_fields(r.Disposition) == {"requeued"}
    for value in (0, 1):
        decoded = s._records(conn, BooleanProbe, "SELECT ? AS enabled, ? AS count", (value, value))[0]
        assert decoded.enabled is bool(value)
        assert type(decoded.count) is int
        assert decoded.count == value
