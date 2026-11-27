"""临时库验证路由、批次、扇出、停止、授权、解释与重做安全。"""
import json
import threading
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from router import flows, state
from router.config import load_config
from router.engine import evaluate_thread, intake, run_pass, why
from router.records import key, new_trigger
from router.rules import check_rules
from router.sources import manual_trigger, scan_task_dir

RULES_FILE = Path(__file__).resolve().parents[2] / "router" / "rules_v0.json"
AT = "2026-11-23T00:00:00.000+00:00"
LATER = "2026-11-23T00:00:01.000+00:00"


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "state.db"
    state.connect_router_state(path).close()
    with closing(state.open_router_state(path)) as connection:
        yield connection


@pytest.fixture
def approved(conn):
    content = RULES_FILE.read_text(encoding="utf-8")
    state.add_artifact_version(conn, "router-rules", "workflow_config", content, at=AT)
    state.approve_artifact(conn, "router-rules", 1, "用户", "确认", at=AT)
    return check_rules(content)


def log_event(native, at=AT):
    return new_trigger("server_log", native, "server_log:node:/log", "server:node", False,
                       "TEST_EXIT=0", {"node": "node", "path": "/log", "name": "TEST", "exit_code": 0}, at=at)


def evaluate(conn, triggers, rules, tmp_path, at=AT):
    return evaluate_thread(conn, triggers[0].thread, rules, "router-rules@1", tmp_path / "router", at=at)


def end_ticket(conn, ticket_id):
    ticket = state.get_ticket(conn, ticket_id)
    ticket.state = "ended"
    ticket.ended = {"at": LATER, "by": "human", "outcome": "stopped", "reason": "测试结束"}
    state.save_ticket(conn, ticket, at=LATER)


def test_log_ticket_fanout_and_new_after_end(conn, approved, tmp_path):
    first = log_event("one")
    assert intake(conn, first, at=AT) == "stored"
    decision = evaluate(conn, [first], approved, tmp_path)
    ticket = state.get_ticket(conn, decision.ticket_id)
    assert ticket.kind == "small" and ticket.flow == "log_summary"
    assert [(step.step_id, step.kind, step.status) for step in ticket.steps] == [
        ("summarize", "exec", "pending"), ("approve", "gate", "pending"), ("append", "exec", "pending")]
    assert ticket.threads == [first.thread]
    assert ticket.inputs == [{"trigger_id": first.trigger_id, "at": AT, "human": False}]
    mandate = ticket.mandate
    assert mandate == {"policy_version": "router-rules@1", "rules": ["server_task_end"],
                       "actor": "server:node", "scope": approved["rules"][0]["ticket"]["scope"].format(path="/log"),
                       "basis": {"source": "server_log", "trigger_id": first.trigger_id},
                       "limits": {"sandbox_max": "workspace-write", "outbound": False}}
    assert Path(ticket.workdir).is_dir()
    assert f"开成了工单 {ticket.ticket_id[:8]}（规则 server_task_end，router-rules@1）" == why(conn, first.trigger_id)
    second = log_event("two", LATER)
    intake(conn, second, at=LATER)
    assert intake(conn, second, at=LATER) == "duplicate"
    forwarded = evaluate(conn, [second], approved, tmp_path, LATER)
    assert forwarded.kind == "ignore" and forwarded.ticket_id == ticket.ticket_id
    assert forwarded.reason == [{"trigger_id": second.trigger_id, "code": "forwarded",
                                 "values": {"ticket": ticket.ticket_id}}]
    assert state.get_disposition(conn, second.trigger_id).fanout == [ticket.ticket_id]
    updated = state.get_ticket(conn, ticket.ticket_id)
    assert len(updated.inputs) == 2 and updated.mandate == mandate
    assert "这个线程上已经有它在跟进" in why(conn, second.trigger_id)
    end_ticket(conn, ticket.ticket_id)
    third = log_event("three", LATER)
    intake(conn, third)
    next_decision = evaluate(conn, [third], approved, tmp_path, LATER)
    assert next_decision.kind == "accept" and next_decision.ticket_id != ticket.ticket_id


