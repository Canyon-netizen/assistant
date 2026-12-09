"""通过官方 Codex App Server 进行临时对话和本机账号管理。"""
from __future__ import annotations

import atexit
import json
import os
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from queue import Empty, Queue
from typing import Any, Dict, Generator, List
from urllib.parse import urlsplit

from core import cli_agents as cli
from core.async_stream import supported_kwargs
from core.codex_trace import CodexTurnTracer

_POLL = 0.05
_RPC_TIMEOUT = 8.0
_INTERRUPT_TIMEOUT = 1.0
_LOGIN_TTL = 900.0
_LOGIN_RESULT_TTL = 300.0
_DELTAS = {
    "item/agentMessage/delta": "text",
    "item/reasoning/summaryTextDelta": "thinking",
    "item/reasoning/textDelta": "thinking",
}
_APPROVALS = {
    "item/commandExecution/requestApproval",
    "item/fileChange/requestApproval",
}


class CodexAppServerError(RuntimeError):
    """供调用方展示的受控错误，不携带子进程或服务端诊断信息。"""


class _Cancelled(Exception):
    pass


def _string(value):
    return value if isinstance(value, str) else ""


def _object(value):
    return value if isinstance(value, dict) else {}


class _CodexAppServerWorker:
    def __init__(self, binary):
        self.binary = binary
        self.incoming = Queue()
        self.outgoing = Queue()
        self.failed = threading.Event()
        self._close_lock = threading.Lock()
        self._closed = False
        self._threads = []
        self._request_id = 0
        self._initialized = False
        self.proc = None
        self.directory = None
        try:
            self.directory = tempfile.TemporaryDirectory(prefix="ra_codex_app_")
            self.proc = subprocess.Popen(
                [binary, "app-server", "--listen", "stdio://"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=self.directory.name, env=cli.build_agent_env("codex_cli"),
                start_new_session=(os.name != "nt"),
            )
            for stream, target in ((self.proc.stdout, self._read), (self.proc.stdin, self._write)):
                thread = threading.Thread(target=target, args=(stream,), daemon=True)
                thread.start()
                self._threads.append(thread)
        except (OSError, RuntimeError, ValueError):
            self.close()
            raise CodexAppServerError("无法启动 Codex App Server") from None

    def _read(self, stream):
        try:
            with stream:
                for line in stream:
                    message = cli._json_object(line)
                    if message and ("method" not in message or isinstance(message["method"], str)):
                        self.incoming.put(message)
        except (OSError, ValueError):
            pass
        finally:
            self.failed.set()
            self.incoming.put(None)

    def _write(self, stream):
        try:
            with stream:
                while (data := self.outgoing.get()) is not None:
                    stream.write(data)
                    stream.flush()
        except (OSError, ValueError):
            self.failed.set()
            self.incoming.put(None)

    def alive(self):
        return not self.failed.is_set() and self.proc.poll() is None

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self.failed.set()
            self.incoming.put(None)
            self.outgoing.put(None)
            if self.proc is not None:
                with suppress(OSError):
                    cli._kill_process_group(self.proc)
                with suppress(OSError, subprocess.TimeoutExpired):
                    self.proc.wait(timeout=1)
                for thread in self._threads:
                    thread.join(timeout=0.25)
                for stream in (self.proc.stdout, self.proc.stdin)[len(self._threads):]:
                    with suppress(OSError):
                        stream.close()
            if self.directory is not None:
                with suppress(OSError):
                    self.directory.cleanup()

    def send(self, **message):
        try:
            data = (json.dumps({"jsonrpc": "2.0", **message}, allow_nan=False) + "\n").encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            raise CodexAppServerError("Codex 请求参数无效") from None
        self.outgoing.put(data)

    def receive(self, deadline, cancelled=lambda: False):
        while not cancelled():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("等待 Codex App Server 响应超时")
            try:
                message = self.incoming.get(timeout=min(_POLL, remaining))
            except Empty:
                if self.failed.is_set():
                    raise CodexAppServerError("Codex App Server 连接已断开") from None
                continue
            if message is None:
                raise CodexAppServerError("Codex App Server 连接已断开")
            return message
        raise _Cancelled

    def deny(self, message):
        if message["method"] in _APPROVALS:
            self.send(id=message["id"], result={"decision": "decline"})
        else:
            self.send(id=message["id"], error={"code": -32601, "message": "此请求未经授权"})

    def request(self, method, params, deadline, cancelled=lambda: False, *, deferred=None):
        self._request_id += 1
        request_id = self._request_id
        self.send(id=request_id, method=method, params=params)
        while True:
            message = self.receive(deadline, cancelled)
            if "method" not in message and message.get("id") == request_id:
                result = message.get("result")
                if not message.get("error") and isinstance(result, dict):
                    return result
                prefix = f"Codex {method} 请求失败"
                if method in ("thread/start", "turn/start"):
                    detail, _ = cli._format_codex_failure(prefix, message.get("error"))
                    raise CodexAppServerError(detail)
                raise CodexAppServerError(prefix)
            if deferred is not None and "method" in message and (
                "id" not in message or message["method"] == "item/tool/call"
            ):
                deferred.append(message)
            elif "method" in message and "id" in message:
                self.deny(message)

    def initialize(self, deadline, cancelled=lambda: False):
        if not self._initialized:
            self.request("initialize", {
                "clientInfo": {"name": "research-assistant", "version": "1.0"},
                "capabilities": {"experimentalApi": True},
            }, min(deadline, time.monotonic() + _RPC_TIMEOUT), cancelled)
            self.send(method="initialized")
            self._initialized = True

    def interrupt(self, thread_id, turn_id):
        deadline = time.monotonic() + _INTERRUPT_TIMEOUT
        try:
            self.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, deadline)
            # 调用方停止后回收此进程，避免未结束的事件进入下一轮。
        except (CodexAppServerError, TimeoutError):
            pass

    def unsubscribe(self, thread_id):
        try:
            self.request("thread/unsubscribe", {"threadId": thread_id}, time.monotonic() + _INTERRUPT_TIMEOUT)
        except (CodexAppServerError, TimeoutError):
            # 兼容缺少 thread/unsubscribe 的版本，以退出进程释放临时线程。
            self.failed.set()


