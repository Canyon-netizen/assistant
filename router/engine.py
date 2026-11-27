"""来源 → 入库扇出 → 按线程评估；流程和副作用只由常驻进程推进。"""
from __future__ import annotations

import os
import sys
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from router import state
from router.records import Decision, Step, Ticket, key, now_ts
from router.rules import check_rules, fill, match_rule
from router.sources import scan_server_log, scan_task_dirs

REASON_TEXT = {
    "ruleMatched": "开成了工单 {ticket}（规则 {rule}，{version}）",
    "batchedInto": "和同一批的事件一起开成了工单 {ticket}",
    "forwarded": "并进了工单 {ticket}：这个线程上已经有它在跟进",
    "attached": "并进了工单 {ticket}：你用 --ticket 显式挂靠了它",
    "ruleIgnored": "规则 {rule} 要求忽略这类事件（{version}）",
    "noRuleMatched": "没有规则匹配这条事件（{version}），所以没理它",
    "stopRequested": "停掉了工单 {ticket}（你要求停止）",
    "stopUnknown": "要停的工单 {ticket} 不存在、不唯一或已经结束",
}
TASK_SECTIONS = ("目标", "背景和已有结论", "完成标准", "设计（已定，照做）", "实验和预登记",
                 "步骤", "资源和预算", "约束", "需要停下来问我的情况", "汇报", "开放问题")


def _input(trigger):
    return {"trigger_id": trigger.trigger_id, "at": trigger.at, "human": trigger.human}


def _end(conn, ticket, by, outcome, reason, at):
    ticket.state = "ended"
    ticket.ended = {"at": at, "by": by, "outcome": outcome, "reason": reason}
    state.save_ticket(conn, ticket, at=at)
    state.close_ticket_pending(conn, ticket.ticket_id, at=at)


def intake(conn, trigger, at=None) -> str:
    """一条事件只存一次；订阅关系按收到时的状态快照扇出。"""
    at = now_ts() if at is None else at
    with state.atomic(conn):
        result = state.receive_trigger(conn, trigger, at=at)
        if result == "duplicate":
            return result
        tickets = state.tickets_on_thread(conn, trigger.thread, include_ended=False)
        if trigger.meta.get("ticket"):
            attached = state.get_ticket(conn, trigger.meta["ticket"])
            if attached is not None and attached.state != "ended":
                tickets.append(attached)
        seen = set()
        for ticket in tickets:
            if ticket.ticket_id in seen:
                continue
            seen.add(ticket.ticket_id)
            state.add_fanout(conn, trigger.trigger_id, [ticket.ticket_id], at=at)
            ticket.inputs.append(_input(trigger))
            if ticket.kind == "task" and trigger.meta.get("status_done") is True:
                _end(conn, ticket, "router", "completed", "STATUS.md 第 1 节写了已完成", at)
            else:
                state.save_ticket(conn, ticket, at=at)
        return result


def _reason(trigger, code, **values):
    return {"trigger_id": trigger.trigger_id, "code": code, "values": values}


def _classify(conn, triggers, rules):
    classified = []
    for trigger in triggers:
        disposition = state.get_disposition(conn, trigger.trigger_id)
        if disposition is None or disposition.state != "queued":
            raise ValueError("这批事件已不全在排队，请重新读取线程队列")
        if disposition.fanout:
            classified.append((trigger, "forwarded", disposition.fanout[0]))
        elif trigger.meta.get("stop"):
            classified.append((trigger, "stop", trigger.meta["stop"]))
        else:
            rule = match_rule(rules, trigger)
            classified.append((trigger, "noRuleMatched" if rule is None else rule["action"], rule))
    return classified


def _task_draft(title, trigger):
    text = (f"# {title}\n\n- 创建日期：{trigger.at[:10]}\n"
            "- 路由器按你的手工事件建的草稿，还没开会话\n"
            f"- 来源事件 id：{trigger.trigger_id}\n\n你的原话：\n\n{trigger.text}\n\n")
    return text + "".join(f"## {index}. {name}\n\n（待填）\n\n"
                          for index, name in enumerate(TASK_SECTIONS, 1))