def test_two_events_one_batch_and_redo(conn, approved, tmp_path):
    events = [log_event("one"), log_event("two", LATER)]
    for trigger in events:
        intake(conn, trigger)
    decision = evaluate(conn, events, approved, tmp_path)
    assert decision.decision_id == key("decision", events[0].thread, *[event.trigger_id for event in events])
    assert decision.ticket_id == key("ticket", decision.decision_id)
    assert [item["code"] for item in decision.reason] == ["ruleMatched", "batchedInto"]
    assert len(state.get_ticket(conn, decision.ticket_id).inputs) == 2
    assert "和同一批的事件一起" in why(conn, events[1].trigger_id)
    assert evaluate(conn, events, approved, tmp_path, LATER) is None
    assert len(state.open_tickets(conn)) == 1
    assert {state.get_disposition(conn, event.trigger_id).decision_id for event in events} == {decision.decision_id}
    assert not state.queued_by_thread(conn)


def test_task_tracking_completion_and_ignore(conn, approved, tmp_path):
    task = tmp_path / "existing-task"
    task.mkdir()
    (task / "TASK.md").write_text("# 目标", encoding="utf-8")
    status = task / "STATUS.md"
    status.write_text("## 1. 当前\n进行中\n", encoding="utf-8")
    first = replace(scan_task_dir(conn, task)[0], at=AT)
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in task.iterdir()}
    intake(conn, first)
    decision = evaluate(conn, [first], approved, tmp_path)
    ticket = state.get_ticket(conn, decision.ticket_id)
    assert ticket.kind == "task" and ticket.workdir == str(task.resolve()) and ticket.steps == []
    assert ticket.mandate["task_md"] == {"path": str(task / "TASK.md"),
                                        "sha256": sha256((task / "TASK.md").read_bytes()).hexdigest()}
    assert before == {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in task.iterdir()}
    status.write_text("## 1. 当前\n新进度\n", encoding="utf-8")
    second = replace(scan_task_dir(conn, task)[0], at=LATER)
    intake(conn, second)
    assert evaluate(conn, [second], approved, tmp_path).reason[0]["code"] == "forwarded"
    status.write_text("## 1. 当前\n**阶段 0+1 已收尾**\n", encoding="utf-8")
    done = replace(scan_task_dir(conn, task)[0], at="2026-11-23T00:00:02.000+00:00")
    intake(conn, done)
    ended = state.get_ticket(conn, ticket.ticket_id)
    assert ended.state == "ended" and ended.ended["outcome"] == "completed" and ended.ended["by"] == "router"
    assert evaluate(conn, [done], approved, tmp_path).reason[0]["code"] == "forwarded"
    status.write_text("## 1. 当前\n已归档\n", encoding="utf-8")
    after = scan_task_dir(conn, task)[0]
    intake(conn, after)
    ignored = evaluate(conn, [after], approved, tmp_path)
    assert ignored.kind == "ignore" and ignored.reason[0]["code"] == "ruleIgnored"
    assert ignored.reason[0]["values"] == {"rule": "task_dir_changed"}
    assert why(conn, after.trigger_id) == "规则 task_dir_changed 要求忽略这类事件（router-rules@1）"


def test_mixed_fanout_and_unforwarded_batch(conn, approved, tmp_path):
    old = log_event("old")
    intake(conn, old)
    first = evaluate(conn, [old], approved, tmp_path)
    forwarded = log_event("forwarded")
    intake(conn, forwarded)
    end_ticket(conn, first.ticket_id)
    fresh = log_event("fresh", LATER)
    intake(conn, fresh)
    decision = evaluate(conn, [forwarded, fresh], approved, tmp_path)
    assert [reason["code"] for reason in decision.reason] == ["forwarded", "ruleMatched"]
    assert decision.reason[0]["values"]["ticket"] == first.ticket_id
    assert state.get_ticket(conn, decision.ticket_id).inputs == [
        {"trigger_id": fresh.trigger_id, "at": fresh.at, "human": False}]


