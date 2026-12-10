"""模型调用的事件、重试、预算和线程边界。"""
import json
import re
import socket
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime

import pytest

from mcp_server.state import connect_state
from reading.llm import BudgetExceeded, Caller, clean_output
from tests.reading.fakes import ChatClient, StreamClient


USAGE = {"available": True, "prompt_tokens": 12, "completion_tokens": 8,
         "completion_tokens_details": {"reasoning_tokens": 3},
         "prompt_tokens_details": {"cached_tokens": 4}}


class _InterruptedClient:
    model = "fake-interrupted"

    def __init__(self, text):
        self.text = text
        self.requests = 0
        self.error = TimeoutError("流读取超时")

    def iter_chat_full(self, system, user, **kwargs):
        self.requests += 1
        yield {"text": "", "thinking": "内部思考", "done": False}
        yield {"text": self.text, "done": False}
        raise self.error


def read_events(path):
    with closing(connect_state(path)) as conn:
        cursor = conn.execute("SELECT * FROM run_events ORDER BY rowid")
        fields = [column[0] for column in cursor.description]
        return [dict(zip(fields, row)) for row in cursor.fetchall()]


def test_success_records_usage_and_options(tmp_path):
    path = tmp_path / "state.db"
    client = StreamClient([{"pieces": ["正", "文"], "usage": USAGE, "truncated": True}])
    caller = Caller(client, path, "test-run", budget_tokens=100, actor="reader")
    assert caller.call("deep-dive", "系统", "用户", max_tokens=12000, temperature=0.3) == {
        "text": "正文", "truncated": True, "tokens_in": 12, "tokens_out": 8}
    assert caller.used_tokens == 20
    assert caller.calls == 1
    assert client.requests == [("系统", "用户", {"temperature": 0.3, "thinking": False, "max_tokens": 12000})]
    event, = read_events(path)
    assert (event["status"], event["kind"], event["actor"], event["name"], event["run_id"]) == (
        "ok", "llm_call", "reader", "deep-dive", "test-run")
    assert [event[key] for key in ("tokens_in", "tokens_out", "tokens_reasoning", "tokens_cached")] == [12, 8, 3, 4]
    assert json.loads(event["tags"]) == ["fake-model"]
    assert event["error"] is None
    assert event["latency_ms"] >= 0
    assert re.fullmatch(r"[0-9a-f]{32}", event["event_id"])
    assert datetime.fromisoformat(event["ts"]).utcoffset().total_seconds() == 0


def test_two_429_then_success(tmp_path):
    path = tmp_path / "state.db"
    sleeps = []
    client = StreamClient([RuntimeError("HTTP 429 @ https://x —— 限流"),
                           RuntimeError("HTTP 429 @ https://x —— 限流"), {"usage": USAGE}])
    caller = Caller(client, path, "retry", budget_tokens=1000, sleep=sleeps.append)
    assert caller.call("rank", "system", "user", max_tokens=32)["text"] == "正文"
    events = read_events(path)
    assert [event["status"] for event in events] == ["infra_error", "infra_error", "ok"]
    assert events[0]["error"] == "RuntimeError: HTTP 429 @ https://x —— 限流"
    assert len({event["event_id"] for event in events}) == 3
    assert sleeps == [2, 4]
    assert caller.calls == 1
    assert caller.used_tokens == USAGE["prompt_tokens"] + USAGE["completion_tokens"]
    assert [json.loads(event["tags"]) for event in events[:2]] == [["fake-model", "not_billed"]] * 2


def test_three_429_do_not_spend_small_budget(tmp_path):
    path = tmp_path / "state.db"
    failures = [RuntimeError(f"HTTP 429 @ https://x —— {i}") for i in range(3)]
    client = StreamClient(failures)
    sleeps = []
    caller = Caller(client, path, "rejected", budget_tokens=1, sleep=sleeps.append)
    with pytest.raises(RuntimeError) as raised:
        caller.call("rank", "system" * 100, "user" * 100, max_tokens=32)
    assert raised.value is failures[-1]
    assert raised.value.infra_error is True
    assert len(client.requests) == 3
    assert sleeps == [2, 4]
    assert caller.used_tokens == caller.calls == 0
    events = read_events(path)
    assert [event["status"] for event in events] == ["infra_error"] * 3
    assert [json.loads(event["tags"]) for event in events] == [["fake-model", "not_billed"]] * 3


