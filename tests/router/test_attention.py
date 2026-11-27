"""消息送达统计、可回查标注、追加历史与错误路径。"""
import json
import time
from contextlib import closing

import pytest

from router import flows, state
from router.cli import router_cli
from router.config import load_config
from router.records import AttentionFeedback, OutboxMessage, Ticket
from tests.router.test_records import TS, mandate


@pytest.fixture
def attention_case(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"db": str(tmp_path / "state.db"),
                                "state_dir": str(tmp_path / "router")}), encoding="utf-8")
    config = load_config(path)
    with closing(state.connect_router_state(config["db"])) as conn:
        ticket = Ticket("ticket-12345678", "测试消息", "small", "accept", mandate(),
                        str(tmp_path), TS, TS)
        state.insert_ticket(conn, ticket)
        state.send_message(conn, OutboxMessage("notify-12345678", "notify", "通知第一行\n第二行", TS,
                                              ticket_id=ticket.ticket_id))
        state.send_message(conn, OutboxMessage("ask-12345678", "ask", "问题第一行\n第二行", TS,
                                              ticket_id=ticket.ticket_id, decision_id="gate"))
        result = flows.serve_pass(conn, config, None, int(time.time() * 1000) + 1000)
        assert result["messages"]["sent"] == 2
        yield path, conn, ticket


def call(path, *arguments):
    return router_cli([*arguments, "--config", str(path)])


def test_attention_text_json_and_detail(attention_case, capsys):
    path, conn, ticket = attention_case
    summary = {"ticket_id": ticket.ticket_id, "messages": 2, "asks": 1, "unnecessary": 0}
    assert call(path, "attention") == 0
    output = capsys.readouterr().out
    assert "工单 ticket-1：发了 2 条消息（问你 1 个问题），你标成不必要 0 条" in output
    assert "合计：发了 2 条消息（问你 1 个问题），你标成不必要 0 条" in output
    assert call(path, "attention", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"tickets": [summary]}
    assert call(path, "attention", "--ticket", "ticket", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["tickets"] == [summary]
    messages = result["messages"]
    assert {item["message_id"] for item in messages} == {"ask-12345678", "notify-12345678"}
    assert all(set(item) == {"message_id", "purpose", "sent_at", "text", "verdict", "note", "marked_at"}
               for item in messages)
    assert all(item["verdict"] is item["note"] is item["marked_at"] is None for item in messages)
    assert [item["sent_at"] for item in messages] == sorted(item["sent_at"] for item in messages)
    assert call(path, "attention", "--ticket", ticket.ticket_id) == 0
    output = capsys.readouterr().out
    assert "· 问你 · ask-1234：问题第一行" in output
    assert "· 通知 · notify-1：通知第一行" in output
    assert "第二行" not in output


def test_mark_can_be_read_back_and_revised_without_losing_history(attention_case, capsys):
    path, conn, ticket = attention_case
    assert call(path, "mark", "ask-", "unnecessary", "--note", "不该问") == 0
    assert "已把消息 ask-1234 标成不必要" in capsys.readouterr().out
    first = state.latest_feedback(conn, "ask-12345678")
    assert first.actor == "user" and first.note == "不该问"
    assert call(path, "attention", "--ticket", "ticket") == 0
    output = capsys.readouterr().out
    assert "你标成不必要 1 条" in output
    assert f"标为不必要（{first.ts}，备注：不该问）" in output
    assert call(path, "attention", "--ticket", "ticket", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    marked = next(item for item in result["messages"] if item["purpose"] == "ask")
    assert (marked["verdict"], marked["note"], marked["marked_at"]) == ("unnecessary", "不该问", first.ts)
    assert result["tickets"][0]["unnecessary"] == 1
    assert call(path, "mark", "ask-12345678", "necessary") == 0
    assert "已把消息 ask-1234 标成必要" in capsys.readouterr().out
    assert call(path, "attention", "--ticket", "ticket") == 0
    output = capsys.readouterr().out
    assert "你标成不必要 0 条" in output and "标为必要（" in output
    assert state.attention_summary(conn, ticket.ticket_id)[0]["unnecessary"] == 0
    assert conn.execute("SELECT verdict,note,actor FROM attention_feedback ORDER BY id").fetchall() == [
        ("unnecessary", "不该问", "user"), ("necessary", None, "user")]


@pytest.mark.parametrize("prefix", ["pending-", "missing", "shared-"])
def test_mark_rejects_unsent_missing_and_ambiguous_without_writes(attention_case, capsys, prefix):
    path, conn, ticket = attention_case
    for message_id in ("pending-message", "shared-one", "shared-two"):
        state.send_message(conn, OutboxMessage(message_id, "notify", "测试", TS, ticket_id=ticket.ticket_id))
    for message_id in ("shared-one", "shared-two"):
        state.mark_sent(conn, message_id, at=TS)
    assert call(path, "mark", prefix, "unnecessary") == 2
    error = capsys.readouterr().err
    assert "候选：" in error and "唯一前缀" in error
    if prefix == "shared-":
        assert "shared-one" in error and "shared-two" in error
    assert conn.execute("SELECT COUNT(*) FROM attention_feedback").fetchone()[0] == 0


def test_latest_feedback_uses_id_instead_of_timestamp(attention_case):
    _, conn, ticket = attention_case
    state.add_attention_feedback(conn, AttentionFeedback("ask-12345678", "unnecessary", "user", "2099-01-01"))
    state.add_attention_feedback(conn, AttentionFeedback("ask-12345678", "necessary", "user", TS, "最后一次"))
    message = next(item for item in state.attention_messages(conn, ticket.ticket_id) if item["purpose"] == "ask")
    assert (message["verdict"], message["note"], message["marked_at"]) == ("necessary", "最后一次", TS)
    assert state.attention_summary(conn)[0]["unnecessary"] == 0
    assert state.find_message_ids(conn, "%") == []
    assert state.find_message_ids(conn, "ask-") == ["ask-12345678"]


def test_no_sent_messages_and_ticket_with_zero_messages(tmp_path, capsys):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"db": str(tmp_path / "state.db"),
                                "state_dir": str(tmp_path / "router")}), encoding="utf-8")
    with closing(state.connect_router_state(tmp_path / "state.db")) as conn:
        ticket = Ticket("empty-ticket", "未发消息", "small", "accept", mandate(), str(tmp_path), TS, TS)
        state.insert_ticket(conn, ticket)
    assert call(path, "attention") == 0
    assert capsys.readouterr().out == "还没有发过消息\n"
    assert call(path, "attention", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"tickets": []}
    assert call(path, "attention", "--ticket", "empty") == 0
    assert "发了 0 条消息（问你 0 个问题）" in capsys.readouterr().out
    assert call(path, "attention", "--ticket", "empty", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"tickets": [], "messages": []}
    assert call(path, "attention", "--ticket", "missing") == 2
    assert "工单不存在或前缀不唯一" in capsys.readouterr().err


