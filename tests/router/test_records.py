"""调度契约的往返、类型边界与每条状态约束；不访问状态库。"""
from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import MISSING, fields
from datetime import datetime
from hashlib import sha256

import pytest

from router import records as r

TS = "2026-11-23T01:02:03.000+00:00"
HASH = "0123456789abcdef" * 4


def policy(**changes) -> dict:
    return {"sandbox": "workspace-write", "web_search": False, "outbound": False,
            "untrusted_input": True, **changes}


def mandate() -> dict:
    return {"policy_version": "policy:router@1", "rules": ["manual"], "actor": "用户",
            "scope": "project:示例", "basis": {"source": "manual", "trigger_id": "event"},
            "limits": {"sandbox_max": "workspace-write", "outbound": False},
            "task_md": {"path": "TASK.md", "sha256": HASH}}


def record_data(cls) -> dict:
    """每次返回独立数据，参数化用例间不共享可变字段。"""
    cases = {
        r.Trigger: dict(trigger_id="event", source="manual", thread="manual:任务", actor="用户",
                        human=True, at=TS, text="开始", meta={"nested": [1, False, None]}),
        r.Disposition: dict(trigger_id="event", state="queued", updated_at=TS),
        r.Step: dict(step_id="exec-1", kind="exec", input_hash=HASH,
                     output_ref={"path": "结果.md", "sha256": HASH}, run_id="exec-id"),
        r.Ticket: dict(ticket_id="ticket", title="核查", kind="task", decision_id="decision",
                       mandate=mandate(), workdir="示例目录", created_at=TS, updated_at=TS,
                       steps=[{"step_id": "exec-1", "kind": "exec", "run_id": "exec-id"},
                              {"step_id": "gate-1", "kind": "gate", "decision_id": "gate"}],
                       threads=["manual:任务"], inputs=[{"trigger_id": "event", "at": TS, "human": True}]),
        r.Decision: dict(decision_id="decision", kind="accept", policy_version="policy:router@1",
                         created_at=TS, thread="manual:任务", trigger_ids=["event"], ticket_id="ticket",
                         reason=[{"code": "manual", "values": {"why": "用户要求"}, "trigger_id": "event"}]),
        r.Effect: dict(kind="launch", key="ticket", payload={"nested": [1, None]}, seq=1, due_ms=100, since=TS),
        r.OutboxMessage: dict(message_id="message", purpose="notify", text="完成", created_at=TS),
        r.AttentionFeedback: dict(message_id="message", verdict="necessary", actor="用户", ts=TS),
        r.ExecutorRun: dict(run_id="exec-id", agent="codex", workdir="示例目录", policy=policy(),
                            started_at=TS, token_hash=HASH, usage={"input_tokens": 12}),
    }
    return cases[cls]


RECORDS = (r.Trigger, r.Disposition, r.Step, r.Ticket, r.Decision, r.Effect,
           r.OutboxMessage, r.AttentionFeedback, r.ExecutorRun)


@pytest.mark.parametrize("cls", RECORDS)
def test_round_trip_and_missing_required_keys(cls):
    data = record_data(cls)
    record = cls.from_dict(data)
    encoded = json.dumps(record.to_dict(), ensure_ascii=False, allow_nan=False)
    assert cls.from_dict(json.loads(encoded)) == record
    assert cls.from_dict({**data, "future_field": True}) == record
    for item in fields(cls):
        if item.default is MISSING and item.default_factory is MISSING:
            missing = deepcopy(data)
            missing.pop(item.name)
            with pytest.raises(ValueError, match=item.name):
                cls.from_dict(missing)
    for invalid in (None, [], "record"):
        with pytest.raises(ValueError):
            cls.from_dict(invalid)
    if cls is r.Ticket:
        assert len(record.steps) == 2
        assert all(isinstance(step, r.Step) for step in record.steps)
        assert all(type(step) is dict for step in record.to_dict()["steps"])


