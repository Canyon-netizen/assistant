"""共享模型调用：关闭思考、重试、逐次记账与运行预算。"""
from __future__ import annotations

import re
import socket
import threading
import time
import urllib.error
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4

from core.records import RunEvent
from mcp_server.state import connect_state, write_event


class BudgetExceeded(RuntimeError):
    """本次运行的累计 token 已达到预算。"""


def _retryable(error) -> bool:
    match = re.match(r"^HTTP (\d{3}) @", str(error))
    return bool(match and (int(match[1]) == 429 or 500 <= int(match[1]) <= 599)) or isinstance(
        error, (TimeoutError, socket.timeout, urllib.error.URLError, ConnectionError))


class Caller:
    """请求可并发；计数和短连接写事件共用一把锁。"""

    def __init__(self, client, state_path, run_id, *, budget_tokens,
                 actor="recommend", sleep=time.sleep):
        self.client = client
        self.state_path = state_path
        self.run_id = run_id
        self.budget_tokens = budget_tokens
        self.actor = actor
        self.sleep = sleep
        self._lock = threading.Lock()
        self._used_tokens = 0
        self._calls = 0

    @property
    def used_tokens(self):
        with self._lock:
            return self._used_tokens

    @property
    def calls(self):
        with self._lock:
            return self._calls

    def call(self, name, system, user, *, max_tokens, temperature=0.2, codex_effort=None,
             retry_transient=True, stream_control=None) -> dict:
        max_attempts = 3 if retry_transient else 1
        options = dict(temperature=temperature, thinking=False, max_tokens=max_tokens)
        if codex_effort is not None and getattr(self.client, "provider", "") == "codex_cli":
            options["reasoning_effort"] = codex_effort
        for attempt in range(1, max_attempts + 1):
            if stream_control is not None:
                stream_control.check()
            with self._lock:
                if self._used_tokens >= self.budget_tokens:
                    raise BudgetExceeded(f"模型调用预算已用完：{self._used_tokens}/{self.budget_tokens} token")
            # 闸门检查后放锁；已在途的并发请求可以使最终用量超过预算。
            started = time.monotonic()
            text, truncated, usage = "", False, {}
            pieces = []
            error = None
            try:
                if hasattr(self.client, "iter_chat_full"):
                    stream_options = dict(options)
                    if stream_control is not None and getattr(self.client, "supports_stream_control", False):
                        stream_options["stream_control"] = stream_control
                    for event in self.client.iter_chat_full(system, user, **stream_options):
                        if event.get("text"):
                            pieces.append(event["text"])
                        if event.get("done"):
                            truncated = bool(event.get("truncated", False))
                            usage = event.get("usage") or {}
                    text = "".join(pieces)
                else:
                    result = self.client.chat_full(system, user, **options)
                    text = result.get("text") or ""
                    truncated = bool(result.get("truncated", False))
            except Exception as exc:
                error = exc
                # 流中途失败时仍保留已收到的正文用于估算。
                text = "".join(pieces)

            retryable = error is not None and _retryable(error)
            status = "ok" if error is None else "infra_error" if retryable else "task_error"
            tokens_in = tokens_out = tokens_reasoning = tokens_cached = None
            tags = [self.client.model]
            if usage.get("available"):
                tokens_in = usage.get("prompt_tokens")
                tokens_out = usage.get("completion_tokens")
                tokens_reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
                tokens_cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                # completion_tokens 已含思考，不再加 tokens_reasoning。
                used = (tokens_in or 0) + (tokens_out or 0)
            elif error is not None and not pieces:
                # 无 usage 且失败前未收到正文：请求未处理或被拒绝，不扣预算。
                used = 0
                tags.append("not_billed")
            else:
                # 成功但无 usage 按字数估算；流中途失败且已有正文也估算，
                # 因为服务端可能已计费。只有思考或空事件不算收到正文。
                used = (len(system) + len(user) + len(text)) // 2
                tags.append("usage_estimated")
            event = RunEvent(
                event_id=uuid4().hex, run_id=self.run_id,
                ts=datetime.now(timezone.utc).isoformat(), actor=self.actor,
                kind="llm_call", name=name, status=status,
                error=None if error is None else f"{type(error).__name__}: {error}"[:300],
                tokens_in=tokens_in, tokens_cached=tokens_cached,
                tokens_out=tokens_out, tokens_reasoning=tokens_reasoning,
                latency_ms=int((time.monotonic() - started) * 1000), tags=tags)
            with self._lock:
                with closing(connect_state(self.state_path)) as conn:
                    write_event(conn, event)
                self._used_tokens += used
                self._calls += int(error is None)
            if stream_control is not None:
                stream_control.check()
            if error is None:
                return {"text": text, "truncated": truncated,
                        "tokens_in": tokens_in, "tokens_out": tokens_out}
            if not retryable or attempt == max_attempts:
                if retryable:
                    # 基础设施错误已用尽重试，供上层识别，避免重复重试或拆批。
                    error.infra_error = True
                raise error
            self.sleep(2 * attempt)


def clean_output(text) -> str:
    """沿用 D invokeOne 的思考块与首尾围栏清洗，兼容 thinking 标签。"""
    text = re.sub(r"<think(?:ing)?(?:block)?\b[^>]*>.*?</(?:think|thinking|thinkblock|thinkingblock)\s*>",
                  "", text, flags=re.IGNORECASE | re.DOTALL)
    text = text.strip()
    text = re.sub(r"^```(?:markdown|json)?\s*", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s*```\s*$", "", text).strip()