def test_manual_and_new_task_draft(conn, approved, tmp_path):
    normal = manual_trigger("请检查")
    intake(conn, normal)
    normal_decision = evaluate(conn, [normal], approved, tmp_path)
    assert state.get_ticket(conn, normal_decision.ticket_id).kind == "small"
    new_task = manual_trigger("我的要求", new_task="新任务")
    intake(conn, new_task)
    decision = evaluate(conn, [new_task], approved, tmp_path)
    ticket = state.get_ticket(conn, decision.ticket_id)
    assert ticket.kind == "task" and ticket.flow is None
    assert Path(ticket.workdir) == tmp_path / "router/tasks" / ticket.ticket_id[:8]
    path = Path(ticket.workdir) / "TASK.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# 新任务\n") and "我的要求" in text and new_task.trigger_id in text
    assert len([line for line in text.splitlines() if line.startswith("## ")]) == 11
    assert "## 11. 开放问题" in text and text.count("（待填）") == 11
    assert ticket.mandate["task_md"]["sha256"] == sha256(path.read_bytes()).hexdigest()
    followup = manual_trigger("进度", thread=new_task.thread[len("manual:"):])
    intake(conn, followup)
    assert evaluate(conn, [followup], approved, tmp_path).reason[0]["code"] == "forwarded"


def test_stop_known_unknown_ended_and_ambiguous(conn, approved, tmp_path):
    trigger = manual_trigger("做事")
    intake(conn, trigger)
    first = evaluate(conn, [trigger], approved, tmp_path)
    stop = manual_trigger("停止", stop=first.ticket_id[:8])
    intake(conn, stop)
    decision = evaluate(conn, [stop], approved, tmp_path)
    assert decision.kind == "stop" and decision.ticket_id == first.ticket_id
    ticket = state.get_ticket(conn, first.ticket_id)
    assert ticket.ended == {"at": AT, "by": "human", "outcome": "stopped", "reason": "你要求停止"}
    assert why(conn, stop.trigger_id) == f"停掉了工单 {first.ticket_id[:8]}（你要求停止）"
    assert evaluate(conn, [stop], approved, tmp_path) is None
    for target in (first.ticket_id, "missing"):
        request = manual_trigger("停", stop=target)
        intake(conn, request)
        ignored = evaluate(conn, [request], approved, tmp_path)
        assert ignored.kind == "ignore" and ignored.reason[0]["code"] == "stopUnknown"
        assert "不存在、不唯一或已经结束" in why(conn, request.trigger_id)
    # 人工构造共享前缀的合法工单，只验证停止解析，不依赖哈希碰撞。
    for suffix in ("one", "two"):
        state.insert_ticket(conn, replace(ticket, ticket_id=f"shared-{suffix}", state="open", ended=None))
    request = manual_trigger("停", stop="shared-")
    intake(conn, request)
    assert evaluate(conn, [request], approved, tmp_path).reason[0]["code"] == "stopUnknown"


def test_forwarded_stop_is_classified_before_stop(conn, approved, tmp_path):
    first = manual_trigger("做事", thread="same")
    intake(conn, first)
    decision = evaluate(conn, [first], approved, tmp_path)
    request = manual_trigger("停", thread="same", stop=decision.ticket_id)
    intake(conn, request)
    forwarded = evaluate(conn, [request], approved, tmp_path)
    assert forwarded.kind == "ignore" and forwarded.reason[0]["code"] == "forwarded"
    assert state.get_ticket(conn, decision.ticket_id).state == "open"


def test_one_event_fans_out_to_every_open_subscriber(conn, approved, tmp_path):
    first = log_event("one")
    intake(conn, first)
    accepted = evaluate(conn, [first], approved, tmp_path)
    original = state.get_ticket(conn, accepted.ticket_id)
    second = replace(original, ticket_id="second-subscriber")
    ended = replace(original, ticket_id="ended-subscriber", state="ended",
                    ended={"at": AT, "by": "human", "outcome": "stopped", "reason": "已停"})
    state.insert_ticket(conn, second)
    state.insert_ticket(conn, ended)
    event = log_event("two", LATER)
    intake(conn, event)
    disposition = state.get_disposition(conn, event.trigger_id)
    assert set(disposition.fanout) == {original.ticket_id, second.ticket_id}
    assert len(state.get_ticket(conn, original.ticket_id).inputs) == 2
    assert len(state.get_ticket(conn, second.ticket_id).inputs) == 2
    assert len(state.get_ticket(conn, ended.ticket_id).inputs) == 1
    decision = evaluate(conn, [event], approved, tmp_path)
    assert decision.ticket_id == disposition.fanout[0]
    text = why(conn, event.trigger_id)
    assert original.ticket_id[:8] in text and second.ticket_id[:8] in text