@pytest.mark.parametrize("cls", RECORDS)
def test_full_optional_fields_round_trip(cls):
    data = record_data(cls)
    full = {
        r.Trigger: {"human": False},
        r.Disposition: {"state": "decided", "decision_id": "decision", "fanout": ["ticket"], "requeued": True},
        r.Step: {"status": "done", "attempts": 2, "started_at": TS, "ended_at": TS, "error": "说明"},
        r.Ticket: {"state": "ended", "flow": "review", "ended": {"at": TS, "by": "human", "outcome": "stopped", "reason": "停止"}},
        r.Decision: {"kind": "gate", "thread": None, "trigger_ids": [], "step_id": "gate-1",
                     "outcome": "approved", "decided_by": "用户", "decided_at": TS},
        r.Effect: {"generation": 3, "attempts": 2, "error": "错误"},
        r.OutboxMessage: {"purpose": "ask", "decision_id": "gate", "ticket_id": "ticket", "status": "sent", "sent_at": TS},
        r.AttentionFeedback: {"note": "说明", "id": 1},
        r.ExecutorRun: {"state": "ended", "stop_reason": "completed", "ended_at": TS,
                        "ticket_id": "ticket", "step_id": "exec-1", "agent_version": "1",
                        "token_revoked_at": TS, "pid": 0, "exit_code": -1,
                        "session_id": "session", "last_message": "完成", "events_path": "events.jsonl",
                        "artifacts": ["result@1"], "usage": dict.fromkeys(r.USAGE_KEYS, 0)},
    }
    record = cls.from_dict({**data, **full[cls]})
    assert cls.from_dict(json.loads(json.dumps(record.to_dict()))) == record


@pytest.mark.parametrize("cls,field_name", [
    (r.Trigger, "source"), (r.Disposition, "state"), (r.Step, "kind"), (r.Step, "status"),
    (r.Ticket, "kind"), (r.Ticket, "state"), (r.Decision, "kind"), (r.Effect, "kind"),
    (r.OutboxMessage, "purpose"), (r.OutboxMessage, "channel"), (r.OutboxMessage, "status"),
    (r.AttentionFeedback, "verdict"), (r.ExecutorRun, "agent"), (r.ExecutorRun, "state"),
    (r.ExecutorRun, "stop_reason"),
])
def test_invalid_top_level_enums(cls, field_name):
    for value in ("unknown", 1, True, None):
        if field_name == "stop_reason" and value is None:
            continue
        with pytest.raises(ValueError):
            cls.from_dict({**record_data(cls), field_name: value})


def test_identifiers_and_utc_time():
    assert r.key("甲", "乙") == r.key("甲", "乙")
    assert r.key("甲", "乙") != r.key("乙", "甲")
    assert r.key("ab", "c") != r.key("a", "bc")
    assert re.fullmatch(r"[0-9a-f]{32}", r.key("甲", "乙"))
    assert r.key("甲", "乙") == sha256('["甲","乙"]'.encode("utf-8")).hexdigest()[:32]
    assert r.message_id_for("ticket", "notify", "ref") == r.key("message", "ticket", "notify", "ref")
    assert r.message_id_for(None, "ask", "ref") == r.key("message", "", "ask", "ref")
    instant = r.now_ts()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00", instant)
    assert datetime.fromisoformat(instant).utcoffset().total_seconds() == 0
    with pytest.raises(ValueError):
        r.key(1)


@pytest.mark.parametrize("source", r.TRIGGER_SOURCES)
def test_new_trigger_and_thread_prefix(source):
    event = r.new_trigger(source, "native-id", f"{source}:任务", "用户", True, "开始", at=TS)
    assert event.trigger_id == r.key(source, "native-id")
    assert event.at == TS and event.meta == {}
    assert r.new_trigger(source, "another", f"{source}:x", "用户", False, "").at.endswith("+00:00")
    for thread in (f"{source}:", "other:任务", ""):
        with pytest.raises(ValueError, match="thread"):
            r.new_trigger(source, "id", thread, "用户", False, "")


@pytest.mark.parametrize("changes", [
    {"outbound": True}, {"web_search": True}, {"outbound": True, "web_search": True},
])
def test_untrusted_policy_blocks_network(changes):
    with pytest.raises(ValueError, match="读不可信内容的运行不能对外发送或联网搜索"):
        r.check_policy(policy(**changes))
    trusted = policy(untrusted_input=False, **changes)
    assert r.check_policy(trusted) is trusted


