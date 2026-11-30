"""MiniMax Code 的常驻 ACP 进程、独立会话及原始搜索结果。"""
from __future__ import annotations

import atexit
import json
import math
import os
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import closing, suppress
from queue import Empty, Queue
from urllib.parse import unquote, urlsplit

from core import cli_agents as cli

_WEB_TOOLS = ("web_search", "web_fetch")
_POLL_INTERVAL = 0.05


class _Cancelled(Exception):
    pass


def _model_option(config, model, thinking):
    provider, _, name = model.rpartition("/")
    provider = provider or "minimax"
    for option in config:
        if option.get("id") != "model":
            continue
        variants = {}
        for entry in option.get("options", []):
            value = entry.get("value")
            if not isinstance(value, str):
                continue
            fields = value.split(":", 4)
            if len(fields) < 4 or fields[0] != "m":
                continue
            if (unquote(fields[1]).lower(), unquote(fields[2]).lower()) != (provider.lower(), name.lower()):
                continue
            variants[unquote(fields[4]) if len(fields) == 5 else None] = value
        if name.lower() == "minimax-m3.1-flash":
            return variants.get("thinking")
        if thinking is not None:
            preferred = variants.get("thinking" if thinking else "")
            if preferred:
                return preferred
        current = option.get("currentValue")
        if current in variants.values():
            return current
        return next(iter(variants.values()), None)
    return None