def test_stop_takes_priority_over_accept_in_same_batch(conn, approved, tmp_path):
    first = manual_trigger("原工单")
    intake(conn, first)
    accepted = evaluate(conn, [first], approved, tmp_path)
    request = manual_trigger("停", thread="stop-batch", stop=accepted.ticket_id)
    extra = manual_trigger("同批请求", thread="stop-batch")
    intake(conn, request)
    intake(conn, extra)
    decision = evaluate(conn, [request, extra], approved, tmp_path)
    assert decision.kind == "stop" and not state.open_tickets(conn)
    assert state.get_disposition(conn, extra.trigger_id).state == "decided"


def test_no_approved_rules_then_approval(conn, tmp_path):
    config = load_config(tmp_path / "missing.json")
    config["state_dir"] = str(tmp_path / "router")
    trigger = manual_trigger("待批准")
    intake(conn, trigger)
    first = run_pass(conn, config, 1000, {"server_log": None, "task_status": None})
    assert first["rules"] is None and first["message"] == "还没有批准的规则"
    assert first["scanned"] == ["server_log", "task_status"]
    assert state.get_disposition(conn, trigger.trigger_id).state == "queued"
    assert "还没有批准的规则" in why(conn, trigger.trigger_id)
    state.add_artifact_version(conn, "router-rules", "workflow_config", RULES_FILE.read_text(encoding="utf-8"))
    state.approve_artifact(conn, "router-rules", 1, "用户", "确认")
    second = run_pass(conn, config, 1001, first["last_scan"])
    assert second["scanned"] == [] and second["rules"] == "router-rules@1"
    assert second["decisions"]["accept"] == 1


def test_bad_template_one_thread_does_not_block_others(conn, tmp_path, capsys):
    rules = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    rules["rules"][0]["ticket"]["title"] = "{missing}"
    state.add_artifact_version(conn, "router-rules", "workflow_config", json.dumps(rules))
    state.approve_artifact(conn, "router-rules", 1, "用户", "测试")
    broken, good = log_event("broken"), manual_trigger("正常")
    intake(conn, broken)
    intake(conn, good)
    config = load_config(tmp_path / "missing.json")
    config["state_dir"] = str(tmp_path / "router")
    result = run_pass(conn, config, 1000, {})
    assert result["errors"][0]["thread"] == broken.thread
    assert result["decisions"]["accept"] == 1
    assert state.get_disposition(conn, broken.trigger_id).state == "queued"
    assert "评估失败" in capsys.readouterr().err
    assert why(conn, broken.trigger_id) == "还在排队，下一遍评估时处理"


def test_no_match_and_filtered_explanation(conn, tmp_path):
    trigger = manual_trigger("没人匹配")
    intake(conn, trigger)
    evaluate(conn, [trigger], {"rules": []}, tmp_path)
    assert why(conn, trigger.trigger_id) == "没有规则匹配这条事件（router-rules@1），所以没理它"
    filtered = manual_trigger("范围外")
    state.receive_trigger(conn, filtered, filtered_reason="不在来源清单")
    assert why(conn, filtered.trigger_id) == "来源范围外，没进评估：不在来源清单"


def test_scan_intervals_and_duplicate_counts(conn, approved, tmp_path):
    log = tmp_path / "log"
    log.write_bytes(b"TEST_EXIT=0\n")
    config = load_config(tmp_path / "missing.json")
    config["state_dir"] = str(tmp_path / "router")
    config["server_log"]["files"] = [{"node": "n", "path": str(log), "ssh": None}]
    original = {"server_log": None, "task_status": None}
    first = run_pass(conn, config, 1000, original)
    assert first["triggers"] == {"stored": 1, "duplicate": 0, "filtered": 0}
    assert original == {"server_log": None, "task_status": None}
    second = run_pass(conn, config, 1299, first["last_scan"])
    assert second["scanned"] == [] and second["triggers"]["stored"] == 0
    third = run_pass(conn, config, 1300, second["last_scan"])
    assert third["triggers"]["duplicate"] == 1 and sum(third["decisions"].values()) == 0