@pytest.mark.parametrize("sandbox", r.SANDBOXES)
def test_policy_exact_keys_and_boolean_types(sandbox):
    valid = policy(sandbox=sandbox)
    assert r.check_policy(valid) is valid
    for name in valid:
        missing = valid.copy()
        missing.pop(name)
        with pytest.raises(ValueError):
            r.check_policy(missing)
    with pytest.raises(ValueError):
        r.check_policy({**valid, "extra": False})
    with pytest.raises(ValueError):
        r.check_policy({**valid, "sandbox": "unsafe"})
    for name in ("outbound", "web_search", "untrusted_input"):
        with pytest.raises(ValueError):
            r.check_policy({**valid, name: 0})


@pytest.mark.parametrize("changes,valid", [
    ({"state": "filtered", "filtered_reason": "重复日志"}, True),
    ({"state": "queued"}, True), ({"state": "decided", "decision_id": "d"}, True),
    ({"state": "decided"}, True),
    ({"state": "filtered"}, False), ({"state": "filtered", "filtered_reason": ""}, False),
    ({"filtered_reason": ""}, False), ({"state": "decided", "filtered_reason": ""}, False),
    ({"filtered_reason": "原因"}, False), ({"decision_id": "d"}, False),
    ({"state": "filtered", "filtered_reason": "原因", "decision_id": "d"}, False),
])
def test_disposition_constraints(changes, valid):
    data = {**record_data(r.Disposition), **changes}
    if valid:
        assert r.Disposition.from_dict(data).state == data["state"]
    else:
        with pytest.raises(ValueError):
            r.Disposition.from_dict(data)


@pytest.mark.parametrize("kind,run_id,decision_id,valid", [
    ("exec", "r", None, True), ("exec", None, None, True),
    ("gate", None, "d", True), ("gate", None, None, True),
    ("gate", "r", None, False), ("exec", None, "d", False),
])
def test_step_reference_constraints(kind, run_id, decision_id, valid):
    data = {**record_data(r.Step), "kind": kind, "run_id": run_id, "decision_id": decision_id}
    if valid:
        r.Step.from_dict(data)
    else:
        with pytest.raises(ValueError):
            r.Step.from_dict(data)


@pytest.mark.parametrize("cls,name", [(r.Step, "input_hash"), (r.ExecutorRun, "token_hash")])
def test_optional_hashes(cls, name):
    for value in (HASH, None):
        cls.from_dict({**record_data(cls), name: value})
    for value in (HASH.upper(), "a" * 63, "g" * 64, HASH + "\n", "", 1):
        with pytest.raises(ValueError):
            cls.from_dict({**record_data(cls), name: value})


@pytest.mark.parametrize("value", [
    {}, {"path": "x"}, {"sha256": HASH}, {"path": "x", "sha256": HASH, "extra": 1},
    {"path": 1, "sha256": HASH}, {"path": "x", "sha256": "a"},
    {"path": "x", "sha256": HASH + "\n"},
])
def test_file_reference_structure(value):
    r.Step.from_dict({**record_data(r.Step), "output_ref": {"path": "x", "sha256": HASH}})
    r.Step.from_dict({**record_data(r.Step), "output_ref": None})
    with pytest.raises(ValueError):
        r.Step.from_dict({**record_data(r.Step), "output_ref": value})
    data = record_data(r.Ticket)
    data["mandate"]["task_md"] = value
    with pytest.raises(ValueError):
        r.Ticket.from_dict(data)


@pytest.mark.parametrize("version", ["p@0", "p@01", "p@-1", "@1", "p", "p@1\n", "p\n@1", 1])
def test_policy_version_shape(version):
    r.Decision.from_dict(record_data(r.Decision))
    r.Ticket.from_dict(record_data(r.Ticket))
    with pytest.raises(ValueError):
        r.Decision.from_dict({**record_data(r.Decision), "policy_version": version})
    data = record_data(r.Ticket)
    data["mandate"]["policy_version"] = version
    with pytest.raises(ValueError):
        r.Ticket.from_dict(data)


