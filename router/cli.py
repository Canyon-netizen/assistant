"""规则路由器命令行与可被信号唤醒的常驻循环。"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sqlite3
import sys
import threading
import time
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

from core.paths import data_path
from executors.runner import Executor
from router import engine, flows, state
from router.config import load_config
from router.records import ATTENTION_VERDICTS, AttentionFeedback, now_ts
from router.rules import check_rules
from router.sources import manual_trigger


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(f"命令参数错误：{message}；请用 --help 查看用法")


class _StopSignal:
    """信号只设停止标志；当前处理完成后才退出，不中断数据库事务。"""

    def __init__(self):
        self.event = threading.Event()

    def receive(self, signum, frame):
        self.event.set()


def _config_option(parser):
    parser.add_argument("--config", default=argparse.SUPPRESS, help="JSON 配置路径")
    return parser


def _parser():
    parser = _config_option(_Parser(description="只用规则的事件路由器"))
    commands = parser.add_subparsers(dest="command", required=True)
    event = _config_option(commands.add_parser("event", help="提交手工事件"))
    event.add_argument("text")
    target = event.add_mutually_exclusive_group()
    target.add_argument("--thread")
    target.add_argument("--ticket")
    event.add_argument("--new-task")
    stop = _config_option(commands.add_parser("stop", help="提交停止请求"))
    stop.add_argument("ticket")
    stop.add_argument("--note", default="你要求停止")
    why = _config_option(commands.add_parser("why", help="查询事件去向"))
    why.add_argument("trigger")
    tickets = _config_option(commands.add_parser("tickets", help="列工单"))
    tickets.add_argument("--all", action="store_true")
    attention = _config_option(commands.add_parser("attention", help="查询消息打扰和标注"))
    attention.add_argument("--ticket")
    attention.add_argument("--json", action="store_true")
    mark = _config_option(commands.add_parser("mark", help="标注已送出的消息是否必要"))
    mark.add_argument("message")
    mark.add_argument("verdict", choices=sorted(ATTENTION_VERDICTS))
    mark.add_argument("--note")
    for name in ("approve", "reject"):
        gate = _config_option(commands.add_parser(name, help="批准或驳回待批人工闸门"))
        gate.add_argument("decision")
    rules = _config_option(commands.add_parser("rules", help="管理规则版本"))
    rule_commands = rules.add_subparsers(dest="rule_command", required=True)
    load = _config_option(rule_commands.add_parser("load", help="载入候选规则"))
    load.add_argument("file")
    approve = _config_option(rule_commands.add_parser("approve", help="批准规则版本"))
    approve.add_argument("version", type=int)
    approve.add_argument("--by", required=True)
    approve.add_argument("--note", required=True)
    _config_option(rule_commands.add_parser("show", help="显示生效规则"))
    _config_option(commands.add_parser("scan", help="扫描并评估一遍"))
    _config_option(commands.add_parser("serve", help="常驻扫描"))
    return parser


def _ticket(conn, prefix):
    exact = state.get_ticket(conn, prefix)
    if exact is not None:
        return exact
    matches = [ticket for ticket in state.all_tickets(conn) if ticket.ticket_id.startswith(prefix)]
    if len(matches) != 1:
        candidates = "、".join(ticket.ticket_id for ticket in matches) or "无"
        raise ValueError(f"工单不存在或前缀不唯一，候选：{candidates}；请用 tickets 核对工单并提供唯一前缀")
    return matches[0]


def _attention_line(item):
    ticket_id = item["ticket_id"]
    label = f"工单 {ticket_id[:8]}" if ticket_id is not None else "未关联工单"
    return (f"{label}：发了 {item['messages']} 条消息（问你 {item['asks']} 个问题），"
            f"你标成不必要 {item['unnecessary']} 条")


def _attention(conn, args):
    with state.read_snapshot(conn):
        ticket = _ticket(conn, args.ticket) if args.ticket is not None else None
        tickets = state.attention_summary(conn, ticket.ticket_id if ticket is not None else None)
        messages = state.attention_messages(conn, ticket.ticket_id) if ticket is not None else []
    if args.json:
        result = {"tickets": tickets}
        if ticket is not None:
            result["messages"] = messages
        print(json.dumps(result, ensure_ascii=False))
        return
    if ticket is not None:
        item = tickets[0] if tickets else {"ticket_id": ticket.ticket_id, "messages": 0,
                                          "asks": 0, "unnecessary": 0}
        print(_attention_line(item))
        for message in messages:
            purpose = "问你" if message["purpose"] == "ask" else "通知"
            marked = ""
            if message["verdict"] is not None:
                verdict = "不必要" if message["verdict"] == "unnecessary" else "必要"
                marked = (f"——标为{verdict}（{message['marked_at']}，"
                          f"备注：{message['note'] or ''}）")
            print(f"- {message['sent_at']} · {purpose} · {message['message_id'][:8]}："
                  f"{message['text'].splitlines()[0]}{marked}")
    elif not tickets:
        print("还没有发过消息")
    else:
        for item in tickets:
            print(_attention_line(item))
        print(f"合计：发了 {sum(item['messages'] for item in tickets)} 条消息"
              f"（问你 {sum(item['asks'] for item in tickets)} 个问题），"
              f"你标成不必要 {sum(item['unnecessary'] for item in tickets)} 条")


def _mark(conn, args):
    with state.atomic(conn):
        matches = state.find_message_ids(conn, args.message) if args.message else []
        exact = [message_id for message_id in matches if message_id == args.message]
        matches = exact or matches
        if len(matches) != 1:
            candidates = "、".join(matches) or "无"
            raise ValueError(f"已送出消息不存在或前缀不唯一，候选：{candidates}；"
                             "请用 attention --ticket 核对已送出消息并提供唯一前缀")
        message_id = matches[0]
        state.add_attention_feedback(conn, AttentionFeedback(
            message_id, args.verdict, actor="user", ts=now_ts(), note=args.note))
    verdict = "不必要" if args.verdict == "unnecessary" else "必要"
    print(f"已把消息 {message_id[:8]} 标成{verdict}")


def _rules_command(conn, args):
    if args.rule_command == "load":
        content = Path(args.file).read_text(encoding="utf-8")
        check_rules(content)
        artifact = state.add_artifact_version(conn, "router-rules", "workflow_config", content)
        print(f"router-rules@{artifact.version}，状态 candidate；请用 rules approve 批准")
    elif args.rule_command == "approve":
        if args.version <= 0 or not args.by.strip() or not args.note.strip():
            raise ValueError("版本必须是正整数，--by 和 --note 必须非空，请补齐后重试")
        current = state.get_artifact(conn, "router-rules", args.version)
        if current is None:
            raise ValueError("规则版本不存在，请先用 rules load 载入")
        check_rules(current[1])
        artifact = state.approve_artifact(conn, "router-rules", args.version, args.by, args.note)
        print(f"已批准 router-rules@{artifact.version}")
    else:
        approved = state.latest_approved(conn, "router-rules")
        if approved is None:
            print("还没有批准的规则")
            return
        artifact, content = approved
        rules = check_rules(content)
        print(f"当前生效 router-rules@{artifact.version}：" + "、".join(rule["id"] for rule in rules["rules"]))


def _summary(result):
    scanned = "、".join(result["scanned"]) or "无来源（尚未到扫描时间）"
    triggers, decisions = result["triggers"], result["decisions"]
    if result["rules"] is not None:
        policy = f"规则 {result['rules']}"
    elif any(decisions.values()):
        policy = "还没有批准的规则，停止请求已处理，其余事件都在排队"
    else:
        policy = "还没有批准的规则，事件都在排队"
    print(f"扫了 {scanned}；新事件 {triggers['stored']} 条（重复 {triggers['duplicate']}、"
          f"范围外 {triggers['filtered']}）；开单 {decisions['accept']}、忽略 {decisions['ignore']}、"
          f"停止 {decisions['stop']}；{policy}")
    if result.get("errors"):
        print("评估出错的线程：" + "；".join(f"{item['thread']}（{item['message']}）" for item in result["errors"]))


def _flow_summary(result):
    steps = result["steps"]
    print(f"派出 {steps['launched']} 步、完成 {steps['done']} 步、失败 {steps['failed']} 步、"
          f"送出 {result['messages']['sent']} 条消息")
    if result["errors"]:
        print("推进出错的工单：" + "；".join(
            f"{item['ticket'][:8]}（{item['message']}）" for item in result["errors"]))


def _executor(config):
    options = config["executor"]
    return Executor(state_db=config["db"], runs_dir=Path(config["state_dir"]) / "runs",
                    mcp_url=options["mcp_url"], codex_bin=options["codex_bin"], effort=options["effort"])


def _decide(conn, prefix, outcome):
    with state.atomic(conn):
        gates = state.gate_decisions_with_prefix(conn, prefix) if prefix else []
        exact = [gate for gate in gates if gate.decision_id == prefix]
        pending = [gate for gate in gates if gate.outcome is None]
        matches = exact or pending or gates
        if len(matches) != 1:
            candidates = "、".join(gate.decision_id for gate in matches) or "无"
            raise ValueError(f"待批闸门不存在或前缀不唯一，候选：{candidates}；请核对收件箱并提供唯一决定 id")
        gate = matches[0]
        ticket = state.get_ticket(conn, gate.ticket_id)
        if ticket is not None and ticket.state == "ended":
            raise ValueError("工单已结束，不能再批")
        if gate.outcome is not None:
            raise ValueError("待批闸门不存在或已经审批，请核对收件箱")
        state.decide_gate(conn, gate.decision_id, outcome, by="user")
    print("已批准，下一遍处理" if outcome == "approved" else "已驳回，下一遍处理")


@contextmanager
def _serve_lock(state_dir):
    """锁随进程退出由系统释放；文件一直保留，绝不根据 pid 判断存活。"""
    directory = Path(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "serve.lock").open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt
            if lock_file.seek(0, os.SEEK_END) == 0:
                lock_file.write(b"\n")
                lock_file.flush()
            lock_file.seek(0)
            try:
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ValueError("这个状态目录已经有一个 serve 在跑，先停掉它再起") from exc
        else:
            import fcntl
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ValueError("这个状态目录已经有一个 serve 在跑，先停掉它再起") from exc
        try:
            yield
        finally:
            if os.name == "nt":
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _serve(conn, config):
    stop = _StopSignal()
    executor = _executor(config)
    flows.recover(conn, time.time())
    handlers = {}
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            handlers[signum] = signal.signal(signum, stop.receive)
        last_scan = {"server_log": None, "task_status": None}
        while not stop.event.is_set():
            try:
                now = time.time()
                result = engine.run_pass(conn, config, now, last_scan)
                last_scan = result["last_scan"]
                progress = flows.serve_pass(conn, config, executor, int(now * 1000))
                if (result["triggers"]["stored"] or result["triggers"]["filtered"]
                        or any(result["decisions"].values()) or result.get("errors")
                        or any(progress["steps"].values()) or progress["messages"]["sent"]
                        or progress["errors"]):
                    _summary(result)
                    _flow_summary(progress)
            except (sqlite3.Error, OSError) as exc:
                print(f"这一遍出错：{exc}；下一遍再试", file=sys.stderr)
            stop.event.wait(config["tick_seconds"])
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
    print("路由器已停止，当前一遍已处理完")


def _command(conn, config, args):
    if args.command == "event":
        # 目标校验与入库共用写锁，不能在两者之间被常驻进程结束工单。
        with state.atomic(conn):
            ticket_id = None
            if args.ticket is not None:
                ticket = _ticket(conn, args.ticket)
                if ticket.state == "ended":
                    raise ValueError("该工单已结束，请用 tickets 选择未结束的工单")
                ticket_id = ticket.ticket_id
            trigger = manual_trigger(args.text, thread=args.thread, new_task=args.new_task, ticket=ticket_id)
            engine.intake(conn, trigger)
        print(trigger.trigger_id)
    elif args.command == "stop":
        trigger = manual_trigger(args.note, stop=args.ticket)
        engine.intake(conn, trigger)
        print(f"已提交停止请求，下一遍评估时处理；事件 {trigger.trigger_id}")
    elif args.command == "why":
        print(engine.why(conn, args.trigger))
    elif args.command == "tickets":
        tickets = state.all_tickets(conn) if args.all else state.open_tickets(conn)
        for ticket in tickets:
            print(f"{ticket.ticket_id[:8]}\t{ticket.kind}\t{ticket.state}\t{ticket.flow or '无流程'}\t"
                  f"{ticket.title}\t{ticket.created_at}")
        if not tickets:
            print("没有工单")
    elif args.command == "rules":
        _rules_command(conn, args)
    elif args.command == "attention":
        _attention(conn, args)
    elif args.command == "mark":
        _mark(conn, args)
    elif args.command in ("approve", "reject"):
        _decide(conn, args.decision, "approved" if args.command == "approve" else "rejected")
    elif args.command == "scan":
        _summary(engine.run_pass(conn, config, time.time(), {"server_log": None, "task_status": None}))
        if state.has_serve_work(conn):
            print("推进流程、派执行者和送信要等常驻的 serve 处理")
    elif args.command == "serve":
        _serve(conn, config)


def router_cli(argv=None):
    """成功返回 0；可恢复的输入、配置或存储错误返回 2 并给出下一步。"""
    try:
        args = _parser().parse_args(argv)
        config = load_config(getattr(args, "config", data_path("router", "config.json")))
        # 先拿进程锁再初始化数据库和 recover；第二个 serve 不得改动活跃运行。
        with _serve_lock(config["state_dir"]) if args.command == "serve" else nullcontext():
            state.connect_router_state(config["db"]).close()
            with closing(state.open_router_state(config["db"])) as conn:
                _command(conn, config, args)
        return 0
    except (ValueError, OSError, UnicodeError, sqlite3.Error) as exc:
        print(f"路由器出错：{exc}；请检查命令参数、配置和文件权限后重试", file=sys.stderr)
        return 2