def test_why_prefix_full_id_priority_missing_and_ambiguous(conn, tmp_path):
    trigger = manual_trigger("查询")
    intake(conn, trigger)
    assert why(conn, trigger.trigger_id[:8]) == why(conn, trigger.trigger_id)
    other = replace(trigger, trigger_id=trigger.trigger_id + "a")
    intake(conn, other)
    assert why(conn, trigger.trigger_id) == "还在排队，下一遍评估时处理；还没有批准的规则"
    with pytest.raises(ValueError, match="没有这条事件"):
        why(conn, "not-an-id")
    with pytest.raises(ValueError, match="不唯一") as caught:
        why(conn, trigger.trigger_id[:8])
    assert trigger.trigger_id in str(caught.value) and other.trigger_id in str(caught.value)


def test_attach_fanout_deduplicates_subscriptions(conn, approved, tmp_path):
    first = log_event("first")
    intake(conn, first)
    accepted = evaluate(conn, [first], approved, tmp_path)
    attached = manual_trigger("进度", ticket=accepted.ticket_id)
    intake(conn, attached)
    decision = evaluate(conn, [attached], approved, tmp_path)
    assert attached.thread != first.thread and decision.kind == "ignore"
    assert decision.reason[0]["code"] == "forwarded"
    assert "显式挂靠" in why(conn, attached.trigger_id)
    both = replace(log_event("both"), meta={"ticket": accepted.ticket_id})
    intake(conn, both)
    assert state.get_disposition(conn, both.trigger_id).fanout == [accepted.ticket_id]
    ticket = state.get_ticket(conn, accepted.ticket_id)
    assert [item["trigger_id"] for item in ticket.inputs].count(both.trigger_id) == 1


def test_builtin_stop_without_approved_rules_leaves_other_events_queued(conn, tmp_path):
    trigger = manual_trigger("原工单")
    intake(conn, trigger)
    rules = check_rules(RULES_FILE.read_text(encoding="utf-8"))
    accepted = evaluate(conn, [trigger], rules, tmp_path)
    request = manual_trigger("停", stop=accepted.ticket_id[:8])
    ordinary = manual_trigger("待批准的事件")
    intake(conn, request)
    intake(conn, ordinary)
    config = load_config(tmp_path / "missing.json")
    config["state_dir"] = str(tmp_path / "router")
    result = run_pass(conn, config, 1000, {})
    assert result["rules"] is None and result["decisions"] == {"accept": 0, "ignore": 0, "stop": 1}
    disposition = state.get_disposition(conn, request.trigger_id)
    assert state.get_decision(conn, disposition.decision_id).policy_version == "router-builtin@1"
    assert state.get_ticket(conn, accepted.ticket_id).ended["outcome"] == "stopped"
    assert state.get_disposition(conn, ordinary.trigger_id).state == "queued"
    # 纯停止批次的条件也在写锁内复核，混有普通事件的线程不能被消费。
    mixed_stop = manual_trigger("停", thread="mixed", stop="unknown")
    mixed_ordinary = manual_trigger("普通", thread="mixed")
    intake(conn, mixed_stop)
    intake(conn, mixed_ordinary)
    run_pass(conn, config, 1001, result["last_scan"])
    assert state.get_disposition(conn, mixed_stop.trigger_id).state == "queued"
    assert state.get_disposition(conn, mixed_ordinary.trigger_id).state == "queued"


def test_first_seen_completed_task_is_ignored(conn, approved, tmp_path):
    (tmp_path / "TASK.md").write_text("# 任务", encoding="utf-8")
    (tmp_path / "STATUS.md").write_text("## 1. 状态\n任务已完成\n", encoding="utf-8")
    trigger = scan_task_dir(conn, tmp_path)[0]
    intake(conn, trigger)
    decision = evaluate(conn, [trigger], approved, tmp_path)
    assert decision.kind == "ignore" and not state.all_tickets(conn)
    assert decision.reason[0]["values"] == {"rule": "task_dir_done"}