@pytest.mark.parametrize("section", [None, "basis", "limits", "task_md"])
def test_mandate_required_and_extra_keys(section):
    data = record_data(r.Ticket)
    valid = data["mandate"] if section is None else data["mandate"][section]
    required = list(valid)
    if section is None:
        required.remove("task_md")
    for name in required:
        damaged = deepcopy(data)
        target = damaged["mandate"] if section is None else damaged["mandate"][section]
        target.pop(name)
        with pytest.raises(ValueError):
            r.Ticket.from_dict(damaged)
    damaged = deepcopy(data)
    target = damaged["mandate"] if section is None else damaged["mandate"][section]
    target["extra"] = "多余"
    with pytest.raises(ValueError):
        r.Ticket.from_dict(damaged)
    data["mandate"].pop("task_md")
    r.Ticket.from_dict(data)


@pytest.mark.parametrize("path,value", [
    (("rules",), [1]), (("rules",), "rule"), (("actor",), ""), (("scope",), ""),
    (("actor",), 1), (("scope",), None), (("basis", "source"), False),
    (("basis", "trigger_id"), 1), (("limits", "sandbox_max"), "unsafe"),
    (("limits", "outbound"), 1),
])
def test_mandate_value_types(path, value):
    data = record_data(r.Ticket)
    target = data["mandate"]
    for name in path[:-1]:
        target = target[name]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        r.Ticket.from_dict(data)


@pytest.mark.parametrize("item", [
    {}, {"trigger_id": "e", "at": TS}, {"trigger_id": "e", "at": TS, "human": 1},
    {"trigger_id": 1, "at": TS, "human": False}, {"trigger_id": "e", "at": 1, "human": False},
    {"trigger_id": "e", "at": TS, "human": False, "extra": True},
])
def test_ticket_input_constraints(item):
    r.Ticket.from_dict(record_data(r.Ticket))
    with pytest.raises(ValueError):
        r.Ticket.from_dict({**record_data(r.Ticket), "inputs": [item]})


@pytest.mark.parametrize("by", r.TICKET_END_BY)
@pytest.mark.parametrize("outcome", r.TICKET_OUTCOMES)
def test_ticket_ended_constraints(by, outcome):
    ended = {"at": TS, "by": by, "outcome": outcome, "reason": None}
    for reason in (None, "已完成"):
        ended["reason"] = reason
        r.Ticket.from_dict({**record_data(r.Ticket), "state": "ended", "ended": ended})
    with pytest.raises(ValueError):
        r.Ticket.from_dict({**record_data(r.Ticket), "ended": ended})
    with pytest.raises(ValueError):
        r.Ticket.from_dict({**record_data(r.Ticket), "state": "ended"})


@pytest.mark.parametrize("changes", [
    {"by": "unknown"}, {"outcome": "unknown"}, {"at": 1}, {"reason": 1}, {"extra": True},
])
def test_ticket_ended_structure(changes):
    ended = {"at": TS, "by": "human", "outcome": "completed", "reason": None}
    with pytest.raises(ValueError):
        r.Ticket.from_dict({**record_data(r.Ticket), "state": "ended", "ended": {**ended, **changes}})
    for name in ended:
        missing = ended.copy()
        missing.pop(name)
        with pytest.raises(ValueError):
            r.Ticket.from_dict({**record_data(r.Ticket), "state": "ended", "ended": missing})


def gate_data() -> dict:
    return {**record_data(r.Decision), "kind": "gate", "thread": None, "trigger_ids": [], "step_id": "s"}


@pytest.mark.parametrize("changes", [
    {"thread": "manual:x"}, {"trigger_ids": ["e"]}, {"ticket_id": None}, {"ticket_id": ""},
    {"step_id": None}, {"step_id": ""}, {"outcome": "approved"}, {"decided_by": "用户"},
    {"decided_at": TS}, {"outcome": "approved", "decided_by": "用户"},
    {"outcome": "approved", "decided_at": TS}, {"decided_by": "用户", "decided_at": TS},
    {"outcome": "unknown", "decided_by": "用户", "decided_at": TS},
])
def test_gate_constraints(changes):
    r.Decision.from_dict(gate_data())
    for outcome in r.GATE_OUTCOMES:
        r.Decision.from_dict({**gate_data(), "outcome": outcome, "decided_by": "用户", "decided_at": TS})
    with pytest.raises(ValueError):
        r.Decision.from_dict({**gate_data(), **changes})