class _ACPWorker:
    """一个进程同一时间只服务一个会话，管道线程让等待可取消。"""

    def __init__(self, binary):
        self.binary = binary
        self.directory = tempfile.TemporaryDirectory(prefix="ra_minimax_acp_")
        self.incoming = Queue()
        self.outgoing = Queue()
        self.failed = threading.Event()
        self.request_id = 0
        self.initialized = False
        self.prompt_cancel_sent = False
        self.proc = None
        self.threads = []
        try:
            cli._stagger_minimax_launch()
            self.proc = subprocess.Popen(
                [binary, "acp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, cwd=self.directory.name,
                env=cli.build_agent_env("minimax_code"), start_new_session=(os.name != "nt"),
            )
            for target in (self._read, self._write):
                thread = threading.Thread(target=target, daemon=True)
                thread.start()
                self.threads.append(thread)
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            with self.proc.stdout as stream:
                for line in stream:
                    self.incoming.put(line)
        except OSError:
            pass
        finally:
            self.failed.set()
            self.incoming.put(None)

    def _write(self):
        try:
            with self.proc.stdin as stream:
                while (line := self.outgoing.get()) is not None:
                    stream.write(line)
                    stream.flush()
        except OSError:
            self.failed.set()
            self.incoming.put(None)

    def alive(self):
        return not self.failed.is_set() and self.proc.poll() is None

    def close(self):
        self.failed.set()
        self.outgoing.put(None)
        if self.proc is not None:
            with suppress(OSError):
                cli._kill_process_group(self.proc)
            with suppress(OSError, subprocess.TimeoutExpired):
                self.proc.wait(timeout=1)
            for thread in self.threads:
                thread.join(timeout=0.25)
            for stream in (self.proc.stdout, self.proc.stdin)[len(self.threads):]:
                with suppress(OSError):
                    stream.close()
        self.directory.cleanup()

    def _send(self, message):
        self.outgoing.put((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode("utf-8"))

    def _cancel_prompt(self, session_id):
        if not self.prompt_cancel_sent:
            self._send({"method": "session/cancel", "params": {"sessionId": session_id}})
            self.prompt_cancel_sent = True

    def _permission(self, message, session_id, allow_web_search):
        params = message.get("params")
        outcome = {"outcome": "cancelled"}
        if (
            allow_web_search and session_id and isinstance(params, dict)
            and params.get("sessionId") == session_id
            and message["method"] == "session/request_permission"
            and isinstance(params.get("toolCall"), dict)
            and params["toolCall"].get("name") in _WEB_TOOLS
            and isinstance(params.get("options"), list)
        ):
            for option in params["options"]:
                if (isinstance(option, dict) and option.get("kind") == "allow_once"
                        and isinstance(option.get("optionId"), str)):
                    outcome = {"outcome": "selected", "optionId": option["optionId"]}
                    break
        self._send({"id": message["id"], "result": {"outcome": outcome}})

    def _exchange(self, method, params, deadline, cancelled, *, allow_web_search=False):
        if cancelled():
            raise _Cancelled
        if time.monotonic() >= deadline:
            raise TimeoutError(f"MiniMax ACP {method} 超时")
        self.request_id += 1
        request_id = self.request_id
        session_id = params.get("sessionId")
        self._send({"id": request_id, "method": method, "params": params})
        cancel_deadline = None
        while True:
            now = time.monotonic()
            if cancel_deadline is None and cancelled():
                if method != "session/prompt":
                    raise _Cancelled
                self._cancel_prompt(session_id)
                cancel_deadline = now + 0.75
            remaining = (cancel_deadline or deadline) - now
            if remaining <= 0:
                if cancel_deadline is not None:
                    self.failed.set()
                    raise _Cancelled
                raise TimeoutError(f"MiniMax ACP {method} 超时")
            try:
                line = self.incoming.get(timeout=min(_POLL_INTERVAL, remaining))
            except Empty:
                continue
            if line is None:
                if cancel_deadline is not None:
                    raise _Cancelled
                raise RuntimeError(f"MiniMax ACP {method} 管道已关闭")
            message = cli._json_object(line)
            if not message or message.get("jsonrpc") != "2.0":
                raise RuntimeError(f"MiniMax ACP {method} 收到无效的 JSON-RPC 消息")
            if "method" in message and "id" in message:
                self._permission(message, session_id, allow_web_search and cancel_deadline is None)
            elif message.get("id") == request_id:
                if cancel_deadline is not None:
                    raise _Cancelled
                if "error" in message:
                    error = message["error"]
                    code = error.get("code") if isinstance(error, dict) else None
                    raise RuntimeError(f"MiniMax ACP {method} 失败（错误码 {code if type(code) is int else '未知'}）")
                result = message.get("result")
                if not isinstance(result, dict):
                    raise RuntimeError(f"MiniMax ACP {method} 缺少结果")
                return result
            elif method == "session/prompt" and message.get("method") == "session/update" and cancel_deadline is None:
                update = message.get("params") or {}
                if session_id and update.get("sessionId") == session_id and isinstance(update.get("update"), dict):
                    yield update["update"]

    def iter_prompt(self, prompt, *, cwd, deadline, model, thinking, effort, cancelled, allow_web_search):
        sid = None
        pending_prompt = False
        try:
            if not self.initialized:
                result = yield from self._exchange("initialize", {
                    "protocolVersion": 1, "clientCapabilities": {},
                    "clientInfo": {"name": "research-assistant", "version": "1.0"},
                }, min(deadline, time.monotonic() + 8), cancelled)
                if result.get("protocolVersion") != 1:
                    raise RuntimeError("MiniMax ACP 协议版本不受支持")
                self.initialized = True
            session = yield from self._exchange(
                "session/new", {"cwd": cwd, "mcpServers": []},
                min(deadline, time.monotonic() + 5), cancelled,
            )
            sid = session.get("sessionId")
            if not isinstance(sid, str) or not sid:
                raise RuntimeError("MiniMax ACP 缺少 sessionId")
            config = {"permissionMode": "default"}
            if model:
                value = _model_option(session.get("configOptions", []), model, thinking)
                if value is None:
                    raise RuntimeError("MiniMax ACP 未提供请求的模型配置")
                config["model"] = value
            if effort is not None:
                config["thinkingEffort"] = effort
            for key, value in config.items():
                yield from self._exchange("session/set_config_option", {
                    "sessionId": sid, "configId": key, "value": value,
                }, min(deadline, time.monotonic() + 5), cancelled)
            self.prompt_cancel_sent = False
            pending_prompt = True
            result = yield from self._prompt(
                sid, prompt, deadline, cancelled, allow_web_search,
            )
            pending_prompt = False
            return result
        except _Cancelled:
            if not sid:
                self.failed.set()
            return {"stopReason": "cancelled"}
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
            self.failed.set()
            raise
        finally:
            if sid and self.proc.poll() is None:
                # 迭代器被调用方关闭时，也要中止正在运行的提示。
                if pending_prompt and not self.failed.is_set():
                    self._cancel_prompt(sid)
                try:
                    for _ in self._exchange(
                        "session/close", {"sessionId": sid}, time.monotonic() + 0.25, lambda: False,
                    ):
                        pass
                except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                    self.failed.set()

    def _prompt(self, sid, prompt, deadline, cancelled, allow_web_search):
        tools = {}
        exchange = self._exchange("session/prompt", {
            "sessionId": sid, "prompt": [{"type": "text", "text": prompt}],
        }, deadline, cancelled, allow_web_search=allow_web_search)
        with closing(exchange):
            while True:
                try:
                    update = next(exchange)
                except StopIteration as done:
                    return done.value
                kind = update.get("sessionUpdate")
                if kind in ("agent_thought_chunk", "agent_message_chunk"):
                    content = update.get("content") or {}
                    delta = content.get("text")
                    if isinstance(delta, str) and delta:
                        key = "thinking" if kind == "agent_thought_chunk" else "text"
                        yield {"text": "", "thinking": "", "done": False, key: delta}
                elif allow_web_search:
                    tool_id = update.get("toolCallId")
                    if kind == "tool_call" and isinstance(tool_id, str):
                        tools[tool_id] = update.get("name")
                    if kind in ("tool_call", "tool_call_update") and update.get("status") == "completed":
                        name = update.get("name") or tools.get(tool_id)
                        if name == "web_search" and "rawOutput" in update:
                            yield {"raw_output": update["rawOutput"]}


class MiniMaxACPPool:
    """按需启动有上限的常驻进程，空闲超时则回收。"""

    def __init__(self, max_workers=4, idle_ttl=300.0):
        self._max_workers = max_workers
        self._idle_ttl = idle_ttl
        self._condition = threading.Condition()
        self._workers = set()
        self._idle = {}
        self._starting = 0
        self._closed = False
        self._reaper = None

    def _reap_idle(self):
        while True:
            with self._condition:
                if self._closed:
                    return
                if not self._idle:
                    self._condition.wait()
                    continue
                worker = min(self._idle, key=self._idle.get)
                remaining = self._idle[worker] - time.monotonic()
                if remaining > 0:
                    self._condition.wait(remaining)
                    continue
                del self._idle[worker]
                self._workers.remove(worker)
                self._condition.notify_all()
            worker.close()

    def _acquire(self, binary, deadline, cancelled):
        while True:
            discarded = None
            with self._condition:
                if cancelled():
                    raise _Cancelled
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("等待 MiniMax ACP 进程超时")
                if self._closed:
                    raise RuntimeError("MiniMax ACP 连接池已关闭")
                for worker, expiry in reversed(self._idle.items()):
                    if not worker.alive() or expiry <= time.monotonic():
                        discarded = worker
                        break
                    if worker.binary == binary:
                        del self._idle[worker]
                        return worker
                if discarded is None and len(self._workers) + self._starting < self._max_workers:
                    self._starting += 1
                    break
                if self._idle:
                    discarded = discarded or next(iter(self._idle))
                    del self._idle[discarded]
                    self._workers.remove(discarded)
                else:
                    self._condition.wait(min(_POLL_INTERVAL, remaining))
            if discarded is not None:
                discarded.close()
        worker = None
        try:
            worker = _ACPWorker(binary)
        finally:
            with self._condition:
                self._starting -= 1
                closed = self._closed
                if worker is not None and not closed:
                    self._workers.add(worker)
                self._condition.notify_all()
        if closed:
            if worker is not None:
                worker.close()
            raise RuntimeError("MiniMax ACP 连接池已关闭")
        return worker

    def _release(self, worker):
        with self._condition:
            if worker not in self._workers:
                return
            if worker.alive() and not self._closed:
                self._idle[worker] = time.monotonic() + self._idle_ttl
                if self._reaper is None:
                    self._reaper = threading.Thread(target=self._reap_idle, daemon=True)
                    self._reaper.start()
                self._condition.notify_all()
                return
            self._workers.remove(worker)
            self._condition.notify_all()
        worker.close()

    def iter_prompt(
        self, binary, prompt, *, timeout=240.0, model="", thinking=None, effort=None,
        cancel_event=None, stream_control=None, allow_web_search=False,
    ):
        deadline = time.monotonic() + timeout

        def cancelled():
            return cli._is_cancelled(cancel_event, stream_control)

        try:
            worker = self._acquire(binary, deadline, cancelled)
        except _Cancelled:
            return {"stopReason": "cancelled"}
        try:
            with tempfile.TemporaryDirectory(prefix="session_", dir=worker.directory.name) as cwd:
                return (yield from worker.iter_prompt(
                    prompt, cwd=cwd, deadline=deadline, model=model, thinking=thinking, effort=effort,
                    cancelled=cancelled, allow_web_search=allow_web_search,
                ))
        finally:
            self._release(worker)

    def close(self):
        with self._condition:
            self._closed = True
            workers = list(self._workers)
            self._workers.clear()
            self._idle.clear()
            self._condition.notify_all()
        for worker in workers:
            worker.close()


_POOL = MiniMaxACPPool()
atexit.register(_POOL.close)


def get_minimax_acp_pool():
    return _POOL


_SEARCH_CACHE: OrderedDict = OrderedDict()
_SEARCH_LOCK = threading.Lock()


def _search_rows(raw):
    if isinstance(raw, str):
        raw = cli._json_object(raw)
    if not isinstance(raw, dict):
        return
    content = raw.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                data = cli._json_object(block.get("text"))
                if data:
                    yield from _search_rows(data)
    rows = raw.get("results")
    if not isinstance(rows, list):
        return
    for item in rows:
        if not isinstance(item, dict):
            continue
        url = item.get("link")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        try:
            if not urlsplit(url).hostname:
                continue
        except ValueError:
            continue
        row = {"url": url}
        for key in ("title", "snippet", "source", "content"):
            value = item.get(key)
            row[key] = value if isinstance(value, str) else ""
        yield row


def minimax_acp_web_search(query: str, max_results: int = 8, timeout: float = 25.0) -> list[dict]:
    """只返回 MiniMax Code 搜索工具回执里的原始条目。"""
    query = query.strip()
    if not query or max_results <= 0 or not math.isfinite(timeout) or timeout <= 0:
        return []
    key = (query.lower(), max_results)
    with _SEARCH_LOCK:
        cached = _SEARCH_CACHE.get(key)
        if cached and cached[0] > time.monotonic():
            _SEARCH_CACHE.move_to_end(key)
            return [row.copy() for row in cached[1]]
    binary = cli.find_agent_binary("minimax_code")
    if not binary:
        return []

    args = json.dumps({"query": query, "count": max_results}, ensure_ascii=False)
    prompt = f"Call only the web_search tool once with these JSON arguments: {args}\nThen immediately reply DONE."
    rows = []
    if cli._minimax_acp_enabled():
        try:
            with closing(_POOL.iter_prompt(
                binary, prompt, effort="low", allow_web_search=True, timeout=timeout,
            )) as events:
                for event in events:
                    rows.extend(_search_rows(event.get("raw_output")))
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
            pass

    if not rows:
        timeout_flag = f"{int(timeout)}s" if float(timeout).is_integer() else f"{math.ceil(timeout * 1000)}ms"
        cmd = [
            binary, "exec", "--input", "-", "--mode", "standard", "--permission", "full",
            "--effort", "low", "--max-steps", "2", "--output-format", "stream-json",
            "--timeout", timeout_flag,
        ]
        try:
            with tempfile.TemporaryDirectory(prefix="ra_minimax_search_") as cwd:
                with cli._PROVIDER_SEMAPHORES["minimax_code"]:
                    cli._stagger_minimax_launch()
                    _, stdout, _, _ = cli._run_subprocess(
                        cmd, prompt=prompt, cwd=cwd, timeout=math.ceil(timeout), provider="minimax_code",
                    )
            for line in stdout.splitlines():
                event = cli._json_object(line)
                if not event or event.get("type") != "item.completed":
                    continue
                item = event.get("item") or {}
                tool = item.get("toolCall") or {}
                if item.get("type") == "tool_call" and tool.get("name") == "web_search":
                    rows.extend(_search_rows(tool.get("output")))
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
            pass

    unique = {row["url"]: row for row in rows}
    results = list(unique.values())[:max_results]
    if results:
        with _SEARCH_LOCK:
            _SEARCH_CACHE[key] = (time.monotonic() + 120.0, [row.copy() for row in results])
            _SEARCH_CACHE.move_to_end(key)
            while len(_SEARCH_CACHE) > 128:
                _SEARCH_CACHE.popitem(last=False)
    return results