def test_read_only_queries_order_and_preserve_transaction_state(conn, approved, tmp_path):
    first = replace(manual_trigger("一", thread="queries"), trigger_id="a" * 32, at=AT)
    second = replace(manual_trigger("二", thread="queries"), trigger_id="b" * 32, at=LATER)
    third = replace(manual_trigger("三", thread="queries"), trigger_id="c" * 32, at=LATER)
    for event in (third, first, second):
        intake(conn, event)
    assert not conn.in_transaction
    assert state.find_trigger_ids(conn, "a") == [first.trigger_id]
    assert state.find_trigger_ids(conn, "%") == []
    assert state.latest_trigger_on_thread(conn, first.thread).trigger_id == third.trigger_id
    assert state.latest_trigger_on_thread(conn, "manual:absent") is None
    assert state.queued_on_thread(conn, first.thread) == [first, second, third]
    assert not conn.in_transaction
    decision = evaluate(conn, [first], approved, tmp_path)
    ticket = state.get_ticket(conn, decision.ticket_id)
    end_ticket(conn, ticket.ticket_id)
    other = replace(ticket, ticket_id="0" * 32, state="open", ended=None)
    state.insert_ticket(conn, other)
    assert [item.ticket_id for item in state.all_tickets(conn)] == [other.ticket_id, ticket.ticket_id]
    assert state.queued_on_thread(conn, first.thread) == []
    assert not conn.in_transaction


def test_event_arriving_after_thread_snapshot_is_in_same_batch(conn, approved, tmp_path, monkeypatch):
    first, second = log_event("first"), log_event("second", LATER)
    intake(conn, first)
    config = load_config(tmp_path / "missing.json")
    config["state_dir"] = str(tmp_path / "router")
    with closing(state.open_router_state(tmp_path / "state.db")) as other:
        snapshot = _AfterThreadSnapshot(state.queued_by_thread, other, second)
        monkeypatch.setattr("router.engine.state.queued_by_thread", snapshot)
        result = run_pass(conn, config, 1000, {})
    assert result["decisions"]["accept"] == 1
    tickets = state.all_tickets(conn)
    assert len(tickets) == 1
    assert {item["trigger_id"] for item in tickets[0].inputs} == {first.trigger_id, second.trigger_id}
    assert state.get_disposition(conn, first.trigger_id).decision_id == state.get_disposition(conn, second.trigger_id).decision_id


def test_event_arriving_during_locked_read_waits_then_fans_out(conn, approved, tmp_path, monkeypatch):
    first, second = log_event("first"), log_event("second", LATER)
    intake(conn, first)
    worker = _IntakeWorker(tmp_path / "state.db", second)
    reader = _DuringBatchRead(state.queued_on_thread, worker)
    with monkeypatch.context() as patch:
        patch.setattr("router.engine.state.queued_on_thread", reader)
        try:
            decision = evaluate(conn, [first], approved, tmp_path)
        finally:
            if worker.ident is not None:
                worker.join(5)
    assert not worker.is_alive() and not worker.errors
    assert state.get_disposition(conn, second.trigger_id).fanout == [decision.ticket_id]
    assert evaluate(conn, [second], approved, tmp_path).kind == "ignore"
    tickets = state.all_tickets(conn)
    assert len(tickets) == 1
    assert {item["trigger_id"] for item in tickets[0].inputs} == {first.trigger_id, second.trigger_id}


def test_partial_temporary_draft_does_not_block_creation(conn, approved, tmp_path):
    trigger = replace(manual_trigger("要求", new_task="任务"), at=AT)
    intake(conn, trigger)
    ticket_id = key("ticket", key("decision", trigger.thread, trigger.trigger_id))
    workdir = tmp_path / "router/tasks" / ticket_id[:8]
    workdir.mkdir(parents=True)
    partial = workdir / "TASK.md.tmp-crashed"
    partial.write_bytes(b"# partial")
    decision = evaluate(conn, [trigger], approved, tmp_path)
    draft = (workdir / "TASK.md").read_text(encoding="utf-8")
    assert decision.ticket_id == ticket_id and "## 11. 开放问题" in draft
    assert list(workdir.glob("TASK.md.tmp-*")) == [partial]
    assert partial.read_bytes() == b"# partial"


