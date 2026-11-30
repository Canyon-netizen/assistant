"""本地 CLI Agent 执行与推理引擎（Claude Code / MiniMax Code / Codex CLI）。

无需配置裸大模型 API Key，直接调用本机已安装并登录的 CLI Agent：
- ``claude_code``  -> ``claude -p``（Claude Code）
- ``minimax_code`` -> ``mcode exec``（MiniMax Code）
- ``codex_cli``    -> ``codex exec``（Codex CLI）

兼容从 Finder 双击打开的 macOS ``.app``：自动补全 ``/opt/homebrew/bin``、
``/usr/local/bin``、``~/.local/bin`` 等路径，确保 shebang ``#!/usr/bin/env node`` 可解析。
"""
from __future__ import annotations

import json
import os
import random
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import nullcontext, suppress
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

_PROVIDER_SEMAPHORES: Dict[str, threading.Semaphore] = {
    # mcode exec 启动/收尾会写本地共享 SQLite 会话库，高并发同时拉起易触发 database is locked
    "minimax_code": threading.Semaphore(2),
}
_MINIMAX_LAUNCH_LOCK = threading.Lock()
_MINIMAX_LAST_LAUNCH = 0.0
_TRANSIENT_LOCK_MARKERS: Tuple[str, ...] = (
    "database is locked",
    "sqlite_busy",
    "retry after the connection recovers",
)


def _is_transient_cli_lock(stdout_s: str, stderr_s: str) -> bool:
    combined = f"{stderr_s}\n{stdout_s}".lower()
    return any(marker in combined for marker in _TRANSIENT_LOCK_MARKERS)


def _stagger_minimax_launch(min_gap_s: float = 0.8) -> None:
    global _MINIMAX_LAST_LAUNCH
    with _MINIMAX_LAUNCH_LOCK:
        now = time.monotonic()
        wait_s = min_gap_s - (now - _MINIMAX_LAST_LAUNCH)
        if wait_s > 0:
            time.sleep(wait_s)
        _MINIMAX_LAST_LAUNCH = time.monotonic()

CLI_AGENT_SPECS: Dict[str, Dict[str, str]] = {
    "claude_code": {
        "binary": "claude",
        "label": "Claude Code",
        "default_model": "claude-code (本地默认)",
        "description": "调用本机已登录的 Claude Code（claude -p），无需配置 API Key",
    },
    "minimax_code": {
        "binary": "mcode",
        "label": "MiniMax Code",
        "default_model": "minimax-code (本地默认)",
        "description": "调用本机已登录的 MiniMax Code（mcode exec），无需配置 API Key",
    },
    "codex_cli": {
        "binary": "codex",
        "label": "Codex CLI",
        "default_model": "codex-cli (本地默认)",
        "description": "调用本机已登录的 Codex CLI（codex exec），无需配置 API Key",
    },
}

CLI_AGENT_PROVIDERS: Tuple[str, ...] = tuple(CLI_AGENT_SPECS.keys())

_AGENT_ENV_OVERRIDES = {
    "claude_code": "RA_CLAUDE_BIN",
    "minimax_code": "RA_MCODE_BIN",
    "codex_cli": "RA_CODEX_BIN",
}
_PROVIDER_CREDENTIALS = {
    "claude_code": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"),
    "minimax_code": ("MINIMAX_API_KEY",),
    "codex_cli": ("OPENAI_API_KEY", "CODEX_API_KEY"),
}
_USAGE_EVENT_TYPES = ("result", "turn.completed", "response.completed", "message_stop")
_USAGE_RESULT_FIELDS = {"total_cost_usd", "is_error", "subtype", "session_id"}


def is_cli_agent_provider(provider: Any) -> bool:
    return str(provider or "").strip().lower() in CLI_AGENT_SPECS


def extra_search_paths() -> List[str]:
    """macOS Finder 启动 .app 时 PATH 会被裁剪，显式补充常见安装目录。"""
    home = Path.home()
    candidates = [
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        home / ".local" / "bin",
        home / ".npm-global" / "bin",
        home / ".volta" / "bin",
        home / ".bun" / "bin",
    ]
    nvm_dir = home / ".nvm" / "versions" / "node"
    if nvm_dir.is_dir():
        node_bins = sorted(
            (p / "bin" for p in nvm_dir.iterdir() if (p / "bin").is_dir()),
            reverse=True,
        )
        candidates.extend(node_bins[:3])
    return [str(p) for p in candidates if p.is_dir()]