class SendAndMarkBeforeDetails:
    """汇总读完后用另一连接提交新送达和标注，再读取旧快照的明细。"""

    def __init__(self, original, writer):
        self.original, self.writer = original, writer
        self.changed = False

    def __call__(self, conn, ticket_id):
        with state.atomic(self.writer):
            state.send_message(self.writer, OutboxMessage("concurrent-notify", "notify", "并发新通知", TS,
                                                         ticket_id=ticket_id))
            state.mark_sent(self.writer, "concurrent-notify", at=TS)
            state.add_attention_feedback(self.writer, AttentionFeedback(
                "ask-12345678", "unnecessary", "user", TS, "并发标注"))
        self.changed = True
        return self.original(conn, ticket_id)


@pytest.mark.parametrize("as_json", [False, True])
def test_attention_summary_and_details_share_snapshot_during_writes(attention_case, capsys,
                                                                  monkeypatch, as_json):
    path, writer, ticket = attention_case
    changing = SendAndMarkBeforeDetails(state.attention_messages, writer)
    monkeypatch.setattr(state, "attention_messages", changing)
    arguments = ["attention", "--ticket", "ticket"]
    if as_json:
        arguments.append("--json")
    assert call(path, *arguments) == 0
    output = capsys.readouterr().out
    assert changing.changed
    if as_json:
        result = json.loads(output)
        assert result["tickets"] == [{"ticket_id": ticket.ticket_id, "messages": 2, "asks": 1, "unnecessary": 0}]
        assert len(result["messages"]) == 2
        assert {message["message_id"] for message in result["messages"]} == {"ask-12345678", "notify-12345678"}
        assert all(message["verdict"] is message["note"] is message["marked_at"] is None
                   for message in result["messages"])
    else:
        assert "发了 2 条消息（问你 1 个问题），你标成不必要 0 条" in output
        assert sum(line.startswith("- ") for line in output.splitlines()) == 2
        assert "标为" not in output and "并发新通知" not in output
    # 确认并发写入已提交；旧输出来自快照，而不是写入未发生。
    assert state.attention_summary(writer, ticket.ticket_id) == [
        {"ticket_id": ticket.ticket_id, "messages": 3, "asks": 1, "unnecessary": 1}]
    assert state.get_message(writer, "concurrent-notify").status == "sent"
    assert state.latest_feedback(writer, "ask-12345678").note == "并发标注"
