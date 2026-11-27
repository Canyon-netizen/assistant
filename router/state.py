"""调度状态库；显式事务可组合，事件与发件收据按稳定 id 去重。"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import fields, replace
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from core.paths import data_path
from core.records import Artifact, RunEvent, _enum, _string
from mcp_server.state import connect_state, open_state
from router.records import (
    GATE_OUTCOMES, AttentionFeedback, Decision, Disposition, Effect, ExecutorRun,
    OutboxMessage, Ticket, Trigger, _nonnegative, key, now_ts,
)

# 多列标 PRIMARY KEY 表示复合主键；建表时合并成表级声明。
# 非主键列定义必须可直接用于 ADD COLUMN，不得含 UNIQUE；唯一性统一放 INDEXES。
# 主键仅用于建表，旧表缺主键列时明确报错，不重建或改写已有列。
TABLES = {
    "triggers": [
        ("trigger_id", "TEXT NOT NULL PRIMARY KEY"), ("source", "TEXT NOT NULL"),
        ("thread", "TEXT NOT NULL"), ("actor", "TEXT NOT NULL"),
        ("human", "INTEGER NOT NULL"), ("at", "TEXT NOT NULL"),
        ("text", "TEXT NOT NULL"), ("meta_json", "TEXT NOT NULL DEFAULT '{}'"),
    ],
    "dispositions": [
        ("trigger_id", "TEXT NOT NULL PRIMARY KEY"), ("state", "TEXT NOT NULL"),
        ("filtered_reason", "TEXT"), ("decision_id", "TEXT"),
        ("fanout_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("requeued", "INTEGER NOT NULL DEFAULT 0"), ("updated_at", "TEXT NOT NULL"),
    ],
    "tickets": [
        ("ticket_id", "TEXT NOT NULL PRIMARY KEY"), ("title", "TEXT NOT NULL"),
        ("kind", "TEXT NOT NULL"), ("decision_id", "TEXT NOT NULL"),
        ("mandate_json", "TEXT NOT NULL"), ("flow", "TEXT"),
        ("steps_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("threads_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("inputs_json", "TEXT NOT NULL DEFAULT '[]'"), ("workdir", "TEXT NOT NULL"),
        ("state", "TEXT NOT NULL DEFAULT 'open'"), ("ended_json", "TEXT"),
        ("created_at", "TEXT NOT NULL"), ("updated_at", "TEXT NOT NULL"),
    ],
    "decisions": [
        ("decision_id", "TEXT NOT NULL PRIMARY KEY"), ("kind", "TEXT NOT NULL"),
        ("thread", "TEXT"), ("trigger_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("ticket_id", "TEXT"), ("step_id", "TEXT"), ("policy_version", "TEXT NOT NULL"),
        ("reason_json", "TEXT NOT NULL DEFAULT '[]'"), ("outcome", "TEXT"),
        ("decided_by", "TEXT"), ("decided_at", "TEXT"), ("created_at", "TEXT NOT NULL"),
    ],
    "effects": [
        ("kind", "TEXT NOT NULL"), ("key", "TEXT NOT NULL"),
        ("payload_json", "TEXT NOT NULL"), ("seq", "INTEGER PRIMARY KEY AUTOINCREMENT"),
        ("generation", "INTEGER NOT NULL DEFAULT 0"),
        ("attempts", "INTEGER NOT NULL DEFAULT 0"), ("error", "TEXT NOT NULL DEFAULT ''"),
        ("due_ms", "INTEGER NOT NULL"), ("since", "TEXT NOT NULL"),
    ],
    "outbox": [
        ("message_id", "TEXT NOT NULL PRIMARY KEY"), ("ticket_id", "TEXT"),
        ("purpose", "TEXT NOT NULL"), ("decision_id", "TEXT"),
        ("channel", "TEXT NOT NULL DEFAULT 'inbox'"), ("text", "TEXT NOT NULL"),
        ("status", "TEXT NOT NULL DEFAULT 'pending'"), ("created_at", "TEXT NOT NULL"),
        ("sent_at", "TEXT"), ("dropped_reason", "TEXT"),
    ],
    "attention_feedback": [
        ("id", "INTEGER PRIMARY KEY AUTOINCREMENT"), ("message_id", "TEXT NOT NULL"),
        ("verdict", "TEXT NOT NULL"), ("note", "TEXT"),
        ("actor", "TEXT NOT NULL"), ("ts", "TEXT NOT NULL"),
    ],
    "executor_runs": [
        ("run_id", "TEXT NOT NULL PRIMARY KEY"), ("ticket_id", "TEXT"), ("step_id", "TEXT"),
        ("agent", "TEXT NOT NULL"), ("agent_version", "TEXT"),
        ("workdir", "TEXT NOT NULL"), ("policy_json", "TEXT NOT NULL"),
        ("token_hash", "TEXT"), ("token_revoked_at", "TEXT"), ("pid", "INTEGER"),
        ("state", "TEXT NOT NULL DEFAULT 'running'"), ("stop_reason", "TEXT"),
        ("exit_code", "INTEGER"), ("usage_json", "TEXT"), ("session_id", "TEXT"),
        ("last_message", "TEXT"), ("artifacts_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("events_path", "TEXT"), ("started_at", "TEXT NOT NULL"), ("ended_at", "TEXT"),
    ],
    "artifacts": [
        ("artifact_id", "TEXT NOT NULL PRIMARY KEY"),
        ("version", "INTEGER NOT NULL PRIMARY KEY"), ("kind", "TEXT NOT NULL"),
        ("content_hash", "TEXT NOT NULL"), ("content", "TEXT NOT NULL"),
        ("parent", "INTEGER"), ("status", "TEXT NOT NULL DEFAULT 'candidate'"),
        ("receipts_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("approvals_json", "TEXT NOT NULL DEFAULT '[]'"), ("created_at", "TEXT NOT NULL"),
    ],
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_triggers_thread_at ON triggers(thread, at)",
    "CREATE INDEX IF NOT EXISTS idx_dispositions_queued ON dispositions(state) WHERE state='queued'",
    "CREATE INDEX IF NOT EXISTS idx_tickets_open ON tickets(state) WHERE state='open'",
    "CREATE INDEX IF NOT EXISTS idx_decisions_thread ON decisions(thread)",
    "CREATE INDEX IF NOT EXISTS idx_decisions_pending_gate ON decisions(kind) WHERE kind='gate' AND outcome IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_effects_due ON effects(kind, due_ms, seq)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_effects_kind_key ON effects(kind, key)",
    "CREATE INDEX IF NOT EXISTS idx_outbox_ticket ON outbox(ticket_id)",
    "CREATE INDEX IF NOT EXISTS idx_attention_feedback_message ON attention_feedback(message_id)",
    "CREATE INDEX IF NOT EXISTS idx_executor_runs_ticket ON executor_runs(ticket_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_executor_runs_token ON executor_runs(token_hash)",
]


def _create_table(conn, table, columns) -> None:
    primary = [name for name, definition in columns if "PRIMARY KEY" in definition]
    definitions = []
    for name, definition in columns:
        if len(primary) > 1:
            definition = definition.replace(" PRIMARY KEY", "")
        definitions.append(f'"{name}" {definition}')
    if len(primary) > 1:
        definitions.append("PRIMARY KEY (" + ",".join(primary) + ")")
    conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({','.join(definitions)})")


def connect_router_state(path=None) -> sqlite3.Connection:
    """先建旧表，再进入显式事务模式并原子补齐新表、列和索引。"""
    conn = connect_state(data_path("assistant_state.db") if path is None else path)
    try:
        # connect_state 已结束初始化；此时切换不会提交调用方的业务事务。
        conn.isolation_level = None
        with atomic(conn):
            for table, columns in TABLES.items():
                _create_table(conn, table, columns)
                existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                missing = [(name, definition) for name, definition in columns if name not in existing]
                for name, definition in missing:
                    if "PRIMARY KEY" in definition:
                        raise ValueError(f"表 {table} 缺主键列 {name}，不能自动迁移")
                for name, definition in missing:
                    conn.execute(f'ALTER TABLE {table} ADD COLUMN "{name}" {definition}')
            for statement in INDEXES:
                conn.execute(statement)
    except BaseException:
        conn.close()
        raise
    return conn


def open_router_state(path) -> sqlite3.Connection:
    """只打开已初始化的库并启用显式事务；建表和迁移只由 connect_router_state 负责。"""
    conn = open_state(path)
    conn.isolation_level = None
    return conn


@contextmanager
def read_snapshot(conn):
    """独立只读事务：BEGIN DEFERRED 后退出时 ROLLBACK，不提交，也不允许嵌套。

    WAL 下第一条查询开始后，本连接一直读取同一份快照，其他连接照常写。
    里面不许写，不能与会 BEGIN IMMEDIATE 的 atomic 混用。
    """
    if conn.in_transaction:
        raise ValueError("读取快照不能嵌套事务，请在已有事务结束后重试")
    conn.execute("BEGIN DEFERRED")
    try:
        yield
    finally:
        conn.execute("ROLLBACK")


@contextmanager
def atomic(conn):
    """外层占写锁；内层保存点只回滚自身，不使用隐式提交的 with conn。"""
    nested = conn.in_transaction
    savepoint = "router_" + uuid4().hex
    conn.execute(f"SAVEPOINT {savepoint}" if nested else "BEGIN IMMEDIATE")
    try:
        yield
        conn.execute(f"RELEASE SAVEPOINT {savepoint}" if nested else "COMMIT")
    except BaseException:
        if nested:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        else:
            conn.execute("ROLLBACK")
        raise


def _encode(table, values) -> dict:
    """按表列编码；JSON 的 None 对应 SQL NULL，保留未知用量语义。"""
    encoded = {}
    for column, _ in TABLES[table]:
        name = column[:-5] if column.endswith("_json") else column
        if name not in values:
            continue
        value = values[name]
        if column.endswith("_json") and value is not None:
            value = json.dumps(value, ensure_ascii=False)
        elif type(value) is bool:
            value = int(value)
        encoded[column] = value
    return encoded


def _insert(conn, table, values, ignore=False):
    columns = ",".join(f'"{name}"' for name in values)
    marks = ",".join("?" for _ in values)
    conflict = " OR IGNORE" if ignore else ""
    return conn.execute(f"INSERT{conflict} INTO {table} ({columns}) VALUES ({marks})",
                        tuple(values.values()))


def _update(conn, table, values, where, params):
    assignments = ",".join(f'"{name}"=?' for name in values)
    return conn.execute(f"UPDATE {table} SET {assignments} WHERE {where}",
                        (*values.values(), *params))


def _boolean_fields(cls) -> set[str]:
    """延迟注解下字段类型是字符串；按契约类型识别布尔列。"""
    return {item.name for item in fields(cls) if item.type == "bool"}


def _records(conn, cls, sql, params=()) -> list:
    """不修改连接的 row_factory，兼容同连接上的旧状态库读取。"""
    cursor = conn.execute(sql, params)
    names = [column[0] for column in cursor.description]
    boolean_fields = _boolean_fields(cls)
    records = []
    for row in cursor:
        values = {}
        for name, value in zip(names, row):
            if name.endswith("_json"):
                name = name[:-5]
                value = None if value is None else json.loads(value)
            elif name in boolean_fields and type(value) is int and value in (0, 1):
                value = bool(value)
            values[name] = value
        records.append(cls.from_dict(values))
    return records


def _get(conn, table, cls, column, value):
    records = _records(conn, cls, f'SELECT * FROM {table} WHERE "{column}"=?', (value,))
    return records[0] if records else None


def _insert_event(conn, event: RunEvent) -> None:
    """照旧库编码 RunEvent，提交权留给调用方的 atomic。"""
    values = event.to_dict()
    for name in ("artifacts", "tags"):
        values[name] = json.dumps(values[name], ensure_ascii=False)
    _insert(conn, "run_events", values)


def receive_trigger(conn, trigger, filtered_reason=None, at=None) -> str:
    """第一次接收同时落事件与去向；重复接收不覆盖内容。"""
    with atomic(conn):
        trigger = Trigger.from_dict(trigger.to_dict())
        inserted = _insert(conn, "triggers", _encode("triggers", trigger.to_dict()), True)
        if not inserted.rowcount:
            return "duplicate"
        disposition = Disposition(
            trigger.trigger_id, "filtered" if filtered_reason is not None else "queued",
            now_ts() if at is None else at, filtered_reason=filtered_reason)
        _insert(conn, "dispositions", _encode("dispositions", disposition.to_dict()))
        return "filtered" if filtered_reason is not None else "stored"


def get_trigger(conn, trigger_id) -> Trigger | None:
    return _get(conn, "triggers", Trigger, "trigger_id", trigger_id)


def get_disposition(conn, trigger_id) -> Disposition | None:
    return _get(conn, "dispositions", Disposition, "trigger_id", trigger_id)


def queued_by_thread(conn) -> dict[str, list[Trigger]]:
    events = _records(conn, Trigger,
                      "SELECT t.* FROM triggers t JOIN dispositions d USING(trigger_id) "
                      "WHERE d.state='queued' ORDER BY t.at,t.trigger_id")
    grouped = {}
    for event in events:
        grouped.setdefault(event.thread, []).append(event)
    return grouped


def mark_decided(conn, trigger_ids, decision_id, at=None) -> int:
    with atomic(conn):
        _string(decision_id, "decision_id")
        updated_at = now_ts() if at is None else at
        _string(updated_at, "at")
        count = 0
        for trigger_id in dict.fromkeys(trigger_ids):
            count += conn.execute(
                "UPDATE dispositions SET state='decided',decision_id=?,updated_at=? "
                "WHERE trigger_id=? AND state='queued'",
                (decision_id, updated_at, trigger_id)).rowcount
        return count


def add_fanout(conn, trigger_id, ticket_ids, at=None) -> None:
    with atomic(conn):
        current = get_disposition(conn, trigger_id)
        if current is None:
            raise ValueError("事件去向不存在")
        updated = replace(current, fanout=list(dict.fromkeys([*current.fanout, *ticket_ids])),
                          updated_at=now_ts() if at is None else at)
        _update(conn, "dispositions", _encode("dispositions", updated.to_dict()),
                "trigger_id=?", (trigger_id,))


def requeue_trigger(conn, trigger_id, at=None) -> None:
    with atomic(conn):
        updated_at = now_ts() if at is None else at
        _string(updated_at, "at")
        conn.execute("UPDATE dispositions SET state='queued',requeued=1,decision_id=NULL,"
                     "filtered_reason=NULL,updated_at=? WHERE trigger_id=?", (updated_at, trigger_id))


def insert_ticket(conn, ticket) -> bool:
    with atomic(conn):
        ticket = Ticket.from_dict(ticket.to_dict())
        return bool(_insert(conn, "tickets", _encode("tickets", ticket.to_dict()), True).rowcount)


def insert_decision(conn, decision) -> bool:
    with atomic(conn):
        decision = Decision.from_dict(decision.to_dict())
        return bool(_insert(conn, "decisions", _encode("decisions", decision.to_dict()), True).rowcount)


def get_ticket(conn, ticket_id) -> Ticket | None:
    return _get(conn, "tickets", Ticket, "ticket_id", ticket_id)


def get_decision(conn, decision_id) -> Decision | None:
    return _get(conn, "decisions", Decision, "decision_id", decision_id)


def save_ticket(conn, ticket, at=None) -> Ticket:
    with atomic(conn):
        values = ticket.to_dict()
        values["updated_at"] = now_ts() if at is None else at
        updated = Ticket.from_dict(values)
        if not _update(conn, "tickets", _encode("tickets", updated.to_dict()),
                       "ticket_id=?", (ticket.ticket_id,)).rowcount:
            raise ValueError("工单不存在")
        return updated


def open_tickets(conn) -> list[Ticket]:
    return _records(conn, Ticket, "SELECT * FROM tickets WHERE state='open' ORDER BY created_at,ticket_id")


def tickets_on_thread(conn, thread, include_ended=True) -> list[Ticket]:
    where = "" if include_ended else " AND state='open'"
    return _records(conn, Ticket,
                    "SELECT * FROM tickets WHERE EXISTS (SELECT 1 FROM json_each(threads_json) "
                    "WHERE value=?)" + where + " ORDER BY created_at,ticket_id", (thread,))


def pending_gates(conn) -> list[Decision]:
    return _records(conn, Decision, "SELECT * FROM decisions WHERE kind='gate' AND outcome IS NULL "
                    "ORDER BY created_at,decision_id")


def decide_gate(conn, decision_id, outcome, by, at=None) -> Decision:
    with atomic(conn):
        _enum(outcome, "outcome", GATE_OUTCOMES)
        current = get_decision(conn, decision_id)
        if current is None or current.kind != "gate":
            raise ValueError("决定不存在或不是 gate 人工闸门")
        if current.outcome is not None:
            raise ValueError("人工闸门已经审批，不能再次批准或驳回")
        updated = replace(current, outcome=outcome, decided_by=by,
                          decided_at=now_ts() if at is None else at)
        _update(conn, "decisions", _encode("decisions", updated.to_dict()), "decision_id=?", (decision_id,))
        return updated


def enqueue_effect(conn, kind, key, payload, now_ms=None, due_ms=None) -> None:
    """毫秒截止时间决定可领取性；替换保留 seq，立即重新到期。"""
    with atomic(conn):
        now_ms = time.time_ns() // 1_000_000 if now_ms is None else now_ms
        _nonnegative(now_ms, "now_ms")
        current = _records(conn, Effect, 'SELECT * FROM effects WHERE kind=? AND "key"=?', (kind, key))
        if current:
            updated = replace(current[0], payload=payload, generation=current[0].generation + 1,
                              attempts=0, error="", due_ms=now_ms)
            _update(conn, "effects", _encode("effects", updated.to_dict()), 'kind=? AND "key"=?', (kind, key))
        else:
            effect = Effect(kind, key, payload, 0, now_ms if due_ms is None else due_ms, now_ts())
            values = _encode("effects", effect.to_dict())
            values.pop("seq")  # 入队序号只由 SQLite 分配，删除后也不复用。
            _insert(conn, "effects", values)


def due_effects(conn, kind, now_ms, limit) -> list[Effect]:
    _nonnegative(now_ms, "now_ms")
    _nonnegative(limit, "limit")
    return _records(conn, Effect, "SELECT * FROM effects WHERE kind=? AND due_ms<=? ORDER BY seq LIMIT ?",
                    (kind, now_ms, limit))


def complete_effect(conn, effect) -> bool:
    with atomic(conn):
        return bool(conn.execute("DELETE FROM effects WHERE seq=? AND generation=?",
                                 (effect.seq, effect.generation)).rowcount)


def fail_effect(conn, effect, error, now_ms, base_ms, max_ms) -> bool:
    with atomic(conn):
        for name, value in (("now_ms", now_ms), ("base_ms", base_ms), ("max_ms", max_ms)):
            _nonnegative(value, name)
        _string(error, "error")
        current = _records(conn, Effect, "SELECT * FROM effects WHERE seq=? AND generation=?",
                           (effect.seq, effect.generation))
        if not current:
            return False
        effect = current[0]
        # 先判断是否封顶，避免长期故障时构造无限增长的大整数。
        if base_ms == 0:
            delay = 0
        elif effect.attempts >= max_ms.bit_length():
            delay = max_ms
        else:
            delay = min(max_ms, base_ms * 2 ** effect.attempts)
        return bool(conn.execute(
            "UPDATE effects SET attempts=attempts+1,error=?,due_ms=? WHERE seq=? AND generation=?",
            (error, now_ms + delay, effect.seq, effect.generation)).rowcount)


def defer_effect(conn, effect, delay_ms, now_ms) -> bool:
    with atomic(conn):
        _nonnegative(delay_ms, "delay_ms")
        _nonnegative(now_ms, "now_ms")
        return bool(conn.execute("UPDATE effects SET due_ms=? WHERE seq=? AND generation=?",
                                 (now_ms + delay_ms, effect.seq, effect.generation)).rowcount)


def cancel_effect(conn, kind, key) -> bool:
    with atomic(conn):
        return bool(conn.execute('DELETE FROM effects WHERE kind=? AND "key"=?', (kind, key)).rowcount)


def send_message(conn, message) -> bool:
    with atomic(conn):
        message = OutboxMessage.from_dict(message.to_dict())
        if message.status != "pending":
            raise ValueError("只能排入 pending 消息")
        if not _insert(conn, "outbox", _encode("outbox", message.to_dict()), True).rowcount:
            return False
        enqueue_effect(conn, "reply", message.message_id, {})
        return True


def get_message(conn, message_id) -> OutboxMessage | None:
    return _get(conn, "outbox", OutboxMessage, "message_id", message_id)


def pending_messages(conn) -> list[OutboxMessage]:
    return _records(conn, OutboxMessage, "SELECT * FROM outbox WHERE status='pending' ORDER BY created_at,message_id")


def mark_sent(conn, message_id, at=None) -> bool:
    with atomic(conn):
        current = get_message(conn, message_id)
        if current is None:
            return False
        if current.status == "dropped":
            raise ValueError("已丢弃的消息不能标记为送达")
        if current.status == "sent":
            return False
        updated = replace(current, status="sent", sent_at=now_ts() if at is None else at)
        _update(conn, "outbox", _encode("outbox", updated.to_dict()), "message_id=?", (message_id,))
        tags = ["attention"]
        if current.ticket_id is not None:
            tags.append(f"ticket:{current.ticket_id}")
        _insert_event(conn, RunEvent(event_id=key("attention", message_id), run_id=message_id,
                                    ts=updated.sent_at, actor="router", kind="step", name=current.purpose,
                                    status="ok", parent_run_id=current.ticket_id, tags=tags))
        return True


def mark_dropped(conn, message_id, reason) -> bool:
    with atomic(conn):
        current = get_message(conn, message_id)
        if current is None or current.status != "pending":
            return False
        updated = replace(current, status="dropped", dropped_reason=reason)
        _update(conn, "outbox", _encode("outbox", updated.to_dict()), "message_id=?", (message_id,))
        cancel_effect(conn, "reply", message_id)
        return True


def add_attention_feedback(conn, feedback) -> int:
    with atomic(conn):
        feedback = AttentionFeedback.from_dict(feedback.to_dict())
        if get_message(conn, feedback.message_id) is None:
            raise ValueError("消息不存在，不能标注注意力")
        values = _encode("attention_feedback", feedback.to_dict())
        values.pop("id")
        return _insert(conn, "attention_feedback", values).lastrowid


def latest_feedback(conn, message_id) -> AttentionFeedback | None:
    records = _records(conn, AttentionFeedback, "SELECT * FROM attention_feedback WHERE message_id=? ORDER BY id DESC LIMIT 1",
                       (message_id,))
    return records[0] if records else None


def attention_summary(conn, ticket_id=None) -> list[dict]:
    """只数注意力台账；标注按自增 id 取最后一次，时间字符串不参与覆盖。"""
    where = "" if ticket_id is None else " AND e.parent_run_id=?"
    params = () if ticket_id is None else (ticket_id,)
    cursor = conn.execute(
        "SELECT e.parent_run_id, SUM(CASE WHEN e.name IN ('notify','ask') THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN e.name='ask' THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN f.verdict='unnecessary' THEN 1 ELSE 0 END) "
        "FROM run_events e LEFT JOIN attention_feedback f ON f.id=("
        "SELECT MAX(id) FROM attention_feedback WHERE message_id=e.run_id) "
        "WHERE EXISTS (SELECT 1 FROM json_each(e.tags) WHERE value='attention')" + where +
        " GROUP BY e.parent_run_id ORDER BY e.parent_run_id", params)
    return [{"ticket_id": ticket, "messages": messages, "asks": asks, "unnecessary": unnecessary}
            for ticket, messages, asks, unnecessary in cursor]


def find_message_ids(conn, prefix) -> list[str]:
    """只查已送出消息；按字面前缀匹配，不把用户输入当 LIKE 通配符。"""
    return [row[0] for row in conn.execute(
        "SELECT message_id FROM outbox WHERE status='sent' AND substr(message_id,1,?)=? ORDER BY message_id",
        (len(prefix), prefix))]


def attention_messages(conn, ticket_id) -> list[dict]:
    """按送达时间列消息；最新标注按自增 id 取，和汇总使用同一口径。"""
    cursor = conn.execute(
        "SELECT m.message_id,m.purpose,m.sent_at,m.text,f.verdict,f.note,f.ts "
        "FROM outbox m LEFT JOIN attention_feedback f ON f.id=("
        "SELECT MAX(id) FROM attention_feedback WHERE message_id=m.message_id) "
        "WHERE m.status='sent' AND m.ticket_id=? ORDER BY m.sent_at,m.message_id", (ticket_id,))
    names = ("message_id", "purpose", "sent_at", "text", "verdict", "note", "marked_at")
    return [dict(zip(names, row)) for row in cursor]


def insert_run(conn, executor_run) -> None:
    with atomic(conn):
        executor_run = ExecutorRun.from_dict(executor_run.to_dict())
        try:
            _insert(conn, "executor_runs", _encode("executor_runs", executor_run.to_dict()))
        except sqlite3.IntegrityError as exc:
            raise ValueError("运行 run_id 或 token_hash 重复") from exc


def get_run(conn, run_id) -> ExecutorRun | None:
    return _get(conn, "executor_runs", ExecutorRun, "run_id", run_id)


def set_run_pid(conn, run_id, pid) -> None:
    """进程启动后补齐 pid；只允许更新仍在运行的记录。"""
    _nonnegative(pid, "pid")
    with atomic(conn):
        if not conn.execute("UPDATE executor_runs SET pid=? WHERE run_id=? AND state='running'",
                            (pid, run_id)).rowcount:
            raise ValueError("运行不存在或已经结束，不能设置 pid：请先插入 running 的运行")


def active_run_by_token_hash(conn, token_hash) -> ExecutorRun | None:
    records = _records(conn, ExecutorRun,
                       "SELECT * FROM executor_runs WHERE token_hash=? AND state='running' AND token_revoked_at IS NULL",
                       (token_hash,))
    return records[0] if records else None


def revoke_token(conn, run_id, at=None) -> bool:
    with atomic(conn):
        revoked_at = now_ts() if at is None else at
        _string(revoked_at, "at")
        return bool(conn.execute("UPDATE executor_runs SET token_revoked_at=? WHERE run_id=? AND token_revoked_at IS NULL",
                                 (revoked_at, run_id)).rowcount)


def _latency_ms(started_at, ended_at) -> int | None:
    """仅台账耗时解析日期；混合时区或负耗时无法形成有效延迟。"""
    try:
        elapsed = datetime.fromisoformat(ended_at) - datetime.fromisoformat(started_at)
        milliseconds = elapsed // timedelta(milliseconds=1)
        return milliseconds if milliseconds >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def finish_run(conn, run_id, stop_reason, exit_code=None, usage=None, last_message=None,
               artifacts=None, session_id=None, at=None) -> ExecutorRun:
    with atomic(conn):
        current = get_run(conn, run_id)
        if current is None or current.state != "running":
            raise ValueError("运行不存在或已经结束，只能结束 running 的运行")
        ended_at = now_ts() if at is None else at
        updated = replace(current, state="ended", stop_reason=stop_reason, exit_code=exit_code,
                          usage=usage, last_message=last_message,
                          artifacts=current.artifacts if artifacts is None else artifacts,
                          session_id=session_id, ended_at=ended_at,
                          token_revoked_at=current.token_revoked_at or ended_at)
        statuses = {"completed": "ok", "failed": "task_error", "infra_error": "infra_error",
                    "cancelled": "cancelled", "interrupted": "cancelled"}
        tokens = {} if usage is None else usage
        event = RunEvent(
            event_id=key("exec", run_id), run_id=run_id, ts=ended_at, actor=updated.agent,
            kind="step", name=f"exec:{updated.agent}", status=statuses[stop_reason],
            parent_run_id=updated.ticket_id, tokens_in=tokens.get("input_tokens"),
            tokens_cached=tokens.get("cached_input_tokens"), tokens_out=tokens.get("output_tokens"),
            tokens_reasoning=tokens.get("reasoning_output_tokens"),
            latency_ms=_latency_ms(updated.started_at, ended_at))
        _update(conn, "executor_runs", _encode("executor_runs", updated.to_dict()), "run_id=?", (run_id,))
        _insert_event(conn, event)
        return updated


def add_artifact_version(conn, artifact_id, kind, content, at=None) -> Artifact:
    with atomic(conn):
        _string(content, "content")
        created_at = now_ts() if at is None else at
        _string(created_at, "at")
        parent = conn.execute("SELECT MAX(version) FROM artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()[0]
        artifact = Artifact(artifact_id, kind, 1 if parent is None else parent + 1,
                            sha256(content.encode("utf-8")).hexdigest(), parent=parent)
        values = {**artifact.to_dict(), "content": content, "created_at": created_at}
        _insert(conn, "artifacts", _encode("artifacts", values))
        return artifact


def approve_artifact(conn, artifact_id, version, by, note, at=None) -> Artifact:
    with atomic(conn):
        current = get_artifact(conn, artifact_id, version)
        if current is None:
            raise ValueError("产物版本不存在")
        artifact, _ = current
        approval = {"by": by, "at": now_ts() if at is None else at, "decision": "accept", "note": note}
        updated = replace(artifact, status="approved", approvals=[*artifact.approvals, approval])
        _update(conn, "artifacts", _encode("artifacts", updated.to_dict()),
                "artifact_id=? AND version=?", (artifact_id, version))
        return updated


def get_artifact(conn, artifact_id, version) -> tuple[Artifact, str] | None:
    cursor = conn.execute("SELECT * FROM artifacts WHERE artifact_id=? AND version=?", (artifact_id, version))
    row = cursor.fetchone()
    if row is None:
        return None
    values = dict(zip([column[0] for column in cursor.description], row))
    content = values.pop("content")
    for name in ("receipts", "approvals"):
        values[name] = json.loads(values.pop(name + "_json"))
    artifact = Artifact.from_dict(values)
    _string(content, "content")
    if sha256(content.encode("utf-8")).hexdigest() != artifact.content_hash:
        raise ValueError("产物内容和哈希对不上")
    return artifact, content


def latest_approved(conn, artifact_id) -> tuple[Artifact, str] | None:
    row = conn.execute("SELECT MAX(version) FROM artifacts WHERE artifact_id=? AND status='approved'",
                       (artifact_id,)).fetchone()
    return None if row[0] is None else get_artifact(conn, artifact_id, row[0])


def find_trigger_ids(conn, prefix) -> list[str]:
    """按字面前缀查事件标识；不把通配符解释成查询条件。"""
    return [row[0] for row in conn.execute(
        "SELECT trigger_id FROM triggers WHERE substr(trigger_id, 1, ?) = ? ORDER BY trigger_id",
        (len(prefix), prefix))]


def all_tickets(conn) -> list[Ticket]:
    """包含已结束工单，按创建时间和标识稳定排序。"""
    return _records(conn, Ticket, "SELECT * FROM tickets ORDER BY created_at,ticket_id")


def latest_trigger_on_thread(conn, thread) -> Trigger | None:
    """返回线程最后一次已入库快照；不推进任何扫描状态。"""
    records = _records(conn, Trigger, "SELECT * FROM triggers WHERE thread=? "
                       "ORDER BY at DESC, trigger_id DESC LIMIT 1", (thread,))
    return records[0] if records else None


def queued_on_thread(conn, thread) -> list[Trigger]:
    """调用方持有写锁后读取完整批次；本查询不自行开启事务。"""
    return _records(conn, Trigger,
                    "SELECT t.* FROM triggers t JOIN dispositions d USING(trigger_id) "
                    "WHERE t.thread=? AND d.state='queued' ORDER BY t.at,t.trigger_id", (thread,))


def get_effect(conn, kind, effect_key) -> Effect | None:
    """包括尚未到期的副作用，供推进时避免覆盖退避状态。"""
    records = _records(conn, Effect, 'SELECT * FROM effects WHERE kind=? AND "key"=?',
                       (kind, effect_key))
    return records[0] if records else None


def running_runs(conn) -> list[ExecutorRun]:
    """启动恢复读取所有遗留运行，包括尚未回填工单的运行。"""
    return _records(conn, ExecutorRun,
                    "SELECT * FROM executor_runs WHERE state='running' ORDER BY started_at,run_id")


def runs_for_step(conn, ticket_id, step_id) -> list[ExecutorRun]:
    """按插入顺序读取尝试，供连续基础设施错误计数和派发中断恢复。"""
    return _records(conn, ExecutorRun,
                    "SELECT * FROM executor_runs WHERE ticket_id=? AND step_id=? ORDER BY rowid",
                    (ticket_id, step_id))


def close_ticket_pending(conn, ticket_id, at=None) -> None:
    """与结束工单共用事务，收掉待批闸门和未送达消息；新结束通知由调用方另行入队。"""
    with atomic(conn):
        for gate in pending_gates(conn):
            if gate.ticket_id == ticket_id:
                decide_gate(conn, gate.decision_id, "rejected", by="router", at=at)
        for message in pending_messages(conn):
            if message.ticket_id == ticket_id:
                mark_dropped(conn, message.message_id, "工单已结束")


def gate_decisions_with_prefix(conn, prefix) -> list[Decision]:
    """已结束工单的闸门也能查到，供命令行明确说明不能再批。"""
    return _records(conn, Decision,
                    "SELECT * FROM decisions WHERE kind='gate' AND substr(decision_id,1,?)=?",
                    (len(prefix), prefix))


def has_serve_work(conn) -> bool:
    """只查是否有未结束的流程或任意副作用，不读取完整工单和队列。"""
    return bool(conn.execute(
        "SELECT EXISTS(SELECT 1 FROM tickets WHERE state='open' AND flow IS NOT NULL) "
        "OR EXISTS(SELECT 1 FROM effects)").fetchone()[0])