def build_agent_env(provider: str = "") -> Dict[str, str]:
    """补全 Homebrew/Node 路径，并按提供方隔离凭证。"""
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    if provider:
        env.pop("GEMINI_API_KEY", None)
        env.pop("GOOGLE_API_KEY", None)
        for owner, names in _PROVIDER_CREDENTIALS.items():
            if owner != provider:
                for name in names:
                    env.pop(name, None)
    current = env.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    seen = set(parts)
    for directory in extra_search_paths():
        if directory not in seen:
            parts.append(directory)
            seen.add(directory)
    env["PATH"] = os.pathsep.join(parts)
    env.setdefault("NO_COLOR", "1")
    return env


def find_agent_binary(provider: str) -> Optional[str]:
    key = str(provider or "").strip().lower()
    spec = CLI_AGENT_SPECS.get(key)
    if not spec:
        return None
    override = os.environ.get(_AGENT_ENV_OVERRIDES[key], "").strip()
    if override and os.path.isfile(override) and os.access(override, os.X_OK):
        return override
    name = spec["binary"]
    found = shutil.which(name)
    if found:
        return found
    for directory in extra_search_paths():
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def probe_agent(provider: str, *, timeout: float = 5.0) -> Dict[str, Any]:
    """只读探测本地 CLI Agent 是否已安装并读取版本号（不发起模型生成）。"""
    key = str(provider or "").strip().lower()
    spec = CLI_AGENT_SPECS.get(key)
    if not spec:
        return {
            "provider": key,
            "label": key,
            "binary": "",
            "installed": False,
            "status": "error",
            "version": "",
            "message": f"未知的本地 CLI Agent: {key}",
            "suggestion": "可选值：claude_code / minimax_code / codex_cli",
        }
    binary = find_agent_binary(key)
    if not binary:
        return {
            "provider": key,
            "label": spec["label"],
            "binary": "",
            "installed": False,
            "status": "error",
            "version": "",
            "message": f"未在本机找到 {spec['label']}（{spec['binary']}）",
            "suggestion": f"请先在本机安装并登录 {spec['binary']}",
        }
    version = ""
    try:
        out = subprocess.check_output(
            [binary, "--version"],
            stderr=subprocess.STDOUT,
            timeout=timeout,
            env=build_agent_env(key),
        )
        lines = [ln.strip() for ln in out.decode("utf-8", errors="replace").splitlines() if ln.strip()]
        version = lines[0][:80] if lines else ""
    except Exception:
        version = ""
    return {
        "provider": key,
        "label": spec["label"],
        "binary": binary,
        "installed": True,
        "status": "ok",
        "version": version,
        "default_model": spec["default_model"],
        "models": 1,
        "model_names": [spec["default_model"]],
        "message": f"{spec['label']} 已就绪" + (f"（{version}）" if version else ""),
        "suggestion": None,
    }


def detect_local_agents() -> List[Dict[str, Any]]:
    return [probe_agent(provider) for provider in CLI_AGENT_PROVIDERS]


def _kill_process_group(proc: subprocess.Popen, *, grace_period: float = 0.25) -> None:
    """先给进程退出机会，再清理仍留在同一进程组的后代。"""
    try:
        if grace_period > 0:
            if os.name == "nt":
                proc.terminate()
            else:
                os.killpg(proc.pid, signal.SIGTERM)
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=grace_period)
    except ProcessLookupError:
        pass
    finally:
        with suppress(ProcessLookupError):
            if os.name == "nt":
                proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)


def _split_thinking_safe(raw: str) -> Tuple[str, str]:
    try:
        from skills.router import split_thinking

        return split_thinking(raw or "")
    except Exception:
        return (raw or "").strip(), ""


