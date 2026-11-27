"""收件箱格式、文件幂等、送达台账与可恢复的文件写入失败。"""
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from router import state
from router.config import load_config
from router.engine import evaluate_thread, intake
from router.flows import advance, serve_pass
from router.inbox import prepare, publish
from router.records import OutboxMessage
from router.rules import check_rules
from router.sources import manual_trigger
from tests.router.test_flows import AGENT_WAIT_SECONDS

AT = "2026-11-23T00:00:00.000+00:00"


@pytest.fixture
def inbox_case(tmp_path):
    config = load_config(tmp_path / "missing.json")
    config.update(state_dir=str(tmp_path / "router"), db=str(tmp_path / "state.db"))
    state.connect_router_state(config["db"]).close()
    with closing(state.open_router_state(config["db"])) as conn:
        yield conn, config


def message(purpose="notify"):
    return OutboxMessage("message-one", purpose, "正文第一行\n正文第二行", AT,
                         ticket_id="1234567890abcdef", decision_id="gate-one" if purpose == "ask" else None)


@pytest.mark.parametrize("purpose,label", [("ask", "问你"), ("notify", "通知")])
def test_prepare_publish_format_flush_fsync_and_duplicate(tmp_path, monkeypatch, purpose, label):
    fsync = Mock()
    monkeypatch.setattr("router.inbox.os.fsync", fsync)
    item = replace(message(purpose), status="sent", sent_at=AT)
    temporary = prepare(tmp_path, item)
    assert temporary is not None and not (tmp_path / "inbox.md").exists()
    publish(tmp_path, temporary)
    expected = (f"## {AT} · {label} · 工单 12345678\n"
                "<!-- message_id: message-one -->\n\n正文第一行\n正文第二行\n\n")
    assert (tmp_path / "inbox.md").read_bytes() == expected.encode("utf-8")
    assert prepare(tmp_path, item) is None
    assert (tmp_path / "inbox.md").read_bytes() == expected.encode("utf-8")
    fsync.assert_called_once()


def test_reply_sent_attention_once_and_crash_before_receipt(inbox_case):
    conn, config = inbox_case
    item = message("ask")
    state.send_message(conn, item)
    # 模拟上次已经写文件，但来不及提交 mark_sent 就退出。
    temporary = prepare(config["state_dir"], replace(item, status="sent", sent_at=AT))
    publish(config["state_dir"], temporary)
    now = time.time() + 1
    result = serve_pass(conn, config, None, int(now * 1000))
    assert result["messages"] == {"sent": 1}
    sent = state.get_message(conn, item.message_id)
    assert sent.status == "sent" and sent.sent_at
    assert state.get_effect(conn, "reply", item.message_id) is None
    assert conn.execute("SELECT name FROM run_events").fetchall() == [("ask",)]
    assert state.attention_summary(conn) == [{"ticket_id": item.ticket_id, "messages": 1,
                                            "asks": 1, "unnecessary": 0}]
    assert serve_pass(conn, config, None, int((now + 1) * 1000))["messages"] == {"sent": 0}
    text = (Path(config["state_dir"]) / "inbox.md").read_text(encoding="utf-8")
    assert text.count("<!-- message_id: message-one -->") == 1


def test_delivery_oserror_retries_exponentially_to_cap(inbox_case, monkeypatch):
    conn, config = inbox_case
    state.send_message(conn, message())
    failure = Mock(side_effect=OSError("测试收件箱不可写"))
    monkeypatch.setattr("router.inbox.prepare", failure)
    now_ms = (int(time.time()) + 1) * 1000
    for attempt, delay in enumerate((5000, 10_000, 20_000, 40_000, 80_000, 160_000, 300_000, 300_000), 1):
        result = serve_pass(conn, config, None, now_ms)
        effect = state.get_effect(conn, "reply", "message-one")
        assert effect.attempts == attempt and effect.due_ms == now_ms + delay
        assert "收件箱不可写" in effect.error and result["messages"] == {"sent": 0}
        serve_pass(conn, config, None, effect.due_ms - 1)
        assert failure.call_count == attempt
        now_ms = effect.due_ms
    assert state.get_message(conn, "message-one").status == "pending"
    assert not state.attention_summary(conn)
    monkeypatch.setattr("router.inbox.prepare", prepare)
    result = serve_pass(conn, config, None, now_ms)
    assert result["messages"] == {"sent": 1} and state.get_message(conn, "message-one").status == "sent"


def test_real_unwritable_destination_keeps_message_pending(inbox_case):
    conn, config = inbox_case
    directory = Path(config["state_dir"])
    directory.mkdir()
    (directory / "inbox.md").mkdir()
    state.send_message(conn, message())
    result = serve_pass(conn, config, None, int((time.time() + 1) * 1000))
    assert result["messages"] == {"sent": 0}
    assert state.get_message(conn, "message-one").status == "pending"
    assert state.get_effect(conn, "reply", "message-one").attempts == 1


def test_partial_temporary_file_is_ignored(tmp_path):
    partial = tmp_path / "inbox.md.tmp-crashed"
    partial.write_bytes(b"<!-- message_id: message-one -->\n\n\xe6")
    temporary = prepare(tmp_path, message())
    publish(tmp_path, temporary)
    content = (tmp_path / "inbox.md").read_bytes()
    assert content.count(b"<!-- message_id: message-one -->") == 1
    assert "正文第一行\n正文第二行".encode("utf-8") in content
    assert partial.read_bytes().endswith(b"\xe6")