def test_interrupted_stream_with_partial_text_estimates_usage(tmp_path):
    path = tmp_path / "state.db"
    client = _InterruptedClient("部分正文")
    sleeps = []
    caller = Caller(client, path, "interrupted", budget_tokens=100, sleep=sleeps.append)
    with pytest.raises(TimeoutError) as raised:
        caller.call("rank", "system", "user", max_tokens=32)
    assert raised.value is client.error
    assert caller.used_tokens == 3 * ((len("system") + len("user") + len("部分正文")) // 2)
    assert caller.calls == 0
    assert client.requests == 3
    assert sleeps == [2, 4]
    events = read_events(path)
    assert [event["status"] for event in events] == ["infra_error"] * 3
    assert [json.loads(event["tags"]) for event in events] == [["fake-interrupted", "usage_estimated"]] * 3
    assert all(event["tokens_in"] is None and event["tokens_out"] is None for event in events)


def test_failure_after_only_empty_or_thinking_events_is_not_billed(tmp_path):
    path = tmp_path / "state.db"
    client = _InterruptedClient("")
    sleeps = []
    caller = Caller(client, path, "empty-stream", budget_tokens=1, sleep=sleeps.append)
    with pytest.raises(TimeoutError):
        caller.call("rank", "system" * 100, "user" * 100, max_tokens=32)
    assert client.requests == 3
    assert caller.used_tokens == 0
    assert sleeps == [2, 4]
    assert [json.loads(event["tags"]) for event in read_events(path)] == [
        ["fake-interrupted", "not_billed"]] * 3


def test_400_not_retried_and_error_capped(tmp_path):
    path = tmp_path / "state.db"
    failure = RuntimeError("HTTP 400 @ https://x —— " + "错误" * 200)
    client = StreamClient([failure])
    sleeps = []
    caller = Caller(client, path, "bad", budget_tokens=100, sleep=sleeps.append)
    with pytest.raises(RuntimeError) as raised:
        caller.call("rank", "s", "u", max_tokens=1)
    assert raised.value is failure
    assert not hasattr(raised.value, "infra_error")
    event, = read_events(path)
    assert event["status"] == "task_error"
    assert len(event["error"]) == 300
    assert len(client.requests) == 1
    assert sleeps == []
    assert caller.calls == 0


def test_three_503_raise_last_error(tmp_path):
    path = tmp_path / "state.db"
    failures = [RuntimeError(f"HTTP 503 @ https://x —— {i}") for i in range(3)]
    sleeps = []
    caller = Caller(StreamClient(failures), path, "bad", budget_tokens=100, sleep=sleeps.append)
    with pytest.raises(RuntimeError) as raised:
        caller.call("rank", "s", "u", max_tokens=1)
    assert raised.value is failures[-1]
    assert [event["status"] for event in read_events(path)] == ["infra_error"] * 3
    assert sleeps == [2, 4]


@pytest.mark.parametrize("failure", [TimeoutError("超时"), socket.timeout("socket 超时"),
                                    urllib.error.URLError("离线"), ConnectionError("断开")])
def test_connection_errors_retry(tmp_path, failure):
    sleeps = []
    path = tmp_path / "state.db"
    client = StreamClient([failure, {"usage": USAGE}])
    caller = Caller(client, path, "retry", budget_tokens=100, sleep=sleeps.append)
    caller.call("rank", "s", "u", max_tokens=1)
    assert sleeps == [2]
    assert [event["status"] for event in read_events(path)] == ["infra_error", "ok"]


def test_exploration_can_bound_codex_effort_and_skip_a_timed_out_request(tmp_path):
    path = tmp_path / "state.db"
    client = StreamClient([TimeoutError("超时")])
    client.provider = "codex_cli"
    sleeps = []
    caller = Caller(client, path, "exploration", budget_tokens=100, sleep=sleeps.append)
    with pytest.raises(TimeoutError) as raised:
        caller.call("topic_experiment_draft", "s", "u", max_tokens=1200,
                    codex_effort="low", retry_transient=False)
    assert raised.value.infra_error
    assert len(client.requests) == 1 and client.requests[0][2]["reasoning_effort"] == "low"
    assert not sleeps
    assert [event["status"] for event in read_events(path)] == ["infra_error"]


def test_budget_blocks_next_request_and_event(tmp_path):
    path = tmp_path / "state.db"
    client = StreamClient([{"usage": USAGE}])
    caller = Caller(client, path, "budget", budget_tokens=20)
    caller.call("rank", "s", "u", max_tokens=1)
    with pytest.raises(BudgetExceeded):
        caller.call("rank", "s", "u", max_tokens=1)
    assert len(client.requests) == len(read_events(path)) == 1
    assert caller.used_tokens == 20


def test_zero_budget_makes_no_request_or_database(tmp_path):
    path = tmp_path / "state.db"
    client = StreamClient([])
    caller = Caller(client, path, "budget", budget_tokens=0)
    with pytest.raises(BudgetExceeded):
        caller.call("rank", "s", "u", max_tokens=1)
    assert client.requests == []
    assert not path.exists()


def test_chat_only_estimates_usage(tmp_path):
    path = tmp_path / "state.db"
    client = ChatClient("结果正文")
    caller = Caller(client, path, "fallback", budget_tokens=100)
    assert caller.call("rank", "系统消息", "用户消息", max_tokens=200) == {
        "text": "结果正文", "truncated": True, "tokens_in": None, "tokens_out": None}
    event, = read_events(path)
    assert all(event[key] is None for key in ("tokens_in", "tokens_out", "tokens_reasoning", "tokens_cached"))
    assert json.loads(event["tags"]) == ["fake-chat", "usage_estimated"]
    assert caller.used_tokens == (4 + 4 + 4) // 2
    assert caller.calls == 1
    assert client.requests[0][2] == {"temperature": 0.2, "thinking": False, "max_tokens": 200}


def test_stream_missing_usage_is_estimated(tmp_path):
    path = tmp_path / "state.db"
    caller = Caller(StreamClient([{"text": "正文", "usage": {"available": False}}]),
                    path, "estimate", budget_tokens=100)
    assert caller.call("rank", "abc", "def", max_tokens=1)["tokens_in"] is None
    assert caller.used_tokens == 4
    assert "usage_estimated" in json.loads(read_events(path)[0]["tags"])


def test_missing_usage_details_stay_none(tmp_path):
    path = tmp_path / "state.db"
    usage = {"available": True, "prompt_tokens": 2, "completion_tokens": 3}
    caller = Caller(StreamClient([{"usage": usage}]), path, "minimal", budget_tokens=100)
    caller.call("rank", "s", "u", max_tokens=10)
    event, = read_events(path)
    assert event["tokens_cached"] is event["tokens_reasoning"] is None
    assert caller.used_tokens == 5


def test_four_concurrent_calls(tmp_path):
    path = tmp_path / "state.db"
    client = StreamClient([{"usage": USAGE}] * 4, barrier=threading.Barrier(4))
    caller = Caller(client, path, "threads", budget_tokens=1000)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(caller.call, "rank", "s", "u", max_tokens=5) for _ in range(4)]
        results = [future.result(timeout=15) for future in futures]
    assert len(results) == len(read_events(path)) == 4
    assert caller.calls == 4
    assert caller.used_tokens == 80
    assert all(event["status"] == "ok" for event in read_events(path))


@pytest.mark.parametrize("text", [
    "<think>隐藏\n思考</think>```markdown\n正文\n```",
    "<ThinkingBlock>隐藏</ThinkingBlock>\n正文",
    '<thinking type="private">隐藏</thinking>\n```json\n正文\n```',
    "  ```\n正文\n```  ",
    "<ThinkBlock>隐藏</Think>正文",
])
def test_clean_output(text):
    assert clean_output(text) == "正文"