def extract_cli_usage(
    provider: str, stdout_text: str, prompt_text: str, output_text: str, thinking_text: str = "",
) -> Dict[str, Any]:
    """优先读取最终的 CLI 用量回执，纯文本输出按字符估算。"""
    for line in reversed(stdout_text.splitlines()):
        if not line.lstrip().startswith("{"):
            continue
        try:
            event = json.loads(line)
        except (ValueError, TypeError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        usage = event.get("usage")
        if not isinstance(usage, dict):
            continue
        if event.get("type") not in _USAGE_EVENT_TYPES and not _USAGE_RESULT_FIELDS.intersection(event):
            continue
        input_tokens = usage.get("input_tokens", usage.get("prompt_tokens"))
        output_tokens = usage.get("output_tokens", usage.get("completion_tokens"))
        thinking_tokens = usage.get(
            "reasoning_tokens", usage.get("reasoning_output_tokens", usage.get("thinking_tokens", 0))
        )
        if all(type(count) is int and count >= 0 for count in (input_tokens, output_tokens, thinking_tokens)):
            return {
                "input_tokens": input_tokens, "output_tokens": output_tokens,
                "thinking_tokens": thinking_tokens, "total_tokens": input_tokens + output_tokens + thinking_tokens,
                "source": "exact_cli_json", "available": True, "estimated": False,
            }

    from core.usage_analytics import estimate_tokens

    input_tokens = estimate_tokens(prompt_text)
    output_tokens = estimate_tokens(output_text)
    thinking_tokens = estimate_tokens(thinking_text)
    return {
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "thinking_tokens": thinking_tokens, "total_tokens": input_tokens + output_tokens + thinking_tokens,
        "source": "estimated", "available": False, "estimated": True,
    }


def _record_cli_usage(provider, model, caller, task_type, usage, started, status) -> None:
    try:
        if os.environ.get("RA_DISABLE_USAGE_ANALYTICS") == "1":
            return
        from core.usage_analytics import record_usage

        record_usage(
            caller_agent=caller, software_runtime=provider, model_name=model, task_type=task_type,
            input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
            thinking_tokens=usage["thinking_tokens"], usage_source=usage["source"],
            latency_ms=(time.monotonic() - started) * 1000, status=status,
        )
    except Exception:
        pass


def _run_subprocess(
    cmd: List[str],
    *,
    prompt: str,
    cwd: Optional[str] = None,
    timeout: int = 240,
    stream_control: Any = None,
    cancel_event: Optional[threading.Event] = None,
    provider: str = "",
) -> Tuple[int, str, str, bool]:
    """启动并等待 CLI 子进程，支持 stream_control 取消和超时终止整组进程。"""
    if cancel_event is not None and cancel_event.is_set():
        return -1, "", "", True

    prompt_bytes = prompt.encode("utf-8")
    out_chunks: List[bytes] = []
    err_chunks: List[bytes] = []
    pipe_threads = {}
    cancelled = completed = False

    def _drain(stream, sink: List[bytes]) -> None:
        try:
            sink.append(stream.read())
        finally:
            with suppress(OSError):
                stream.close()

    def _send_prompt(stream) -> None:
        try:
            stream.write(prompt_bytes)
            stream.flush()
        except BrokenPipeError:
            pass
        finally:
            with suppress(OSError):
                stream.close()

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=build_agent_env(provider),
        start_new_session=(os.name != "nt"),
    )
    try:
        cancelled = cancel_event is not None and cancel_event.is_set()
        if not cancelled:
            deadline = time.monotonic() + max(5, int(timeout))
            # stdin 也可能阻塞，交给独立线程以便继续检查超时和取消。
            for stream, target, args in (
                (proc.stdout, _drain, (proc.stdout, out_chunks)),
                (proc.stderr, _drain, (proc.stderr, err_chunks)),
                (proc.stdin, _send_prompt, (proc.stdin,)),
            ):
                thread = threading.Thread(target=target, args=args, daemon=True)
                thread.start()
                pipe_threads[stream] = thread

            while True:
                cancelled = (
                    (cancel_event is not None and cancel_event.is_set())
                    or (stream_control is not None and getattr(stream_control, "is_cancelled", lambda: False)())
                )
                if cancelled:
                    break
                if proc.poll() is not None:
                    completed = True
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"本地 CLI Agent 执行超时（>{timeout}s）")
                if cancel_event is None:
                    time.sleep(0.12)
                else:
                    cancel_event.wait(0.12)
    finally:
        try:
            if not completed:
                try:
                    _kill_process_group(proc)
                finally:
                    with suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=2)
        finally:
            join_deadline = time.monotonic() + 2
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                thread = pipe_threads.get(stream)
                if thread is not None:
                    thread.join(timeout=max(0, join_deadline - time.monotonic()))
                elif stream is not None:
                    with suppress(OSError):
                        stream.close()

    stdout_s = b"".join(out_chunks).decode("utf-8", errors="replace").strip()
    stderr_s = b"".join(err_chunks).decode("utf-8", errors="replace").strip()
    return proc.returncode if proc.returncode is not None else -1, stdout_s, stderr_s, cancelled