@pytest.mark.parametrize("kind", ("accept", "ignore", "stop"))
def test_routing_decision_constraints(kind):
    data = {**record_data(r.Decision), "kind": kind}
    r.Decision.from_dict(data)
    for changes in ({"thread": None}, {"thread": ""}, {"trigger_ids": []}, {"step_id": "s"},
                    {"outcome": "approved"}, {"decided_by": "用户"}, {"decided_at": TS}):
        with pytest.raises(ValueError):
            r.Decision.from_dict({**data, **changes})
    if kind == "ignore":
        r.Decision.from_dict({**data, "ticket_id": None})
    else:
        for value in (None, ""):
            with pytest.raises(ValueError):
                r.Decision.from_dict({**data, "ticket_id": value})


@pytest.mark.parametrize("reason", [
    {}, {"code": 1}, {"code": "x", "extra": True}, {"code": "x", "values": {"x": 1}},
    {"code": "x", "values": []}, {"code": "x", "trigger_id": 1},
])
def test_decision_reason_structure(reason):
    for valid in ([], [{"code": "x"}], [{"code": "x", "values": {}, "trigger_id": "e"}]):
        r.Decision.from_dict({**record_data(r.Decision), "reason": valid})
    with pytest.raises(ValueError):
        r.Decision.from_dict({**record_data(r.Decision), "reason": [reason]})


@pytest.mark.parametrize("changes,valid", [
    ({"purpose": "ask", "decision_id": "d"}, True), ({"purpose": "ask"}, False),
    ({"purpose": "ask", "decision_id": ""}, False), ({"text": ""}, False),
    ({"status": "sent", "sent_at": TS}, True), ({"status": "sent"}, False),
    ({"sent_at": ""}, False), ({"status": "sent", "sent_at": ""}, False),
    ({"sent_at": TS}, False), ({"status": "dropped", "dropped_reason": "冗余"}, True),
    ({"status": "dropped"}, False), ({"dropped_reason": "冗余"}, False),
    ({"dropped_reason": ""}, False), ({"status": "dropped", "dropped_reason": ""}, False),
    ({"status": "sent", "sent_at": TS, "dropped_reason": ""}, False),
    ({"status": "dropped", "dropped_reason": "冗余", "sent_at": ""}, False),
    ({"status": "sent", "sent_at": TS, "dropped_reason": "冗余"}, False),
    ({"status": "dropped", "dropped_reason": "冗余", "sent_at": TS}, False),
])
def test_message_constraints(changes, valid):
    data = {**record_data(r.OutboxMessage), **changes}
    if valid:
        r.OutboxMessage.from_dict(data)
    else:
        with pytest.raises(ValueError):
            r.OutboxMessage.from_dict(data)


def test_message_positional_fields_and_default_channel():
    item = r.OutboxMessage("message", "notify", "完成", TS)
    assert item == r.OutboxMessage.from_dict(record_data(r.OutboxMessage))
    assert item.channel == "inbox"
    assert r.OutboxMessage("message", "notify", "完成", TS, "inbox") == item
    assert [item.name for item in fields(r.OutboxMessage)] == [
        "message_id", "purpose", "text", "created_at", "channel", "status", "ticket_id",
        "decision_id", "sent_at", "dropped_reason",
    ]


@pytest.mark.parametrize("cls,name", [
    (r.Step, "attempts"), (r.Effect, "seq"), (r.Effect, "due_ms"),
    (r.Effect, "generation"), (r.Effect, "attempts"), (r.ExecutorRun, "pid"),
])
def test_nonnegative_integer_fields(cls, name):
    for value in (0, 1):
        cls.from_dict({**record_data(cls), name: value})
    for value in (-1, True, False, 1.0, "1"):
        with pytest.raises(ValueError):
            cls.from_dict({**record_data(cls), name: value})