def _chunk(**fields):
    return {"text": "", "thinking": "", "done": False, **fields}


def _reply_tool(worker, request_id, ok, output):
    worker.send(id=request_id, result={
        "success": ok, "contentItems": [{"type": "inputText", "text": output}],
    })


def _tool_call(worker, message, allowed_tools, executor, deadline, cancelled):
    params = _object(message.get("params"))
    name = _string(params.get("tool"))
    namespace = _string(params.get("namespace"))
    args = params.get("arguments")
    if isinstance(args, str):
        args = cli._json_object(args)
    request_id = message["id"]
    if not callable(executor) or (namespace, name) not in allowed_tools or not isinstance(args, dict):
        _reply_tool(worker, request_id, False, "动态工具不可用或参数无效")
        return

    call_id = _string(params.get("callId"))
    result = Queue(maxsize=1)
    tool_cancel = threading.Event()

    def execute():
        try:
            remaining = deadline - time.monotonic()
            if tool_cancel.is_set() or remaining <= 0:
                result.put((False, "动态工具已停止"))
                return
            options = supported_kwargs(executor, {"cancel_event": tool_cancel, "timeout": remaining})
            success, value = executor(name, args, **options)
            result.put((bool(success), str(value)))
        except BaseException:
            result.put((False, "动态工具执行失败"))

    try:
        yield _chunk(tool_event={"phase": "start", "call_id": call_id, "tool": name, "arguments": args})
        if cancelled():
            raise _Cancelled
        started = time.monotonic()
        if started >= deadline:
            raise TimeoutError("等待 Codex 动态工具超时")
        threading.Thread(target=execute, daemon=True).start()
        while not cancelled():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("等待 Codex 动态工具超时")
            try:
                ok, output = result.get(timeout=min(_POLL, remaining))
                break
            except Empty:
                if not worker.alive():
                    raise CodexAppServerError("Codex App Server 连接已断开") from None
        else:
            raise _Cancelled
        if cancelled():
            raise _Cancelled
        if time.monotonic() >= deadline:
            raise TimeoutError("等待 Codex 动态工具超时")
    except (GeneratorExit, _Cancelled, CodexAppServerError, TimeoutError):
        # 释放服务端正在等待的工具请求，再由回合收尾发送中断。
        tool_cancel.set()
        if worker.alive():
            _reply_tool(worker, request_id, False, "动态工具已停止")
        raise
    _reply_tool(worker, request_id, ok, output)
    yield _chunk(tool_event={
        "phase": "end", "call_id": call_id, "tool": name, "ok": ok,
        "summary": output[:240], "duration_ms": round((time.monotonic() - started) * 1000),
    })