class CLIAgentClient:
    """与 LLMClient / AnthropicClient 契约一致的本地 CLI Agent 推理客户端。"""

    supports_stream_control = True

    def __init__(self, provider: str, model: str = "", timeout: int = 240):
        key = str(provider or "").strip().lower()
        if key not in CLI_AGENT_SPECS:
            raise ValueError(f"不支持的本地 CLI Agent: {provider}")
        binary = find_agent_binary(key)
        if not binary:
            spec = CLI_AGENT_SPECS[key]
            raise RuntimeError(f"本机未找到 {spec['label']}（{spec['binary']}），请先安装并登录")
        self.provider = key
        self.binary = binary
        self._spec = CLI_AGENT_SPECS[key]
        cleaned_model = str(model or "").strip()
        if cleaned_model == self._spec["default_model"]:
            cleaned_model = ""
        self.custom_model = cleaned_model
        self.model = cleaned_model or self._spec["default_model"]
        self.base_url = f"cli://{key}"
        self.timeout = int(timeout)

    def _effective_timeout(self, max_tokens: Optional[int] = None) -> int:
        if max_tokens and int(max_tokens) >= 4096:
            return max(self.timeout, 300)
        return self.timeout

    def _invoke(
        self,
        system: str,
        user: str,
        *,
        max_tokens: Optional[int] = None,
        stream_control: Any = None,
        cancel_event: Optional[threading.Event] = None,
        track_usage: bool = True,
    ) -> Dict[str, Any]:
        sys_text = str(system or "").strip()
        usr_text = str(user or "").strip()
        timeout = self._effective_timeout(max_tokens)
        started = time.monotonic()
        cancel_args = {} if cancel_event is None else {"cancel_event": cancel_event}

        with tempfile.TemporaryDirectory(prefix=f"ra_{self.provider}_") as tmp_dir:
            last_msg_path = os.path.join(tmp_dir, "last_message.txt")
            if self.provider == "claude_code":
                cmd = [
                    self.binary,
                    "-p",
                    "--output-format", "text",
                    "--tools", "",
                    "--no-session-persistence",
                ]
                if sys_text:
                    cmd += ["--system-prompt", sys_text]
                if self.custom_model:
                    cmd += ["--model", self.custom_model]
                prompt = usr_text
                use_last_file = False
            elif self.provider == "minimax_code":
                cmd = [
                    self.binary,
                    "exec",
                    "--input", "-",
                    "--mode", "lightweight",
                    "--permission", "off",
                    "--output-format", "text",
                    "--timeout", f"{timeout}s",
                    "-o", last_msg_path,
                ]
                if self.custom_model:
                    cmd += ["--model", self.custom_model]
                # mcode exec --mode lightweight 会忽略 --system-prompt，统一将系统约束拼入 stdin
                prompt = (
                    f"[System Instructions]\n{sys_text}\n\n[User Request]\n{usr_text}"
                    if sys_text
                    else usr_text
                )
                use_last_file = True
            else:  # codex_cli
                cmd = [
                    self.binary,
                    "exec",
                    "--ephemeral",
                    "--skip-git-repo-check",
                    "-s", "read-only",
                    "--color", "never",
                    "-o", last_msg_path,
                ]
                if self.custom_model:
                    cmd += ["-m", self.custom_model]
                cmd.append("-")
                prompt = (
                    f"[System Instructions]\n{sys_text}\n\n[User Request]\n{usr_text}"
                    if sys_text
                    else usr_text
                )
                use_last_file = True

            sem = _PROVIDER_SEMAPHORES.get(self.provider)
            usage_prompt = f"{sys_text}\n{prompt}" if sys_text and self.provider == "claude_code" else prompt
            max_attempts = 4 if self.provider == "minimax_code" else 1
            rc, stdout_s, stderr_s, cancelled = 0, "", "", False
            raw_output = ""
            for attempt in range(max_attempts):
                if os.path.isfile(last_msg_path):
                    try:
                        os.remove(last_msg_path)
                    except OSError:
                        pass
                with (sem if sem is not None else nullcontext()):
                    if self.provider == "minimax_code":
                        _stagger_minimax_launch()
                    try:
                        rc, stdout_s, stderr_s, cancelled = _run_subprocess(
                            cmd, prompt=prompt, cwd=tmp_dir, timeout=timeout,
                            stream_control=stream_control, provider=self.provider, **cancel_args,
                        )
                    except Exception:
                        if track_usage:
                            usage = extract_cli_usage(self.provider, "", usage_prompt, "")
                            _record_cli_usage(self.provider, self.model, "chat", "chat", usage, started, "error")
                        raise
                if cancelled:
                    break
                raw_output = ""
                if use_last_file and os.path.isfile(last_msg_path):
                    raw_output = Path(last_msg_path).read_text(encoding="utf-8", errors="replace").strip()
                if not raw_output:
                    raw_output = stdout_s
                if rc != 0 and not raw_output and attempt + 1 < max_attempts and _is_transient_cli_lock(stdout_s, stderr_s):
                    delay = 1.2 * (attempt + 1) + random.uniform(0.2, 0.8)
                    if cancel_event is None:
                        time.sleep(delay)
                    else:
                        cancel_event.wait(delay)
                    continue
                break

            text, thinking = _split_thinking_safe(raw_output if not cancelled else "")
            usage = extract_cli_usage(self.provider, stdout_s, usage_prompt, text, thinking)
            if track_usage:
                status = "cancelled" if cancelled else "ok" if rc == 0 and text else "error"
                _record_cli_usage(self.provider, self.model, "chat", "chat", usage, started, status)
            if rc != 0 and not raw_output and not cancelled:
                tail = (stderr_s or stdout_s)[-300:].strip()
                raise RuntimeError(f"{self._spec['label']} 调用失败（退出码 {rc}）：{tail or '无错误输出'}")

            return {
                "text": text,
                "thinking": thinking,
                "reported_model": self.model,
                "truncated": False,
                "stop_reason": "cancelled" if cancelled else "end_turn",
                "usage": usage,
            }

    def chat(self, system: str, user: str, temperature: float = 0.0) -> str:
        return self.chat_full(system, user, temperature=temperature)["text"]

    def chat_full(
        self,
        system: str,
        user: str,
        temperature: float = 0.0,
        thinking: Optional[bool] = None,
        reasoning_effort: Optional[str] = None,
        max_tokens: Optional[int] = None,
        service_tier: Optional[str] = None,
        reasoning_budget_tokens: Optional[int] = None,
        *,
        track_usage: bool = True,
    ) -> Dict[str, Any]:
        del temperature, thinking, reasoning_effort, service_tier, reasoning_budget_tokens
        usage_args = {} if track_usage else {"track_usage": False}
        return self._invoke(system, user, max_tokens=max_tokens, **usage_args)

    def iter_chat_full(
        self,
        system: str,
        user: str,
        temperature: float = 0.0,
        thinking: Optional[bool] = None,
        reasoning_effort: Optional[str] = None,
        max_tokens: Optional[int] = None,
        service_tier: Optional[str] = None,
        stream_control: Any = None,
        reasoning_budget_tokens: Optional[int] = None,
        *,
        track_usage: bool = True,
    ) -> Iterator[Dict[str, Any]]:
        del temperature, thinking, reasoning_effort, service_tier, reasoning_budget_tokens
        usage_args = {} if track_usage else {"track_usage": False}
        result = self._invoke(system, user, max_tokens=max_tokens, stream_control=stream_control, **usage_args)
        if result.get("stop_reason") == "cancelled":
            yield {
                "text": "",
                "thinking": "",
                "done": True,
                "truncated": False,
                "stop_reason": "cancelled",
                "usage": result.get("usage", {"available": False}),
            }
            return
        if result["thinking"] or result["text"]:
            yield {
                "text": result["text"],
                "thinking": result["thinking"],
                "done": False,
            }
        yield {
            "text": "",
            "thinking": "",
            "done": True,
            "truncated": False,
            "stop_reason": "end_turn",
            "reported_model": result.get("reported_model"),
            "usage": result.get("usage", {"available": False}),
        }