def test_existing_identical_draft_is_reused_across_days(conn, approved, tmp_path):
    trigger = replace(manual_trigger("要求", new_task="任务"), at=AT)
    intake(conn, trigger)
    with pytest.raises(RuntimeError, match="模拟提交前崩溃"):
        with state.atomic(conn):
            decision = evaluate(conn, [trigger], approved, tmp_path)
            path = Path(state.get_ticket(conn, decision.ticket_id).workdir) / "TASK.md"
            original = path.read_bytes()
            raise RuntimeError("模拟提交前崩溃")
    assert not state.all_tickets(conn)
    decision = evaluate(conn, [trigger], approved, tmp_path, at="2026-11-24T00:00:00.000+00:00")
    assert path.read_bytes() == original
    assert "创建日期：2026-11-23" in original.decode("utf-8")
    assert state.get_ticket(conn, decision.ticket_id).mandate["task_md"]["sha256"] == sha256(original).hexdigest()


def test_existing_different_draft_is_preserved_and_events_stay_queued(conn, approved, tmp_path):
    trigger = manual_trigger("要求", new_task="任务")
    intake(conn, trigger)
    ticket_id = key("ticket", key("decision", trigger.thread, trigger.trigger_id))
    workdir = tmp_path / "router/tasks" / ticket_id[:8]
    workdir.mkdir(parents=True)
    path = workdir / "TASK.md"
    path.write_bytes(b"user edited")
    with pytest.raises(ValueError, match="内容不同"):
        evaluate(conn, [trigger], approved, tmp_path)
    assert path.read_bytes() == b"user edited" and not list(workdir.glob("TASK.md.tmp-*"))
    assert not state.all_tickets(conn) and state.get_disposition(conn, trigger.trigger_id).state == "queued"


class _AfterThreadSnapshot:
    def __init__(self, original, other, trigger):
        self.original = original
        self.other = other
        self.trigger = trigger

    def __call__(self, conn):
        snapshot = self.original(conn)
        intake(self.other, self.trigger)
        return snapshot


class _IntakeWorker(threading.Thread):
    def __init__(self, path, trigger):
        super().__init__(daemon=True)
        self.path = path
        self.trigger = trigger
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
                intake(conn, self.trigger)
        except Exception as exc:
            self.errors.append(exc)
        finally:
            self.finished.set()


class _DuringBatchRead:
    def __init__(self, original, worker):
        self.original = original
        self.worker = worker

    def __call__(self, conn, thread):
        batch = self.original(conn, thread)
        assert conn.in_transaction
        self.worker.start()
        assert self.worker.attempted.wait(5)
        assert not self.worker.finished.is_set()
        return batch


class _OneBrokenAdvance:
    def __init__(self, broken_id, original):
        self.broken_id, self.original = broken_id, original

    def __call__(self, conn, ticket, config, now_ms):
        if ticket.ticket_id == self.broken_id:
            with state.atomic(conn):
                ticket.title = "这次改动必须回滚"
                state.save_ticket(conn, ticket)
                raise ValueError("模拟工单推进错误")
        self.original(conn, ticket, config, now_ms)


def test_broken_ticket_does_not_block_other_flow(conn, approved, tmp_path, monkeypatch, capsys):
    log = tmp_path / "good.log"
    log.write_bytes(b"TEST_EXIT=0\n")
    broken = log_event("broken-advance")
    intake(conn, broken)
    decision = evaluate(conn, [broken], approved, tmp_path)
    original = state.get_ticket(conn, decision.ticket_id)
    config = load_config(tmp_path / "missing.json")
    config["state_dir"] = str(tmp_path / "router")
    config["server_log"]["files"] = [{"node": "good", "path": str(log), "ssh": None}]
    monkeypatch.setattr("router.flows.advance", _OneBrokenAdvance(original.ticket_id, flows.advance))
    run_pass(conn, config, 1000, {})
    result = flows.serve_pass(conn, config, None, 1_000_000)
    assert result["errors"] == [{"ticket": original.ticket_id, "message": "模拟工单推进错误"}]
    assert state.get_ticket(conn, original.ticket_id).title == original.title
    healthy = next(ticket for ticket in state.open_tickets(conn) if ticket.ticket_id != original.ticket_id)
    assert healthy.steps[0].input_hash
    assert state.get_effect(conn, "launch", f"{healthy.ticket_id}:summarize") is not None
    assert f"工单 {original.ticket_id[:8]} 推进失败：模拟工单推进错误；下一遍再试" in capsys.readouterr().err