def _usage(payload):
    stats = _object(payload)
    # 一个临时线程只跑一轮。动态工具可能触发多次模型调用，total 包含整轮。
    for counts in (stats.get("total"), stats.get("last")):
        if not isinstance(counts, dict):
            continue
        raw = dict(counts, reasoning_tokens=counts.get("reasoningOutputTokens", 0))
        usage = cli._exact_cli_usage("codex_cli", raw)
        if usage is not None:
            cached = counts.get("cachedInputTokens")
            if type(cached) is int and cached >= 0:
                usage.update(cache_read_tokens=cached, prompt_tokens_details={"cached_tokens": cached})
            return usage
    return None


def _iter_turn(worker, *, system_prompt, user_prompt, model, effort, dynamic_tools, tool_executor,
               deadline, cancelled):
    params = {
        "ephemeral": True, "approvalPolicy": "never", "sandbox": "read-only",
        "baseInstructions": system_prompt,
    }
    if model:
        params["model"] = model
    if dynamic_tools:
        params["dynamicTools"] = dynamic_tools
    allowed_tools = {
        (_string(tool.get("namespace")), _string(tool.get("name"))) for tool in dynamic_tools or []
        if isinstance(tool, dict) and _string(tool.get("name"))
    }
    thread_id = turn_id = ""
    finished = False
    receipt = {"usage": None, "reported_model": model, "stopReason": "end_turn"}
    try:
        worker.initialize(deadline, cancelled)
        started = worker.request("thread/start", params, min(deadline, time.monotonic() + _RPC_TIMEOUT), cancelled)
        thread = _object(started.get("thread"))
        thread_id = _string(thread.get("id"))
        if not thread_id:
            raise CodexAppServerError("Codex 未返回会话编号")
        receipt["reported_model"] = _string(started.get("model")) or _string(thread.get("model")) or model
        if cancelled():
            raise _Cancelled

        params = {"threadId": thread_id, "input": [{"type": "text", "text": user_prompt}]}
        effort = "xhigh" if effort == "max" else effort
        if effort in ("low", "medium", "high", "xhigh"):
            params.update(effort=effort, summary="auto")
        elif effort not in ("off", "none"):
            params["summary"] = "auto"
        deferred = []
        cancel_deadline = None

        def start_cancelled():
            nonlocal cancel_deadline
            if cancelled() and cancel_deadline is None:
                # 等待在途响应提供 turnId，随后发送正式中断请求。
                cancel_deadline = time.monotonic() + _INTERRUPT_TIMEOUT
            return cancel_deadline is not None and time.monotonic() >= cancel_deadline

        started = worker.request("turn/start", params, min(deadline, time.monotonic() + _RPC_TIMEOUT),
                                 start_cancelled, deferred=deferred)
        turn_id = _string(_object(started.get("turn")).get("id"))
        if not turn_id:
            raise CodexAppServerError("Codex 未返回回合编号")
        early_events = iter(deferred)
        streamed_text = False
        tracer = CodexTurnTracer(thread_id=thread_id, turn_id=turn_id, model=receipt["reported_model"])
        while not cancelled():
            message = next(early_events, None)
            if message is None:
                message = worker.receive(deadline, cancelled)
            method = message.get("method")
            params = _object(message.get("params"))
            in_turn = (
                params.get("threadId", thread_id) == thread_id
                and params.get("turnId", turn_id) == turn_id
            )
            if "id" in message:
                if method == "item/tool/call" and in_turn:
                    yield from _tool_call(worker, message, allowed_tools, tool_executor, deadline, cancelled)
                elif method is not None:
                    worker.deny(message)
            elif not in_turn:
                continue
            elif method in _DELTAS and (delta := _string(params.get("delta"))):
                field = _DELTAS[method]
                streamed_text |= field == "text"
                if field == "thinking":
                    tracer.note_reasoning_delta(params.get("itemId"))
                yield _chunk(**{field: delta})
            elif method == "thread/tokenUsage/updated":
                receipt["usage"] = _usage(params.get("tokenUsage")) or receipt["usage"]
            elif method == "model/rerouted":
                receipt["reported_model"] = _string(params.get("toModel")) or receipt["reported_model"]
                if ev := tracer.handle(method, params):
                    yield _chunk(**ev)
            elif method == "turn/completed":
                turn = _object(params.get("turn"))
                if turn.get("id", turn_id) != turn_id:
                    continue
                finished = True
                if turn.get("status") in ("interrupted", "cancelled"):
                    receipt["stopReason"] = "cancelled"
                elif turn.get("status") != "completed" or turn.get("error"):
                    detail, _ = cli._format_codex_failure("Codex 对话生成失败", turn.get("error"))
                    raise CodexAppServerError(detail)
                else:
                    if reasoning_fallback := tracer.extract_turn_reasoning(turn.get("items")):
                        yield _chunk(thinking=reasoning_fallback)
                    if not streamed_text:
                        for item in turn.get("items") or []:
                            if isinstance(item, dict) and item.get("type") == "agentMessage":
                                if text := _string(item.get("text")):
                                    yield _chunk(text=text)
                return receipt
            elif ev := tracer.handle(method, params):
                yield _chunk(**ev)
        raise _Cancelled
    except _Cancelled:
        return dict(receipt, stopReason="cancelled")
    finally:
        if finished:
            worker.unsubscribe(thread_id)
        else:
            if turn_id and worker.alive():
                worker.interrupt(thread_id, turn_id)
            worker.failed.set()