def run_agent_task(
    provider: str,
    task: str,
    *,
    workdir: str | Path | None = None,
    allow_write: bool = False,
    timeout: int = 300,
    model: str = "",
    cancel_event: Optional[threading.Event] = None,
    track_usage: bool = True,
) -> Dict[str, Any]:
    """将真实工作区任务（代码/脚本/文件分析）直接派发给本机 CLI Agent 执行。"""
    key = str(provider or "").strip().lower()
    if key not in CLI_AGENT_SPECS:
        raise ValueError(f"不支持的本地 CLI Agent: {provider}")
    spec = CLI_AGENT_SPECS[key]
    binary = find_agent_binary(key)
    if not binary:
        raise RuntimeError(f"本机未找到 {spec['label']}（{spec['binary']}）")
    task_text = str(task or "").strip()
    if not task_text:
        raise ValueError("task 不能为空")

    cwd_path = Path(workdir).expanduser().resolve() if workdir else Path.cwd().resolve()
    if not cwd_path.is_dir():
        raise ValueError(f"工作目录不存在：{cwd_path}")

    started = time.monotonic()
    cleaned_model = str(model or "").strip()
    if cleaned_model == spec["default_model"]:
        cleaned_model = ""
    model_name = cleaned_model or spec["default_model"]
    cancel_args = {} if cancel_event is None else {"cancel_event": cancel_event}

    with tempfile.TemporaryDirectory(prefix=f"ra_task_{key}_") as tmp_dir:
        last_msg_path = os.path.join(tmp_dir, "last_message.txt")
        if key == "claude_code":
            cmd = [
                binary,
                "-p",
                "--output-format", "text",
                "--no-session-persistence",
            ]
            if allow_write:
                cmd += ["--permission-mode", "acceptEdits"]
            else:
                cmd += ["--tools", "Read,Grep,Glob"]
            if cleaned_model:
                cmd += ["--model", cleaned_model]
            use_last_file = False
        elif key == "minimax_code":
            cmd = [
                binary,
                "exec",
                "--input", "-",
                "--cwd", str(cwd_path),
                "--permission", "smart" if allow_write else "off",
                "--output-format", "text",
                "--timeout", f"{int(timeout)}s",
                "-o", last_msg_path,
            ]
            if cleaned_model:
                cmd += ["--model", cleaned_model]
            use_last_file = True
        else:  # codex_cli
            cmd = [
                binary,
                "exec",
                "--ephemeral",
                "--skip-git-repo-check",
                "-C", str(cwd_path),
                "-s", "workspace-write" if allow_write else "read-only",
                "--color", "never",
                "-o", last_msg_path,
            ]
            if cleaned_model:
                cmd += ["-m", cleaned_model]
            cmd.append("-")
            use_last_file = True

        try:
            rc, stdout_s, stderr_s, cancelled = _run_subprocess(
                cmd, prompt=task_text, cwd=str(cwd_path), timeout=timeout, provider=key, **cancel_args,
            )
        except Exception:
            if track_usage:
                usage = extract_cli_usage(key, "", task_text, "")
                _record_cli_usage(key, model_name, f"agent_hub:{key}", "cli_task", usage, started, "error")
            raise
        output = ""
        if use_last_file and os.path.isfile(last_msg_path):
            output = Path(last_msg_path).read_text(encoding="utf-8", errors="replace").strip()
        if not output:
            output = stdout_s

    elapsed_s = round(time.monotonic() - started, 2)
    text, thinking = _split_thinking_safe(output)
    usage = extract_cli_usage(key, stdout_s, task_text, text, thinking)
    ok = not cancelled and rc == 0 and bool(text)
    if track_usage:
        status = "cancelled" if cancelled else "ok" if ok else "error"
        _record_cli_usage(key, model_name, f"agent_hub:{key}", "cli_task", usage, started, status)
    return {
        "provider": key,
        "label": spec["label"],
        "binary": binary,
        "ok": ok,
        "returncode": rc,
        "elapsed_s": elapsed_s,
        "workdir": str(cwd_path),
        "allow_write": bool(allow_write),
        "output": text,
        "thinking": thinking,
        "stderr": stderr_s[-500:] if stderr_s else "",
        "cancelled": cancelled,
        "usage": usage,
    }