@pytest.mark.parametrize("cls,name", [(r.AttentionFeedback, "id"), (r.ExecutorRun, "exit_code")])
def test_optional_integers(cls, name):
    for value in (None, -1, 0, 1):
        cls.from_dict({**record_data(cls), name: value})
    for value in (True, 1.0, "1"):
        with pytest.raises(ValueError):
            cls.from_dict({**record_data(cls), name: value})


@pytest.mark.parametrize("changes", [
    {"state": "ended"}, {"state": "ended", "stop_reason": "failed"},
    {"state": "ended", "ended_at": TS}, {"stop_reason": "failed"}, {"ended_at": TS},
    {"stop_reason": "failed", "ended_at": TS},
    {"ended_at": ""}, {"state": "ended", "stop_reason": "failed", "ended_at": ""},
])
def test_executor_ended_constraints(changes):
    r.ExecutorRun.from_dict(record_data(r.ExecutorRun))
    for reason in r.STOP_REASONS:
        r.ExecutorRun.from_dict({**record_data(r.ExecutorRun), "state": "ended", "stop_reason": reason, "ended_at": TS})
    with pytest.raises(ValueError):
        r.ExecutorRun.from_dict({**record_data(r.ExecutorRun), **changes})


@pytest.mark.parametrize("usage", [{"unknown": 1}, {"input_tokens": -1}, {"output_tokens": True},
                                    {"input_tokens": 1.5}, {"input_tokens": None}, []])
def test_usage_keys_and_values(usage):
    for valid in (None, {}, dict.fromkeys(r.USAGE_KEYS, 0), {"output_tokens": 8}):
        assert r.ExecutorRun.from_dict({**record_data(r.ExecutorRun), "usage": valid}).usage == valid
    with pytest.raises(ValueError):
        r.ExecutorRun.from_dict({**record_data(r.ExecutorRun), "usage": usage})


@pytest.mark.parametrize("cls,name", [(r.Trigger, "human"), (r.Disposition, "requeued")])
def test_boolean_fields(cls, name):
    for value in (True, False):
        cls.from_dict({**record_data(cls), name: value})
    for value in (0, 1, "true", None):
        with pytest.raises(ValueError):
            cls.from_dict({**record_data(cls), name: value})


@pytest.mark.parametrize("cls,name", [(r.Trigger, "meta"), (r.Effect, "payload")])
@pytest.mark.parametrize("invalid", [{1: "x"}, {"x": (1, 2)}, {"x": float("nan")},
                                      {"x": float("inf")}, {"x": {1}}, []])
def test_json_dictionary_fields(cls, name, invalid):
    with pytest.raises(ValueError):
        cls.from_dict({**record_data(cls), name: invalid})


@pytest.mark.parametrize("cls,name", [
    (r.Disposition, "fanout"), (r.Ticket, "threads"), (r.Decision, "trigger_ids"), (r.ExecutorRun, "artifacts"),
])
def test_string_lists(cls, name):
    for invalid in ("x", [1], ("x",), [None]):
        with pytest.raises(ValueError):
            cls.from_dict({**record_data(cls), name: invalid})


@pytest.mark.parametrize("cls,name", [
    (r.Ticket, "steps"), (r.Ticket, "inputs"), (r.Decision, "reason"),
])
def test_structured_lists(cls, name):
    for invalid in ("x", {}, [None], ()):
        with pytest.raises(ValueError):
            cls.from_dict({**record_data(cls), name: invalid})


@pytest.mark.parametrize("cls", RECORDS)
def test_all_string_fields_reject_wrong_types(cls):
    record = cls.from_dict(record_data(cls))
    for item in fields(cls):
        if item.type in ("str", "str | None"):
            with pytest.raises(ValueError):
                cls.from_dict({**record.to_dict(), item.name: 42})


def test_mutable_defaults_are_independent():
    first = r.Disposition("a", "queued", TS)
    second = r.Disposition("b", "queued", TS)
    first.fanout.append("ticket")
    assert second.fanout == []
    event = r.new_trigger("manual", "a", "manual:x", "用户", True, "")
    another = r.new_trigger("manual", "b", "manual:x", "用户", True, "")
    event.meta["x"] = 1
    assert another.meta == {}