class CodexAppServerPool:
    """每个进程串行服务独立临时线程，空闲到期后自动回收。"""

    def __init__(self, max_workers=2, idle_ttl=300.0):
        if max_workers < 1 or idle_ttl < 0:
            raise ValueError("Codex 进程池参数无效")
        self._max_workers = max_workers
        self._idle_ttl = idle_ttl
        self._condition = threading.Condition()
        self._workers = {}
        self._retiring = set()
        self._closed = False
        self._reaper = None

    def _discard(self, worker):
        worker.close()
        with self._condition:
            self._workers.pop(worker, None)
            self._retiring.discard(worker)
            self._condition.notify_all()

    def _reap(self):
        while True:
            with self._condition:
                if self._closed or not self._workers:
                    self._reaper = None
                    return
                idle = [(expiry, worker) for worker, expiry in self._workers.items() if expiry is not None]
                if not idle:
                    self._condition.wait()
                    continue
                expiry, worker = min(idle, key=lambda entry: (entry[1].alive(), entry[0]))
                remaining = expiry - time.monotonic()
                if worker.alive() and remaining > 0:
                    self._condition.wait(min(remaining, 1.0))
                    continue
                self._workers[worker] = None
            self._discard(worker)

    def _acquire(self, binary, deadline, cancelled):
        while not cancelled():
            with self._condition:
                if self._closed:
                    raise CodexAppServerError("Codex 进程池已关闭")
                now = time.monotonic()
                if deadline <= now:
                    raise TimeoutError("等待 Codex 进程超时")
                idle = [worker for worker, expiry in self._workers.items() if expiry is not None]
                for worker in idle:
                    if worker.binary == binary and worker.alive() and self._workers[worker] > now:
                        self._workers[worker] = None
                        return worker
                if len(self._workers) < self._max_workers:
                    worker = _CodexAppServerWorker(binary)
                    self._workers[worker] = None
                    return worker
                if not idle:
                    self._condition.wait(min(_POLL, deadline - now))
                    continue
                worker = idle[0]
                self._workers[worker] = None
            self._discard(worker)
        raise _Cancelled

    def _release(self, worker):
        with self._condition:
            if not self._closed and worker not in self._retiring and worker.alive():
                self._workers[worker] = time.monotonic() + self._idle_ttl
                if self._reaper is None:
                    self._reaper = threading.Thread(target=self._reap, daemon=True)
                    self._reaper.start()
                self._condition.notify_all()
                return
        self._discard(worker)

    def iter_turn(self, binary, *, system_prompt, user_prompt, model="", effort=None, dynamic_tools=None,
                  tool_executor=None, timeout=240, stream_control=None, cancel_event=None):
        deadline = time.monotonic() + timeout

        def cancelled():
            return cli._is_cancelled(cancel_event, stream_control)

        try:
            worker = self._acquire(binary, deadline, cancelled)
        except _Cancelled:
            return {"stopReason": "cancelled", "usage": None, "reported_model": model}
        try:
            return (yield from _iter_turn(
                worker, system_prompt=system_prompt, user_prompt=user_prompt, model=model, effort=effort,
                dynamic_tools=dynamic_tools, tool_executor=tool_executor, deadline=deadline, cancelled=cancelled,
            ))
        finally:
            self._release(worker)

    def invalidate(self):
        """认证变更后新对话重新读取认证，正在生成的回合正常收尾。"""
        with self._condition:
            idle = [worker for worker, expiry in self._workers.items() if expiry is not None]
            self._retiring.update(self._workers)
            for worker in idle:
                self._workers[worker] = None
        for worker in idle:
            self._discard(worker)

    def close(self):
        with self._condition:
            self._closed = True
            workers = list(self._workers)
            self._condition.notify_all()
        for worker in workers:
            self._discard(worker)