def test_invalid_utf8_in_old_inbox_is_preserved(inbox_case):
    conn, config = inbox_case
    directory = Path(config["state_dir"])
    directory.mkdir()
    old = b"old text\n\xff\xe6\n"
    (directory / "inbox.md").write_bytes(old)
    state.send_message(conn, message())
    result = serve_pass(conn, config, None, int((time.time() + 1) * 1000))
    content = (directory / "inbox.md").read_bytes()
    assert content.startswith(old) and "正文第二行".encode("utf-8") in content
    assert result["messages"] == {"sent": 1}
    assert state.get_message(conn, "message-one").status == "sent"


def test_replace_failure_keeps_old_inbox_and_pending_receipt(inbox_case, monkeypatch):
    conn, config = inbox_case
    directory = Path(config["state_dir"])
    directory.mkdir()
    path = directory / "inbox.md"
    path.write_bytes(b"previous complete content\n")
    state.send_message(conn, message())
    monkeypatch.setattr("router.inbox.os.replace", Mock(side_effect=OSError("测试替换失败")))
    serve_pass(conn, config, None, int((time.time() + 1) * 1000))
    assert path.read_bytes() == b"previous complete content\n"
    assert state.get_message(conn, "message-one").status == "pending"
    assert state.get_effect(conn, "reply", "message-one").attempts == 1


class PrepareWithConcurrentIntake:
    def __init__(self, conn, db):
        self.conn, self.db = conn, db
        self.stored = False

    def __call__(self, state_dir, item):
        assert not self.conn.in_transaction
        with closing(state.open_router_state(self.db)) as other:
            other.execute("PRAGMA busy_timeout=1000")
            self.stored = intake(other, manual_trigger("投递期间提交事件")) == "stored"
        return prepare(state_dir, item)


class PublishInShortTransaction:
    def __init__(self, conn):
        self.conn = conn
        self.called = False

    def __call__(self, state_dir, temporary):
        assert self.conn.in_transaction
        self.called = True
        publish(state_dir, temporary)


def test_preparation_releases_writer_and_publish_holds_it(inbox_case, monkeypatch):
    conn, config = inbox_case
    sender = PrepareWithConcurrentIntake(conn, config["db"])
    publisher = PublishInShortTransaction(conn)
    monkeypatch.setattr("router.inbox.prepare", sender)
    monkeypatch.setattr("router.inbox.publish", publisher)
    state.send_message(conn, message())
    result = serve_pass(conn, config, None, int((time.time() + 1) * 1000))
    assert sender.stored and publisher.called and result["messages"] == {"sent": 1}


class StopAfterInboxPreparation:
    """准备已落盘后，由另一连接评估停止请求，模拟发布前最后一刻停单。"""

    def __init__(self, conn, config, ticket_id):
        self.conn, self.config, self.ticket_id = conn, config, ticket_id
        self.temporary = None

    def __call__(self, state_dir, item):
        assert not self.conn.in_transaction
        self.temporary = prepare(state_dir, item)
        assert self.temporary is not None and self.temporary.exists()
        with closing(state.open_router_state(self.config["db"])) as other:
            request = manual_trigger("问题发布之前停止", stop=self.ticket_id)
            intake(other, request)
            rules = check_rules(state.latest_approved(other, "router-rules")[1])
            evaluate_thread(other, request.thread, rules, "router-rules@1", state_dir)
        return self.temporary


def test_stop_between_prepare_and_publish_drops_question(flow_case, monkeypatch):
    case = flow_case
    case.tick()
    ticket = case.ticket()
    deadline = time.monotonic() + AGENT_WAIT_SECONDS
    while state.get_run(case.conn, ticket.steps[0].run_id).state == "running" and time.monotonic() < deadline:
        time.sleep(0.02)
    advance(case.conn, ticket, case.config, int(time.time() * 1000))
    item = state.pending_messages(case.conn)[0]
    assert item.purpose == "ask"
    stopper = StopAfterInboxPreparation(case.conn, case.config, ticket.ticket_id)
    monkeypatch.setattr("router.inbox.prepare", stopper)
    result = serve_pass(case.conn, case.config, None, int((time.time() + 1) * 1000))
    assert result["messages"] == {"sent": 0}
    assert state.get_message(case.conn, item.message_id).status == "dropped"
    assert not (Path(case.config["state_dir"]) / "inbox.md").exists()
    assert stopper.temporary is not None and not stopper.temporary.exists()
    assert not list(Path(case.config["state_dir"]).glob("inbox.md.tmp-*"))
    assert state.get_effect(case.conn, "reply", item.message_id) is None
    assert not state.attention_summary(case.conn)


def test_message_body_cannot_forge_another_delivery_marker(tmp_path):
    first = replace(message(), text="正文里的伪造标记：\n<!-- message_id: message-two -->\n末尾")
    publish(tmp_path, prepare(tmp_path, first))
    second = replace(message(), message_id="message-two", text="第二条消息的正文")
    temporary = prepare(tmp_path, second)
    assert temporary is not None
    publish(tmp_path, temporary)
    text = (tmp_path / "inbox.md").read_text(encoding="utf-8")
    assert "&lt;!-- message_id: message-two -->" in text
    assert text.splitlines().count("<!-- message_id: message-two -->") == 1
    assert "第二条消息的正文" in text
