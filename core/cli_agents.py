"""本地 CLI Agent 执行与推理引擎（Claude Code / MiniMax Code / Codex CLI）。

无需配置裸大模型 API Key，直接调用本机已安装并登录的 CLI Agent：
- ``claude_code``  -> ``claude -p``（Claude Code）
- ``minimax_code`` -> ``mcode exec``（MiniMax Code）
- ``codex_cli``    -> ``codex exec``（Codex CLI）

兼容从 Finder 双击打开的 macOS ``.app``：自动补全 ``/opt/homebrew/bin``、
``/usr/local/bin``、``~/.local/bin`` 等路径，确保 shebang ``#!/usr/bin/env node`` 可解析。
"""
from __future__ import annotations

import os
import random
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from contextlib import nullcontext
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


def build_agent_env() -> Dict[str, str]:
    """构造子进程环境，确保 Homebrew/Node 路径在 PATH 中。"""
    env = dict(os.environ)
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
            env=build_agent_env(),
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


def _kill_process_group(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        proc.terminate()
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _split_thinking_safe(raw: str) -> Tuple[str, str]:
    try:
        from skills.router import split_thinking

        return split_thinking(raw or "")
    except Exception:
        return (raw or "").strip(), ""


def _run_subprocess(
    cmd: List[str],
    *,
    prompt: str,
    cwd: Optional[str] = None,
    timeout: int = 240,
    stream_control: Any = None,
) -> Tuple[int, str, str, bool]:
    """启动并等待 CLI 子进程，支持 stream_control 取消和超时终止整组进程。"""
    import threading

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=build_agent_env(),
        start_new_session=(os.name != "nt"),
    )
    out_chunks: List[bytes] = []
    err_chunks: List[bytes] = []

    def _drain(stream, sink: List[bytes]) -> None:
        if stream is None:
            return
        try:
            sink.append(stream.read())
        finally:
            try:
                stream.close()
            except OSError:
                pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    assert proc.stdin is not None
    try:
        proc.stdin.write(prompt.encode("utf-8"))
        proc.stdin.flush()
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass

    deadline = time.monotonic() + max(5, int(timeout))
    cancelled = False
    while proc.poll() is None:
        if stream_control is not None and getattr(stream_control, "is_cancelled", lambda: False)():
            cancelled = True
            _kill_process_group(proc)
            break
        if time.monotonic() > deadline:
            _kill_process_group(proc)
            raise TimeoutError(f"本地 CLI Agent 执行超时（>{timeout}s）")
        time.sleep(0.12)

    proc.wait()
    t_out.join(timeout=2)
    t_err.join(timeout=2)
    stdout_s = b"".join(out_chunks).decode("utf-8", errors="replace").strip()
    stderr_s = b"".join(err_chunks).decode("utf-8", errors="replace").strip()
    return proc.returncode or 0, stdout_s, stderr_s, cancelled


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
    ) -> Dict[str, Any]:
        sys_text = str(system or "").strip()
        usr_text = str(user or "").strip()
        timeout = self._effective_timeout(max_tokens)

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
                    rc, stdout_s, stderr_s, cancelled = _run_subprocess(
                        cmd,
                        prompt=prompt,
                        cwd=tmp_dir,
                        timeout=timeout,
                        stream_control=stream_control,
                    )
                if cancelled:
                    return {
                        "text": "",
                        "thinking": "",
                        "reported_model": self.model,
                        "truncated": False,
                        "stop_reason": "cancelled",
                    }
                raw_output = ""
                if use_last_file and os.path.isfile(last_msg_path):
                    raw_output = Path(last_msg_path).read_text(encoding="utf-8", errors="replace").strip()
                if not raw_output:
                    raw_output = stdout_s
                if rc != 0 and not raw_output and attempt + 1 < max_attempts and _is_transient_cli_lock(stdout_s, stderr_s):
                    time.sleep(1.2 * (attempt + 1) + random.uniform(0.2, 0.8))
                    continue
                break

            if rc != 0 and not raw_output:
                tail = (stderr_s or stdout_s)[-300:].strip()
                raise RuntimeError(f"{self._spec['label']} 调用失败（退出码 {rc}）：{tail or '无错误输出'}")

            text, thinking = _split_thinking_safe(raw_output)
            return {
                "text": text,
                "thinking": thinking,
                "reported_model": self.model,
                "truncated": False,
                "stop_reason": "end_turn",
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
    ) -> Dict[str, Any]:
        del temperature, thinking, reasoning_effort, service_tier, reasoning_budget_tokens
        return self._invoke(system, user, max_tokens=max_tokens)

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
    ) -> Iterator[Dict[str, Any]]:
        del temperature, thinking, reasoning_effort, service_tier, reasoning_budget_tokens
        result = self._invoke(system, user, max_tokens=max_tokens, stream_control=stream_control)
        if result.get("stop_reason") == "cancelled":
            yield {
                "text": "",
                "thinking": "",
                "done": True,
                "truncated": False,
                "stop_reason": "cancelled",
                "usage": {"available": False},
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
            "usage": {"available": False},
        }


def run_agent_task(
    provider: str,
    task: str,
    *,
    workdir: str | Path | None = None,
    allow_write: bool = False,
    timeout: int = 300,
    model: str = "",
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

        rc, stdout_s, stderr_s, _ = _run_subprocess(
            cmd,
            prompt=task_text,
            cwd=str(cwd_path),
            timeout=timeout,
        )
        output = ""
        if use_last_file and os.path.isfile(last_msg_path):
            output = Path(last_msg_path).read_text(encoding="utf-8", errors="replace").strip()
        if not output:
            output = stdout_s

    elapsed_s = round(time.monotonic() - started, 2)
    text, thinking = _split_thinking_safe(output)
    return {
        "provider": key,
        "label": spec["label"],
        "binary": binary,
        "ok": rc == 0 and bool(text),
        "returncode": rc,
        "elapsed_s": elapsed_s,
        "workdir": str(cwd_path),
        "allow_write": bool(allow_write),
        "output": text,
        "thinking": thinking,
        "stderr": stderr_s[-500:] if stderr_s else "",
    }