_POOL = CodexAppServerPool()


def get_codex_app_server_pool() -> CodexAppServerPool:
    return _POOL


def iter_codex_app_server_turn(binary, *, system_prompt, user_prompt, model="", effort=None,
                              dynamic_tools=None, tool_executor=None, timeout=240, stream_control=None,
                              cancel_event=None) -> Generator[Dict[str, Any], None, Dict[str, Any]]:
    return (yield from get_codex_app_server_pool().iter_turn(
        binary, system_prompt=system_prompt, user_prompt=user_prompt, model=model, effort=effort,
        dynamic_tools=dynamic_tools, tool_executor=tool_executor, timeout=timeout,
        stream_control=stream_control, cancel_event=cancel_event,
    ))


def _find_binary(binary):
    binary = binary or cli.find_agent_binary("codex_cli")
    if not binary:
        raise CodexAppServerError("本机未安装 Codex CLI")
    return binary


@contextmanager
def _auth_worker(binary, deadline):
    worker = _CodexAppServerWorker(_find_binary(binary))
    try:
        worker.initialize(deadline)
        yield worker
    finally:
        worker.close()


def _account(result):
    value = _object(result.get("account"))
    if not _string(value.get("type")):
        return None
    account = {"type": value["type"]}
    for key in ("email", "planType"):
        if isinstance(value.get(key), str):
            account[key] = value[key]
    return account