def _place_draft(path, draft):
    """完整写入同目录临时文件，再用硬链接排他落位；不覆盖用户内容。"""
    temporary = path.with_name(f"{path.name}.tmp-{uuid4().hex}")
    try:
        with temporary.open("xb") as destination:
            destination.write(draft)
            destination.flush()
            os.fsync(destination.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != draft:
                raise ValueError(f"任务草稿已存在且内容不同，请检查 {path}")
    finally:
        temporary.unlink(missing_ok=True)


def _new_ticket(decision_id, thread, classified, trigger, rule, version, state_dir, at):
    spec = rule["ticket"]
    ticket_id = key("ticket", decision_id)
    title = fill(spec["title"], trigger)
    mandate = {"policy_version": version, "rules": [rule["id"]], "actor": trigger.actor,
               "scope": fill(spec["scope"], trigger),
               "basis": {"source": trigger.source, "trigger_id": trigger.trigger_id},
               "limits": {"sandbox_max": spec["sandbox_max"], "outbound": False}}
    draft = None
    if spec["kind"] == "small":
        workdir = Path(state_dir).resolve() / "tickets" / ticket_id
    elif trigger.meta.get("task_dir"):
        workdir = Path(trigger.meta["task_dir"]).resolve()
        path = workdir / "TASK.md"
        mandate["task_md"] = {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}
    else:
        workdir = Path(state_dir).resolve() / "tasks" / ticket_id[:8]
        path = workdir / "TASK.md"
        draft = _task_draft(title, trigger).encode("utf-8")
        mandate["task_md"] = {"path": str(path), "sha256": sha256(draft).hexdigest()}
    steps = [Step("summarize", "exec"), Step("approve", "gate"), Step("append", "exec")]
    ticket = Ticket(ticket_id, title, spec["kind"], decision_id, mandate, str(workdir), at, at,
                    flow=spec["flow"], steps=steps if spec["flow"] == "log_summary" else [],
                    threads=[thread], inputs=[_input(item) for item, kind, _ in classified
                                              if kind != "forwarded"])
    if spec["kind"] == "small" or draft is not None:
        workdir.mkdir(parents=True, exist_ok=True)
    if draft is not None:
        _place_draft(path, draft)
    return ticket


def _stop_decision(conn, classified, at):
    request = next(item for item in classified if item[1] == "stop")
    prefix = request[2]
    if not isinstance(prefix, str) or not prefix:
        return "ignore", None, "stopUnknown", str(prefix)
    tickets = state.open_tickets(conn)
    exact = [ticket for ticket in tickets if ticket.ticket_id == prefix]
    matches = exact or [ticket for ticket in tickets if ticket.ticket_id.startswith(prefix)]
    if len(matches) != 1:
        return "ignore", None, "stopUnknown", prefix
    ticket = matches[0]
    for step in ticket.steps:
        if step.status == "running":
            state.enqueue_effect(conn, "cancel", step.run_id, {})
        if step.status in ("pending", "running"):
            step.status, step.ended_at = "skipped", at
        state.cancel_effect(conn, "launch", f"{ticket.ticket_id}:{step.step_id}")
    _end(conn, ticket, "human", "stopped", "你要求停止", at)
    return "stop", ticket.ticket_id, "stopRequested", ticket.ticket_id


def evaluate_thread(conn, thread, rules, version, state_dir, at=None) -> Decision | None:
    """先占写锁再读取整批事件；空队列或内置策略不能处理的批次不作决定。"""
    at = now_ts() if at is None else at
    with state.atomic(conn):
        triggers = state.queued_on_thread(conn, thread)
        if not triggers:
            return None
        # 无批准规则时只处理纯停止批次；必须在锁内复核，避免漏读新入库事件。
        if version == "router-builtin@1" and not all(trigger.meta.get("stop") for trigger in triggers):
            return None
        trigger_ids = [trigger.trigger_id for trigger in triggers]
        decision_id = key("decision", thread, *trigger_ids)
        existing = state.get_decision(conn, decision_id)
        if existing is not None:
            return existing
        classified = _classify(conn, triggers, rules)
        ticket = None
        ticket_id = None
        reasons = []
        if any(kind == "stop" for _, kind, _ in classified):
            kind, ticket_id, code, target = _stop_decision(conn, classified, at)
            for trigger, category, value in classified:
                reasons.append(_reason(trigger, "forwarded", ticket=value) if category == "forwarded"
                               else _reason(trigger, code, ticket=target))
        elif any(category == "accept" for _, category, _ in classified):
            selected = next(item for item in classified if item[1] == "accept")
            ticket = _new_ticket(decision_id, thread, classified, selected[0], selected[2],
                                 version, state_dir, at)
            kind, ticket_id = "accept", ticket.ticket_id
            for trigger, category, value in classified:
                if category == "forwarded":
                    reasons.append(_reason(trigger, "forwarded", ticket=value))
                elif trigger.trigger_id == selected[0].trigger_id:
                    reasons.append(_reason(trigger, "ruleMatched", rule=selected[2]["id"]))
                else:
                    reasons.append(_reason(trigger, "batchedInto", ticket=ticket_id))
        else:
            kind = "ignore"
            for trigger, category, value in classified:
                if category == "forwarded":
                    reasons.append(_reason(trigger, "forwarded", ticket=value))
                elif category == "ignore":
                    reasons.append(_reason(trigger, "ruleIgnored", rule=value["id"]))
                else:
                    reasons.append(_reason(trigger, "noRuleMatched", version=version))
            if all(category == "forwarded" for _, category, _ in classified):
                ticket_id = classified[0][2]
        decision = Decision(decision_id, kind, version, at, reason=reasons, thread=thread,
                            trigger_ids=trigger_ids, ticket_id=ticket_id)
        state.insert_decision(conn, decision)
        state.mark_decided(conn, trigger_ids, decision_id, at=at)
        if ticket is not None:
            state.insert_ticket(conn, ticket)
        return decision


def run_pass(conn, config, now, last_scan) -> dict:
    """now 和 last_scan 使用 epoch 秒；记录的时间仍由 now_ts 生成 UTC 毫秒字符串。"""
    result = {"scanned": [], "triggers": {"stored": 0, "duplicate": 0, "filtered": 0},
              "decisions": {"accept": 0, "ignore": 0, "stop": 0}, "rules": None,
              "last_scan": dict(last_scan)}
    for source in ("server_log", "task_status"):
        previous = last_scan.get(source)
        if previous is not None and now - previous < config[source]["interval_seconds"]:
            continue
        result["scanned"].append(source)
        if source == "server_log":
            triggers = []
            for spec in config[source]["files"]:
                triggers.extend(scan_server_log(conn, spec))
        else:
            triggers = scan_task_dirs(conn, config)
        for trigger in triggers:
            result["triggers"][intake(conn, trigger)] += 1
        result["last_scan"][source] = now
    approved = state.latest_approved(conn, "router-rules")
    if approved is None:
        result["message"] = "还没有批准的规则"
        rules, version = {"rules": []}, "router-builtin@1"
    else:
        artifact, content = approved
        rules = check_rules(content)
        version = f"router-rules@{artifact.version}"
        result["rules"] = version
    for thread in state.queued_by_thread(conn):
        try:
            decision = evaluate_thread(conn, thread, rules, version, config["state_dir"])
            if decision is not None:
                result["decisions"][decision.kind] += 1
        except Exception as exc:
            message = str(exc)
            print(f"线程 {thread} 评估失败：{message}；事件保留排队，请检查后重试", file=sys.stderr)
            result.setdefault("errors", []).append({"thread": thread, "message": message})
    return result


def why(conn, trigger_id_or_prefix) -> str:
    """去向说明使用持久化理由，不根据当前订阅工单重新推断。"""
    trigger = state.get_trigger(conn, trigger_id_or_prefix)
    if trigger is None:
        candidates = state.find_trigger_ids(conn, trigger_id_or_prefix)
        if not candidates:
            raise ValueError("没有这条事件，请检查事件 id 或前缀")
        if len(candidates) != 1:
            raise ValueError("事件前缀不唯一，候选：" + "、".join(candidates) + "；请提供更长的前缀")
        trigger = state.get_trigger(conn, candidates[0])
    disposition = state.get_disposition(conn, trigger.trigger_id)
    if disposition is None:
        raise ValueError("事件缺少去向记录，请检查状态库")
    if disposition.state == "filtered":
        text = f"来源范围外，没进评估：{disposition.filtered_reason}"
    elif disposition.state == "queued":
        text = "还在排队，下一遍评估时处理"
        if state.latest_approved(conn, "router-rules") is None:
            text += "；还没有批准的规则"
    else:
        decision = state.get_decision(conn, disposition.decision_id)
        if decision is None:
            raise ValueError("去向引用的决定不存在，请检查状态库")
        reason = next((item for item in decision.reason if item.get("trigger_id") == trigger.trigger_id), None)
        if reason is None or reason["code"] not in REASON_TEXT:
            raise ValueError("决定缺少可解释的事件理由，请检查状态库")
        values = {"version": decision.policy_version, "ticket": (decision.ticket_id or "")[:8],
                  **reason.get("values", {})}
        if reason["code"] != "stopUnknown":
            values["ticket"] = values["ticket"][:8]
        code = reason["code"]
        if code == "forwarded" and trigger.meta.get("ticket") == reason.get("values", {}).get("ticket"):
            code = "attached"
        text = REASON_TEXT[code].format_map(values)
    if disposition.fanout:
        text += "；并进过的工单：" + "、".join(ticket[:8] for ticket in disposition.fanout)
    return text