def read_openai_account(binary=None, *, refresh=False, timeout=8.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    with _auth_worker(binary, deadline) as worker:
        result = worker.request("account/read", {"refreshToken": bool(refresh)}, deadline)
    return {
        "account": _account(result),
        "requiresOpenaiAuth": result.get("requiresOpenaiAuth") is True,
        "userId": _string(result.get("userId")) or None,
    }


def list_openai_models(binary=None, *, timeout=8.0) -> List[str]:
    deadline = time.monotonic() + timeout
    with _auth_worker(binary, deadline) as worker:
        result = worker.request("model/list", {}, deadline)
        names = []
        cursors = set()
        while True:
            data = result.get("data")
            if not isinstance(data, list):
                raise CodexAppServerError("Codex 未返回模型清单")
            for entry in data:
                if isinstance(entry, dict) and (name := _string(entry.get("id")) or _string(entry.get("model"))):
                    names.append(name)
            cursor = _string(result.get("nextCursor"))
            if not cursor or cursor in cursors:
                return list(dict.fromkeys(names))
            cursors.add(cursor)
            result = worker.request("model/list", {"cursor": cursor}, deadline)


@dataclass
class _LoginSession:
    worker: _CodexAppServerWorker | None
    expires: float
    status: str = "pending"
    error: str = ""
    account: Dict[str, Any] | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)

    def snapshot(self):
        account = self.account.copy() if self.account is not None else None
        return {"status": self.status, "error": self.error, "account": account}


_LOGIN_SESSIONS: dict[str, _LoginSession] = {}
_LOGIN_LOCK = threading.Lock()
_AUTH_CHANGE_LOCK = threading.Lock()
_LOGIN_MODES = {"browser": "chatgpt", "device_code": "chatgptDeviceCode"}


def _prune_login_sessions():
    now = time.monotonic()
    for login_id, session in list(_LOGIN_SESSIONS.items()):
        if session.done.is_set() and session.expires <= now:
            del _LOGIN_SESSIONS[login_id]


def _login_notification(message, login_id):
    if message.get("method") == "account/login/completed" and "id" not in message:
        params = _object(message.get("params"))
        if params.get("loginId") == login_id:
            return params
    return None


def _watch_login(login_id, session, deferred):
    worker = session.worker
    status, error, account = "failed", "Codex 登录连接已断开", None
    try:
        completion = None
        try:
            while completion is None:
                message = next(deferred, None) or worker.receive(session.expires, session.cancel.is_set)
                completion = _login_notification(message, login_id)
                if "method" in message and "id" in message:
                    worker.deny(message)
        except (_Cancelled, TimeoutError) as exc:
            timed_out = isinstance(exc, TimeoutError)
            status, error = ("failed", "Codex 登录已超时") if timed_out else ("cancelled", "")
            messages = []
            deadline = time.monotonic() + _INTERRUPT_TIMEOUT
            response = worker.request("account/login/cancel", {"loginId": login_id},
                                      deadline, deferred=messages)
            if response.get("status") in ("canceled", "cancelled"):
                return
            completion = next(
                (notice for message in messages if (notice := _login_notification(message, login_id)) is not None),
                None,
            )
            # 授权可能在取消 RPC 到达前刚完成，通知也可能排在取消回执之后。
            while completion is None:
                message = worker.receive(deadline)
                completion = _login_notification(message, login_id)
                if "method" in message and "id" in message:
                    worker.deny(message)
        if completion.get("success") is True:
            status, error = "completed", ""
            get_codex_app_server_pool().invalidate()
            with suppress(CodexAppServerError, TimeoutError):
                account = _account(worker.request("account/read", {"refreshToken": False},
                                                  time.monotonic() + _RPC_TIMEOUT))
        else:
            status, error = "failed", "OpenAI 登录未完成"
    except (CodexAppServerError, TimeoutError):
        pass
    finally:
        worker.close()
        with _LOGIN_LOCK:
            session.worker = None
            session.status, session.error, session.account = status, error, account
            session.expires = time.monotonic() + _LOGIN_RESULT_TTL
            session.done.set()


def _is_openai_login_url(url):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (
            parsed.scheme == "https" and parsed.port in (None, 443)
            and parsed.username is None and parsed.password is None
            and (host in ("openai.com", "chatgpt.com") or host.endswith((".openai.com", ".chatgpt.com")))
        )
    except ValueError:
        return False


def start_openai_login(binary=None, *, mode="browser", timeout=15.0) -> Dict[str, Any]:
    if mode not in _LOGIN_MODES:
        raise CodexAppServerError("不支持此 Codex 登录方式")
    with _AUTH_CHANGE_LOCK:
        with _LOGIN_LOCK:
            _prune_login_sessions()
            if any(not entry.done.is_set() for entry in _LOGIN_SESSIONS.values()):
                raise CodexAppServerError("已有 Codex 登录正在进行")
        deadline = time.monotonic() + timeout
        worker = _CodexAppServerWorker(_find_binary(binary))
        login_id = ""
        started = False
        try:
            worker.initialize(deadline)
            messages = []
            login_type = _LOGIN_MODES[mode]
            result = worker.request("account/login/start", {"type": login_type}, deadline, deferred=messages)
            login_id = _string(result.get("loginId"))
            auth_url = _string(result.get("authUrl"))
            verification_url = _string(result.get("verificationUrl"))
            user_code = _string(result.get("userCode"))
            login_details_valid = (
                _is_openai_login_url(auth_url) if mode == "browser"
                else _is_openai_login_url(verification_url) and bool(user_code)
            )
            if not login_id or result.get("type") != login_type or not login_details_valid:
                raise CodexAppServerError("Codex 未返回有效的登录信息")
            session = _LoginSession(worker, time.monotonic() + _LOGIN_TTL)
            with _LOGIN_LOCK:
                _LOGIN_SESSIONS[login_id] = session
                monitor = threading.Thread(target=_watch_login, args=(login_id, session, iter(messages)), daemon=True)
                monitor.start()
                started = True
            return {
                "login_id": login_id, "type": login_type,
                "auth_url": auth_url if mode == "browser" else "",
                "user_code": user_code if mode == "device_code" else "",
                "verification_url": verification_url if mode == "device_code" else "",
            }
        finally:
            if not started:
                worker.close()


def poll_openai_login(login_id: str) -> Dict[str, Any]:
    with _LOGIN_LOCK:
        _prune_login_sessions()
        if session := _LOGIN_SESSIONS.get(login_id):
            return session.snapshot()
    return {"status": "not_found", "error": "", "account": None}


def cancel_openai_login(login_id: str) -> Dict[str, Any]:
    with _LOGIN_LOCK:
        _prune_login_sessions()
        session = _LOGIN_SESSIONS.get(login_id)
        if session is None:
            return {"status": "not_found", "error": "", "account": None}
        session.cancel.set()
    session.done.wait(_RPC_TIMEOUT + _INTERRUPT_TIMEOUT + 2)
    return poll_openai_login(login_id)


def logout_openai_account(binary=None, *, timeout=8.0) -> Dict[str, Any]:
    with _AUTH_CHANGE_LOCK:
        deadline = time.monotonic() + timeout
        with _LOGIN_LOCK:
            active = [entry for entry in _LOGIN_SESSIONS.values() if not entry.done.is_set()]
            for session in active:
                session.cancel.set()
        for session in active:
            if not session.done.wait(max(0, deadline - time.monotonic())):
                raise TimeoutError("等待 Codex 登录停止超时")
        with _auth_worker(binary, deadline) as worker:
            worker.request("account/logout", {}, deadline)
            get_codex_app_server_pool().invalidate()
            with _LOGIN_LOCK:
                for session in _LOGIN_SESSIONS.values():
                    session.account = None
            result = worker.request("account/read", {"refreshToken": False}, deadline)
            return {"account": _account(result), "requiresOpenaiAuth": result.get("requiresOpenaiAuth") is True}


def close_codex_app_server_pool():
    _POOL.close()
    with _LOGIN_LOCK:
        sessions = list(_LOGIN_SESSIONS.values())
        _LOGIN_SESSIONS.clear()
    for session in sessions:
        if worker := session.worker:
            worker.close()


atexit.register(close_codex_app_server_pool)
