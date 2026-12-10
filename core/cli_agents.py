"""本地 CLI Agent 执行与推理引擎（Claude Code / MiniMax Code / Codex CLI / Antigravity CLI / Pi / Hermes）。

无需配置裸大模型 API Key，直接调用本机已安装并登录的 CLI Agent：
- ``claude_code``  -> ``claude -p``（Claude Code）
- ``minimax_code`` -> ``mcode exec``（MiniMax Code）
- ``codex_cli``    -> ``codex app-server``（可回退至 ``codex exec``）
- ``antigravity_cli`` -> ``agy``（stream-json）
- ``pi_cli`` -> ``pi --mode json``
- ``hermes_cli`` -> ``hermes chat``

兼容从 Finder 双击打开的 macOS ``.app``：自动补全 ``/opt/homebrew/bin``、
``/usr/local/bin``、``~/.local/bin`` 等路径，确保 shebang ``#!/usr/bin/env node`` 可解析。
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping, MutableMapping
from contextlib import closing, suppress
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

from core.academic_prompts import RESEARCH_ASSISTANT_IDENTITY_PROMPT, build_research_assistant_identity_prompt
from core.codex_trace import antigravity_tool_step, minimax_item_step, pi_tool_step

def _write_private_text(path: Path, text: str):
    """完整保留系统提示词；临时副本仅供当前用户读写。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(text)


_PROVIDER_SEMAPHORES: Dict[str, threading.Semaphore] = {
    # mcode exec 启动/收尾会写本地共享 SQLite 会话库，高并发同时拉起易触发 database is locked
    "minimax_code": threading.Semaphore(4),
}
_MINIMAX_LAUNCH_LOCK = threading.Lock()
_MINIMAX_LAST_LAUNCH = 0.0
_LOG = logging.getLogger(__name__)
_TRANSIENT_LOCK_MARKERS: Tuple[str, ...] = (
    "database is locked",
    "sqlite_busy",
    "retry after the connection recovers",
)


_QUOTA_NON_LOCK_MARKERS: Tuple[str, ...] = (
    "用量上限",
    "(2056)",
    "购买积分",
    "insufficient_quota",
    "quota_exceeded",
    "usage_limit",
    "额度不足",
    "余额不足",
)
_MINIMAX_EXEC_FAILURES = {
    "quota_exhausted": "quota_exceeded：模型服务额度已用尽",
    "rate_limited": "rate_limited：服务限流或请求过于频繁",
    "invalid_model": "invalid_model：模型名无效",
    "sqlite_busy": "sqlite_busy：本地会话库繁忙",
}
_CODEX_EXEC_FAILURES = {
    "quota_exhausted": "quota_exceeded：模型服务额度已用尽",
    "rate_limited": "rate_limited：服务限流或请求过于频繁",
    "context_overflow": "context_length_exceeded：上下文超长",
    "timeout": "timeout：请求超时",
    "transient": "connection error：模型服务连接失败或暂时不可用",
}
_CODEX_QUOTA_RE = re.compile(
    r"(?<!\d)402(?!\d)|usage[_ -]?limit|usagelimitexceeded|hit your usage limit|"
    r"credit[_ -]?exhausted|spend_control_reached|balance.*insufficient|"
    r"配额.*用尽|额度.*用尽",
    re.IGNORECASE,
)
_CODEX_RATE_RE = re.compile(
    r"(?<!\d)(?:429|529)(?!\d)|rate[_ -]?limit|too many requests|限流|请求过于频繁",
    re.IGNORECASE,
)
_CODEX_CONTEXT_RE = re.compile(
    r"context[_ -]?length|maximum context|too many tokens|context window|上下文超长",
    re.IGNORECASE,
)
_CODEX_TIMEOUT_RE = re.compile(
    r"timed?\s*out|timeout|deadline exceeded|超时",
    re.IGNORECASE,
)
_CODEX_TRANSIENT_RE = re.compile(
    r"(?<!\d)(?:408|500|502|503|504)(?!\d)|"
    r"connection (?:error|reset|refused|aborted|closed)|"
    r"transport channel closed|failed to read ca certificate|"
    r"error sending request|service unavailable|temporarily unavailable|"
    r"bad gateway|gateway timeout|network(?: error| is unreachable)?|"
    r"\b(?:tls|ssl|dns|proxy|certificate)\b|连接失败|暂时不可用",
    re.IGNORECASE,
)


def _flatten_diagnostic_text(*parts: Any) -> str:
    chunks: List[str] = []
    for part in parts:
        if not part:
            continue
        if isinstance(part, str):
            chunks.append(part)
        elif isinstance(part, (dict, list, tuple)):
            try:
                chunks.append(json.dumps(part, ensure_ascii=False, default=str))
            except Exception:
                chunks.append(str(part))
        else:
            chunks.append(str(part))
    return "\n".join(chunks)


def _classify_codex_failure(*parts: Any) -> Tuple[str, str]:
    """对 Codex 错误做受控分类并提取安全重置时间，严禁透出原始诊断文本。"""
    raw = _flatten_diagnostic_text(*parts)
    if not raw.strip():
        return "", ""
    lowered = raw.lower()
    category = ""
    if any(marker in lowered for marker in _QUOTA_NON_LOCK_MARKERS) or _CODEX_QUOTA_RE.search(raw):
        category = "quota_exhausted"
    elif _CODEX_RATE_RE.search(raw):
        category = "rate_limited"
    elif _CODEX_CONTEXT_RE.search(raw):
        category = "context_overflow"
    elif _CODEX_TIMEOUT_RE.search(raw):
        category = "timeout"
    elif _CODEX_TRANSIENT_RE.search(raw):
        category = "transient"
    if not category:
        return "", ""
    reset_iso = ""
    if category in ("quota_exhausted", "rate_limited"):
        try:
            from core.model_relay import parse_reset_time
            reset_dt, _ = parse_reset_time(raw)
            if reset_dt is not None:
                reset_iso = reset_dt.isoformat()
        except Exception:
            pass
    return category, reset_iso


def _format_codex_failure(prefix: str, *parts: Any) -> Tuple[str, str]:
    """返回脱敏后的受控错误文案及类别，兼容接力路由分类。"""
    category, reset_iso = _classify_codex_failure(*parts)
    if not category:
        return prefix, ""
    detail = f"{prefix}：{_CODEX_EXEC_FAILURES[category]}"
    if reset_iso:
        detail += f"（预计恢复：{reset_iso}）"
    return detail, category


def _is_transient_cli_lock(stdout_s: str, stderr_s: str) -> bool:
    combined = f"{stderr_s}\n{stdout_s}".lower()
    if any(marker in combined for marker in _QUOTA_NON_LOCK_MARKERS):
        return False
    return any(marker in combined for marker in _TRANSIENT_LOCK_MARKERS)


def _classify_minimax_error(stdout_s: str, stderr_s: str, *, locked: bool = False) -> str:
    """识别失败原因，只返回受控类别。"""
    combined = f"{stdout_s}\n{stderr_s}".lower()
    if any(marker in combined for marker in _QUOTA_NON_LOCK_MARKERS):
        return "quota_exhausted"
    if re.search(r"(?<!\d)(?:429|529)(?!\d)", combined) or any(marker in combined for marker in (
        "rate_limit", "too many requests", "限流", "请求过于频繁",
    )):
        return "rate_limited"
    if any(marker in combined for marker in (
        "unknown model", "invalid model", "model not found", "unsupported model", "not in whitelist",
        "模型不存在", "不支持的模型", "未提供请求的模型配置",
    )):
        return "invalid_model"
    if locked or _is_transient_cli_lock(stdout_s, stderr_s):
        return "sqlite_busy"
    return ""


def _stagger_minimax_launch(min_gap_s: float = 0.25) -> None:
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
        "description": "通过本机已登录的 Codex CLI 进行流式对话，无需配置 API Key",
    },
    "antigravity_cli": {
        "binary": "agy",
        "label": "Antigravity CLI",
        "default_model": "antigravity-cli (本地默认)",
        "description": "调用本机已登录的 Antigravity CLI（agy），免 API Key 使用 Gemini 4 / Claude 5.5 等模型",
    },
    "pi_cli": {
        "binary": "pi",
        "label": "Pi Agent",
        "default_model": "pi (本地默认)",
        "description": "调用本机 Pi Agent（pi --mode json），免配置端点直接对话与执行任务",
    },
    "hermes_cli": {
        "binary": "hermes",
        "label": "Hermes Agent",
        "default_model": "hermes (本地默认)",
        "description": "调用本机 Nous Research Hermes Agent（hermes chat），支持非交互对话与工具集隔离",
    },
}

CLI_AGENT_PROVIDERS: Tuple[str, ...] = tuple(CLI_AGENT_SPECS.keys())

_AGENT_ENV_OVERRIDES = {
    "claude_code": "RA_CLAUDE_BIN",
    "minimax_code": "RA_MCODE_BIN",
    "codex_cli": "RA_CODEX_BIN",
    "antigravity_cli": "RA_AGY_BIN",
    "pi_cli": "RA_PI_BIN",
    "hermes_cli": "RA_HERMES_BIN",
}
_PROVIDER_CREDENTIALS = {
    "claude_code": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"),
    "minimax_code": ("MINIMAX_API_KEY",),
    "codex_cli": ("OPENAI_API_KEY", "CODEX_API_KEY"),
    "antigravity_cli": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "pi_cli": ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY",
               "DEEPSEEK_API_KEY", "PI_CODING_AGENT_DIR"),
    "hermes_cli": ("OPENROUTER_API_KEY", "NOUS_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                   "GEMINI_API_KEY", "HERMES_HOME"),
}
_AGY_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
_AGY_AUTH_MARKERS = ("authentication required", "not authenticated", "login required")
_AGY_LOGIN_HINT = "Antigravity CLI 尚未登录，请先在终端运行 agy 完成登录"
_AGY_MODEL_CACHE_TTL = 60.0
_AGY_MODEL_CACHE: Dict[str, Tuple[float, Tuple[str, ...]]] = {}
_AGY_MODEL_CACHE_LOCK = threading.Lock()
_PI_MODEL_CACHE: Dict[str, Tuple[float, Tuple[str, ...]]] = {}
_PI_MODEL_CACHE_LOCK = threading.Lock()
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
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


_SAFE_ENV_KEYS = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG",
    "TMPDIR", "TEMP", "TMP", "NO_COLOR", "TERM",
    "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
})


_EXISTING_FILE_ENV_KEYS = frozenset({"SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"})
_PROXY_ENV_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"})
_DETACHED_EXISTING_FILE_ENV_KEYS = frozenset({
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
    "AWS_CA_BUNDLE",
    "PIP_CERT",
    "GIT_SSL_CAINFO",
    "GRPC_DEFAULT_SSL_ROOTS_FILE_PATH",
    "npm_config_cafile",
})
_LOOPBACK_HOST_MAP = {"127.0.0.1": "127.0.0.1", "localhost": "localhost", "::1": "::1"}
_DEFAULT_PROXY_PORTS = {"http": 80, "https": 443, "socks4": 1080, "socks4a": 1080, "socks5": 1080, "socks5h": 1080}


def _parse_loopback_proxy(raw_value: Any) -> Optional[Tuple[str, int]]:
    """仅解析指向本机回环地址的代理端点；外部代理返回 None 以免发起额外探测。"""
    text = str(raw_value or "").strip()
    if not text:
        return None
    normalized = text if "://" in text else f"http://{text}"
    try:
        parts = urlsplit(normalized)
    except ValueError:
        return None
    canonical_host = _LOOPBACK_HOST_MAP.get((parts.hostname or "").strip().lower())
    if canonical_host is None:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if port is None:
        port = _DEFAULT_PROXY_PORTS.get((parts.scheme or "").strip().lower())
    if type(port) is not int or not 1 <= port <= 65535:
        return None
    return canonical_host, port


def _is_dead_loopback_proxy(
    raw_value: Any,
    *,
    timeout_s: float = 0.15,
    cache: Optional[Dict[Tuple[str, int], bool]] = None,
) -> bool:
    """判断本机回环代理端口是否已关闭；非回环代理返回 False。"""
    endpoint = _parse_loopback_proxy(raw_value)
    if endpoint is None:
        return False
    if cache is not None and endpoint in cache:
        return cache[endpoint]
    dead = False
    try:
        with closing(socket.create_connection(endpoint, timeout=timeout_s)):
            dead = False
    except OSError:
        dead = True
    if cache is not None:
        cache[endpoint] = dead
    return dead


def prune_stale_proxy_env(env: MutableMapping[str, str], *, timeout_s: float = 0.15) -> List[str]:
    """清理已失效的本机回环代理与不存在的临时 CA 证书环境变量，返回被清理的变量名列表。"""
    removed: List[str] = []
    probe_cache: Dict[Tuple[str, int], bool] = {}
    for key in list(env.keys()):
        if key in _DETACHED_EXISTING_FILE_ENV_KEYS:
            candidate = str(env.get(key) or "").strip()
            if not candidate or not os.path.isfile(candidate):
                env.pop(key, None)
                removed.append(key)
        elif key in _PROXY_ENV_KEYS:
            if _is_dead_loopback_proxy(env.get(key), timeout_s=timeout_s, cache=probe_cache):
                env.pop(key, None)
                removed.append(key)
    return sorted(removed)


def sanitize_subprocess_env(base_env: Optional[Mapping[str, str]] = None, *, timeout_s: float = 0.15) -> Dict[str, str]:
    """构造脱离会话子进程使用的环境副本，剔除失效的本机回环代理与缺失 CA 证书路径。"""
    cleaned = dict(os.environ if base_env is None else base_env)
    prune_stale_proxy_env(cleaned, timeout_s=timeout_s)
    return cleaned


def build_agent_env(provider: str = "") -> Dict[str, str]:
    """按安全白名单构造子进程环境，补全 Homebrew/Node 路径，并按提供方隔离凭证。"""
    key = str(provider or "").strip().lower()
    if key:
        allowed_creds = frozenset(_PROVIDER_CREDENTIALS.get(key, ()))
    else:
        allowed_creds = frozenset(name for names in _PROVIDER_CREDENTIALS.values() for name in names)

    env: Dict[str, str] = {}
    proxy_cache: Dict[Tuple[str, int], bool] = {}
    for name, value in os.environ.items():
        if name in _SAFE_ENV_KEYS or name.startswith("LC_") or name in allowed_creds:
            if name in _EXISTING_FILE_ENV_KEYS:
                candidate = str(value or "").strip()
                if not candidate or not os.path.isfile(candidate):
                    continue
            if name in _PROXY_ENV_KEYS and _is_dead_loopback_proxy(value, cache=proxy_cache):
                continue
            env[name] = value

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
        return os.path.abspath(override)
    names = (spec["binary"], "pi-coding-agent") if key == "pi_cli" else (spec["binary"],)
    for name in names:
        if found := shutil.which(name):
            return os.path.abspath(found)
        for directory in extra_search_paths():
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return os.path.abspath(candidate)
    return None


def _minimax_model_names() -> List[str]:
    """仅提取模型列表的标识符，配置中的其余字段不交给 YAML 解析器。"""
    sections = {"model_order": [], "models": [], "whitelist": []}
    section = None
    section_indent = 0
    model_id = re.compile(r"""["']?(?:minimax/)?(MiniMax-[A-Za-z0-9][A-Za-z0-9._-]*)["']?""", re.I)
    model_key = re.compile(r"""["']?(?:minimax/)?(MiniMax-[A-Za-z0-9][A-Za-z0-9._-]*)["']?\s*:""", re.I)
    try:
        with (Path.home() / ".minimax" / "config.yaml").open(encoding="utf-8", errors="replace") as config:
            for line in config:
                raw = line.lstrip()
                if not raw.strip() or raw.startswith("#"):
                    continue
                indent = len(line) - len(raw)
                header = re.match(r"(model_order|whitelist|models)\s*:", raw)
                if header:
                    section, section_indent = header[1], indent
                    inline = raw[header.end():].partition("#")[0].strip()
                    if section != "models" and inline.startswith("[") and inline.endswith("]"):
                        for item in inline[1:-1].split(","):
                            if match := model_id.fullmatch(item.strip()):
                                sections[section].append("minimax/" + match[1])
                    continue
                if section == "models":
                    if indent <= section_indent:
                        section = None
                    elif match := model_key.match(raw):
                        sections["models"].append("minimax/" + match[1])
                elif section is not None and raw.startswith("- ") and indent >= section_indent:
                    if match := model_id.fullmatch(raw[2:].partition("#")[0].strip()):
                        sections[section].append("minimax/" + match[1])
                else:
                    section = None
    except OSError:
        return []
    ordered = list(dict.fromkeys(sections["model_order"] + sections["models"] + sections["whitelist"]))
    preferred = next((m for m in ordered if m.lower() == "minimax/minimax-m3.1-flash"), None)
    if preferred is not None:
        ordered = [preferred, *(m for m in ordered if m != preferred)]
    return ordered


_MINIMAX_KNOWN_MODELS = (
    "minimax/MiniMax-M3.1-Flash", "minimax/MiniMax-M4", "minimax/MiniMax-M3",
    "minimax/MiniMax-M2.7-highspeed", "minimax/MiniMax-M2.7",
)


def _minimax_model_key(name: str) -> str:
    return re.sub(r"[-_.\s]+", "", name.lower()).removeprefix("minimax")


def normalize_minimax_model(model: str, available: Optional[List[str]] = None) -> str:
    """优先匹配原型号名，分隔符变体只在唯一命中时修正。"""
    model = (model or "").strip()
    if not model or model == CLI_AGENT_SPECS["minimax_code"]["default_model"]:
        return ""
    provider, _, name = model.rpartition("/")
    if provider.lower() not in ("", "minimax"):
        return model

    candidates = {}
    listed = _minimax_model_names() if available is None else available
    for candidate in (*listed, *_MINIMAX_KNOWN_MODELS):
        owner, _, candidate_name = candidate.rpartition("/")
        if owner.lower() in ("", "minimax") and candidate_name:
            candidates.setdefault(candidate_name.lower(), candidate_name)

    exact = candidates.get(name.lower())
    if exact is not None:
        return f"minimax/{exact}" if provider else exact
    key = _minimax_model_key(name)
    matches = [candidate for candidate in candidates.values() if _minimax_model_key(candidate) == key]
    return f"minimax/{matches[0]}" if len(matches) == 1 else model


def _cached_antigravity_models(binary: str) -> Tuple[str, ...]:
    with _AGY_MODEL_CACHE_LOCK:
        cached = _AGY_MODEL_CACHE.get(binary)
        if cached and time.monotonic() - cached[0] < _AGY_MODEL_CACHE_TTL:
            return cached[1]
    return ()


def _clear_antigravity_model_cache() -> None:
    with _AGY_MODEL_CACHE_LOCK:
        _AGY_MODEL_CACHE.clear()


def _antigravity_model_names(
    binary: str, *, timeout: float = 12.0, force_refresh: bool = False,
) -> Tuple[List[str], str]:
    if not force_refresh and (cached := _cached_antigravity_models(binary)):
        return list(cached), ""
    try:
        out = subprocess.check_output(
            [binary, "models"], stderr=subprocess.STDOUT, timeout=timeout,
            env=build_agent_env("antigravity_cli"),
        )
    except subprocess.CalledProcessError:
        return [], _AGY_LOGIN_HINT
    except (OSError, subprocess.TimeoutExpired):
        return [], ""

    output = _ANSI_ESCAPE.sub("", out.decode("utf-8", errors="replace"))
    if any(marker in output.lower() for marker in _AGY_AUTH_MARKERS):
        return [], _AGY_LOGIN_HINT
    models = {}
    for line in output.split("\n"):
        line = line.rstrip("\r").rsplit("\r", 1)[-1].strip()
        if match := re.match(r"^([a-zA-Z0-9][a-zA-Z0-9._-]{2,})(?:\t+|\s{2,})(.+)$", line):
            models[match[1]] = None
    if models:
        with _AGY_MODEL_CACHE_LOCK:
            _AGY_MODEL_CACHE[binary] = (time.monotonic(), tuple(models))
    return list(models), ""


def _resolve_antigravity_model_and_effort(
    binary: str, model: str, *, thinking=None, reasoning_effort=None,
) -> Tuple[str, Optional[str]]:
    effort = str(reasoning_effort or "").strip().lower()
    if thinking is False and effort in ("", "default"):
        effort = "low"
    effort = effort if effort in _AGY_EFFORT_LEVELS else None
    if not model or model == CLI_AGENT_SPECS["antigravity_cli"]["default_model"]:
        return "", effort
    base, _, suffix = model.rpartition("-")
    if suffix in _AGY_EFFORT_LEVELS and effort and suffix != effort:
        sibling = f"{base}-{effort}"
        if sibling in _cached_antigravity_models(binary):
            model = sibling
    return model, None


def _pi_model_names(binary: str, timeout: float = 8.0) -> List[str]:
    with _PI_MODEL_CACHE_LOCK:
        cached = _PI_MODEL_CACHE.get(binary)
        if cached and time.monotonic() - cached[0] < 60:
            return list(cached[1])
    try:
        out = subprocess.check_output(
            [binary, "--list-models"], stderr=subprocess.STDOUT, timeout=timeout,
            env=build_agent_env("pi_cli"),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    models = {}
    for line in _ANSI_ESCAPE.sub("", out.decode("utf-8", errors="replace")).splitlines():
        columns = line.split()
        if not columns or columns[0].lower().rstrip(":") in {"provider", "model", "available"}:
            continue
        first = columns[0]
        if not re.fullmatch(r"[\w][\w./:+@-]*", first) or not any(c.isalnum() for c in first):
            continue
        if len(columns) == 1 or "/" in first:
            models[first] = None
        elif re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", first):
            candidate = columns[1]
            if re.fullmatch(r"[\w][\w./:+@-]*", candidate) and any(c.isalnum() for c in candidate):
                models[candidate if "/" in candidate else f"{first}/{candidate}"] = None
    with _PI_MODEL_CACHE_LOCK:
        _PI_MODEL_CACHE[binary] = (time.monotonic(), tuple(models))
    return list(models)


def _hermes_model_names() -> List[str]:
    import yaml

    try:
        home = Path(os.environ.get("HERMES_HOME") or "~/.hermes").expanduser()
        config = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    except (OSError, ValueError, RuntimeError, yaml.YAMLError):
        return []
    model = config.get("model") if isinstance(config, dict) else None
    if isinstance(model, dict):
        model = model.get("default")
    return [model.strip()] if isinstance(model, str) and model.strip() else []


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
            "suggestion": "可选值：" + " / ".join(CLI_AGENT_PROVIDERS),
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
        result = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            check=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=build_agent_env(key),
        )
        output = result.stdout.strip() or result.stderr.strip()
        if output:
            version = output.splitlines()[0].strip()[:80]
    except Exception:
        version = ""
    listed, auth_hint = [], ""
    if key == "minimax_code":
        listed = _minimax_model_names()
    elif key == "antigravity_cli":
        listed, auth_hint = _antigravity_model_names(binary, timeout=max(float(timeout), 12.0))
    elif key == "pi_cli":
        listed = _pi_model_names(binary)
    elif key == "hermes_cli":
        listed = _hermes_model_names()
    model_names = listed or [spec["default_model"]]
    return {
        "provider": key,
        "label": spec["label"],
        "binary": binary,
        "installed": True,
        "status": "warn" if auth_hint else "ok",
        "version": version,
        "default_model": spec["default_model"],
        "models": len(model_names),
        "model_names": model_names,
        "message": auth_hint or (f"{spec['label']} 已就绪" + (f"（{version}）" if version else "")),
        "suggestion": "请在终端运行 agy 完成账号登录，或登录本机 Antigravity 桌面端" if auth_hint else None,
    }


def detect_local_agents() -> List[Dict[str, Any]]:
    return [probe_agent(provider) for provider in CLI_AGENT_PROVIDERS]


def scan_installed_cli_agents() -> List[Dict[str, Any]]:
    """轻量扫描本机已安装的受支持 CLI Agent（仅查可执行文件，不启动子进程，不暴露完整路径）。"""
    results: List[Dict[str, Any]] = []
    for provider, spec in CLI_AGENT_SPECS.items():
        binary_path = find_agent_binary(provider)
        results.append({
            "provider": provider,
            "binary": spec["binary"],
            "label": spec["label"],
            "installed": bool(binary_path),
        })
    return results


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


def _json_object(line: Any) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(line)
    except (ValueError, TypeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _exact_cli_usage(provider: str, usage: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(usage, dict):
        return None
    input_tokens = usage.get("input_tokens", usage.get("prompt_tokens", usage.get("inputTokens")))
    output_tokens = usage.get("output_tokens", usage.get("completion_tokens", usage.get("outputTokens")))
    thinking_tokens = usage.get("reasoning_tokens", usage.get(
        "reasoning_output_tokens", usage.get("thinking_tokens", usage.get("thoughtTokens") or 0),
    ))
    if not all(type(count) is int and count >= 0 for count in (input_tokens, output_tokens, thinking_tokens)):
        return None
    total_tokens = usage.get("total_tokens", usage.get("totalTokens"))
    if type(total_tokens) is not int or total_tokens < 0:
        total_tokens = input_tokens + output_tokens + thinking_tokens
    result = {
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "thinking_tokens": thinking_tokens, "total_tokens": total_tokens,
        "source": "exact_cli_json", "available": True, "estimated": False,
    }
    if provider in ("minimax_code", "antigravity_cli"):
        result.update(prompt_tokens=input_tokens, completion_tokens=output_tokens)
        cache_tokens = usage.get("cacheReadTokens", usage.get("cachedReadTokens", usage.get("cache_read_tokens")))
        if type(cache_tokens) is int and cache_tokens >= 0:
            result["cache_read_tokens"] = cache_tokens
            result["prompt_tokens_details"] = {"cached_tokens": cache_tokens}
        if thinking_tokens:
            result["completion_tokens_details"] = {"reasoning_tokens": thinking_tokens}
    return result


def extract_cli_usage(
    provider: str, stdout_text: str, prompt_text: str, output_text: str, thinking_text: str = "",
) -> Dict[str, Any]:
    """优先读取最终的 CLI 用量回执，纯文本输出按字符估算。"""
    for line in reversed(stdout_text.splitlines()):
        if not line.lstrip().startswith("{"):
            continue
        event = _json_object(line)
        if event is None:
            continue
        if event.get("event") == "result" and isinstance(event.get("result"), dict):
            event = event["result"]
        elif event.get("type") not in _USAGE_EVENT_TYPES and not _USAGE_RESULT_FIELDS.intersection(event):
            continue
        if usage := _exact_cli_usage(provider, event.get("usage")):
            return usage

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

        if "cache_read_tokens" in usage:
            _LOG.debug("%s %s cache_read_tokens=%d", provider, model, usage["cache_read_tokens"])
        record_usage(
            caller_agent=caller, software_runtime=provider, model_name=model, task_type=task_type,
            input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
            thinking_tokens=usage["thinking_tokens"], usage_source=usage["source"],
            latency_ms=(time.monotonic() - started) * 1000, status=status,
        )
    except Exception:
        pass


def _drain_live_task(proc, prompt: bytes, timeout: int, cancel_event, stream_control, on_chunk):
    """用同一个循环轮询三个非阻塞管道，关闭时无需等后代进程释放描述符。"""
    streams = {"stdout": proc.stdout, "stderr": proc.stderr}
    outputs = {channel: bytearray() for channel in streams}
    pending = {channel: bytearray() for channel in streams}
    offset = 0
    cancelled = completed = False

    def emit(channel: str, data: bytes) -> None:
        with suppress(Exception):
            on_chunk(channel, data.decode("utf-8", errors="replace"))

    try:
        for stream in (proc.stdin, *streams.values()):
            os.set_blocking(stream.fileno(), False)
        deadline = time.monotonic() + max(5, int(timeout))
        while True:
            cancelled = _is_cancelled(cancel_event, stream_control)
            if cancelled:
                break
            if not streams and proc.poll() is not None:
                completed = True
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"本地 CLI Agent 执行超时（>{timeout}s）")

            progressed = False
            if not proc.stdin.closed:
                try:
                    if offset < len(prompt):
                        written = os.write(proc.stdin.fileno(), prompt[offset:offset + 16384])
                        offset += written
                        progressed = written > 0
                    if offset == len(prompt):
                        proc.stdin.close()
                except BlockingIOError:
                    pass
                except BrokenPipeError:
                    proc.stdin.close()

            for channel, stream in list(streams.items()):
                try:
                    block = os.read(stream.fileno(), 65536)
                except BlockingIOError:
                    continue
                except BrokenPipeError:
                    block = b""
                progressed = True
                if not block:
                    stream.close()
                    del streams[channel]
                    continue
                outputs[channel].extend(block)
                buffered = pending[channel]
                last_break = block.rfind(b"\n")
                end = len(buffered) + last_break
                buffered.extend(block)
                # 保留完整行，避免 UTF-8 字符或待脱敏凭证被管道读取边界拆开。
                if last_break >= 0:
                    for line in buffered[:end].split(b"\n"):
                        emit(channel, line + b"\n")
                    del buffered[:end + 1]

            if not progressed:
                pause = min(0.05, remaining)
                if cancel_event is None:
                    time.sleep(pause)
                else:
                    cancel_event.wait(pause)
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            with suppress(OSError):
                stream.close()
        if not completed:
            with suppress(PermissionError):
                _kill_process_group(proc)
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=2)
        for channel, data in pending.items():
            if data:
                emit(channel, data)

    stdout = outputs["stdout"].decode("utf-8", errors="replace").strip()
    stderr = outputs["stderr"].decode("utf-8", errors="replace").strip()
    return proc.returncode if proc.returncode is not None else -1, stdout, stderr, cancelled


def _run_subprocess(
    cmd: List[str],
    *,
    prompt: str,
    cwd: Optional[str] = None,
    timeout: int = 240,
    stream_control: Any = None,
    cancel_event: Optional[threading.Event] = None,
    provider: str = "",
    on_chunk: Callable[[str, str], None] | None = None,
    env_overrides: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, str, bool]:
    """启动并等待 CLI 子进程，支持 stream_control 取消和超时终止整组进程。"""
    if _is_cancelled(cancel_event, stream_control):
        return -1, "", "", True

    prompt_bytes = prompt.encode("utf-8")
    out_chunks: List[bytes] = []
    err_chunks: List[bytes] = []
    pipe_threads = {}
    cancelled = completed = False

    def _drain(stream, sink: List[bytes]) -> None:
        try:
            sink.append(stream.read())
        except OSError:
            pass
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
        env={**build_agent_env(provider), **(env_overrides or {})},
        start_new_session=(os.name != "nt"),
    )
    if on_chunk is not None:
        return _drain_live_task(proc, prompt_bytes, timeout, cancel_event, stream_control, on_chunk)
    # 新 CLI 的组长可能先退出，但工具子进程仍持有输出管道。
    wait_for_pipes = provider in ("pi_cli", "hermes_cli")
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
                cancelled = _is_cancelled(cancel_event, stream_control)
                if cancelled:
                    break
                if proc.poll() is not None and (
                    not wait_for_pipes or not any(thread.is_alive() for thread in pipe_threads.values())
                ):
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
                    # 某些系统沙箱拒绝向已退出的组长所留下的后代发信号。
                    # 仍保留原本的超时或取消结果。
                    with suppress(PermissionError):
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


_ORIG_RUN_SUBPROCESS = _run_subprocess
_MINIMAX_EFFORT_LEVELS = ("default", "low", "medium", "high", "xhigh", "max")


def _minimax_acp_enabled() -> bool:
    return (
        os.environ.get("RA_MINIMAX_TRANSPORT", "auto").strip().lower() in ("auto", "acp")
        and os.environ.get("RA_MINIMAX_ACP_DISABLE") != "1"
        and _run_subprocess is _ORIG_RUN_SUBPROCESS
    )


def _codex_app_server_enabled() -> bool:
    return os.environ.get("RA_CODEX_TRANSPORT", "app_server").strip().lower() not in ("exec", "0", "off")


def _is_cancelled(cancel_event=None, stream_control=None) -> bool:
    stopped = getattr(stream_control, "stopped", None)
    return bool(
        (cancel_event is not None and cancel_event.is_set())
        or (stream_control is not None and getattr(stream_control, "is_cancelled", lambda: False)())
        or (isinstance(stopped, threading.Event) and stopped.is_set())
    )


def _stream_subprocess(
    cmd, *, prompt, cwd, timeout, stream_control=None, cancel_event=None, provider="", input_mode="stdin",
    stderr_limit=4096,
):
    """逐行交付 stdout；stdin 和 stderr 由独立线程处理，主线程检查取消。"""
    if _is_cancelled(cancel_event, stream_control):
        return -1, "", True
    deadline = time.monotonic() + timeout
    lines = Queue()
    stderr_tail = bytearray()
    threads = {}
    finished = False
    proc = subprocess.Popen(
        cmd, shell=False, stdin=subprocess.PIPE if input_mode == "stdin" else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=cwd, env=build_agent_env(provider), start_new_session=(os.name != "nt"),
    )

    def read_lines():
        try:
            for line in proc.stdout:
                lines.put(line)
        except OSError:
            pass
        finally:
            lines.put(None)

    def read_stderr():
        with suppress(OSError):
            while block := proc.stderr.read1(4096):
                stderr_tail.extend(block)
                if stderr_limit is not None:
                    del stderr_tail[:-stderr_limit]

    def send_prompt():
        with proc.stdin, suppress(OSError):
            proc.stdin.write(prompt.encode("utf-8"))

    try:
        if _is_cancelled(cancel_event, stream_control):
            return -1, "", True
        for stream, target in ((proc.stdout, read_lines), (proc.stderr, read_stderr), (proc.stdin, send_prompt)):
            if stream is None:
                continue
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            threads[stream] = thread
        eof = False
        while True:
            if _is_cancelled(cancel_event, stream_control):
                return -1, "", True
            if eof and proc.poll() is not None and not threads[proc.stderr].is_alive():
                finished = True
                return proc.returncode, stderr_tail.decode("utf-8", errors="replace"), False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"本地 CLI Agent 执行超时（>{timeout}s）")
            try:
                line = lines.get(timeout=min(0.05, remaining))
            except Empty:
                continue
            if line is None:
                eof = True
            else:
                yield line.decode("utf-8", errors="replace")
    finally:
        if not finished:
            with suppress(OSError):
                _kill_process_group(proc)
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=1)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            thread = threads.get(stream)
            if thread is not None:
                thread.join(timeout=0.25)
            if stream is not None and (thread is None or not thread.is_alive()):
                with suppress(OSError):
                    stream.close()


def _minimax_model_name(model):
    if isinstance(model, dict) and isinstance(model.get("modelId"), str) and model["modelId"]:
        return f"{model['providerId']}/{model['modelId']}" if model.get("providerId") else model["modelId"]
    return None


class _MinimaxExecEvents:
    """从 NDJSON 转换流事件，并用完成回执补上缺失的片段。"""

    def __init__(self):
        self.receipt = {}
        self.item_parts = {}
        self.has_text = False
        self.recognized = False
        self.final_text = ""
        self.locked = False
        self.error_message = ""

    def feed(self, line):
        self.locked |= _is_transient_cli_lock(line, "")
        event = _json_object(line)
        if not event:
            return None
        event_type = event.get("type")
        if not isinstance(event_type, str) or not event_type.startswith(("item.", "turn.", "exec.", "session.")):
            return None
        self.recognized = True
        if event_type == "turn.completed":
            self.receipt["usage"] = event.get("usage")
            self.receipt["reported_model"] = _minimax_model_name(event.get("model"))
        elif event_type in ("turn.failed", "exec.completed"):
            result = event if event_type == "turn.failed" else event.get("result")
            if isinstance(result, dict):
                if event_type == "turn.failed" or result.get("status") == "failed":
                    error = result.get("error")
                    if isinstance(error, dict) and isinstance(error.get("message"), str):
                        self.error_message = "\n".join(filter(None, (self.error_message, error["message"])))
                elif isinstance(result.get("output"), str):
                    self.final_text = result["output"]
        elif event_type in ("item.started", "item.updated", "item.completed"):
            item = event.get("item")
            if not isinstance(item, dict):
                return None
            if item.get("type") not in ("reasoning", "agent_message"): return minimax_item_step(item, event_type)
            key = "thinking" if item["type"] == "reasoning" else "text"
            item_id = item.get("id")
            parts = self.item_parts.setdefault((key, item_id if isinstance(item_id, str) else ""), [])
            if event_type == "item.completed":
                full_text = item.get("content")
                emitted = "".join(parts)
                delta = full_text[len(emitted):] if isinstance(full_text, str) and full_text.startswith(emitted) else ""
            else:
                delta = item.get("contentDelta")
            if isinstance(delta, str) and delta:
                parts.append(delta)
                self.has_text |= key == "text"
                return {"text": "", "thinking": "", "done": False, key: delta}
        return None


def _iter_minimax_exec(
    binary, prompt, *, model, effort, timeout, stream_control, cancel_event, system_prompt: str = "",
):
    model = normalize_minimax_model(model)
    effective_system = build_research_assistant_identity_prompt(system_prompt)
    cmd = [
        binary, "exec", "--input", "-", "--mode", "lightweight", "--permission", "off",
        "--max-steps", "1", "--output-format", "stream-json", "--timeout", f"{timeout}s",
    ]
    if model:
        cmd += ["--model", model if "/" in model else f"minimax/{model}"]
    if effort is not None and (not model or "m3.1" in model.lower() or "m4" in model.lower()):
        cmd += ["--effort", effort]

    sem = _PROVIDER_SEMAPHORES["minimax_code"]
    for attempt in range(4):
        parsed = _MinimaxExecEvents()
        emitted = False
        with tempfile.TemporaryDirectory(prefix="ra_minimax_code_") as cwd:
            slot_deadline = time.monotonic() + timeout
            while not _is_cancelled(cancel_event, stream_control):
                if sem.acquire(timeout=0.05):
                    break
                if time.monotonic() >= slot_deadline:
                    raise TimeoutError("等待 MiniMax Code 执行进程超时")
            else:
                return {"stopReason": "cancelled"}
            try:
                _stagger_minimax_launch()
                args = dict(prompt=prompt, cwd=cwd, timeout=timeout, stream_control=stream_control,
                            provider="minimax_code")
                if cancel_event is not None:
                    args["cancel_event"] = cancel_event
                if _is_cancelled(cancel_event, stream_control):
                    return {"stopReason": "cancelled"}
                prompt_file = Path(cwd) / "system_prompt.txt"
                _write_private_text(prompt_file, effective_system)
                exec_cmd = [*cmd, "--system-prompt-file", str(prompt_file)]
                if _run_subprocess is not _ORIG_RUN_SUBPROCESS:
                    rc, stdout, stderr, cancelled = _run_subprocess(exec_cmd, **args)
                    if not cancelled:
                        for line in stdout.splitlines():
                            if delta := parsed.feed(line):
                                emitted = True
                                yield delta
                        if rc == 0 and not parsed.recognized:
                            text, thinking = _split_thinking_safe(stdout)
                            if text or thinking:
                                emitted = True
                                parsed.has_text = bool(text)
                                yield {"text": text, "thinking": thinking, "done": False}
                            parsed.receipt["normalized_usage"] = extract_cli_usage(
                                "minimax_code", stdout, f"{effective_system}\n{prompt}", text, thinking,
                            )
                else:
                    with closing(_stream_subprocess(exec_cmd, **args)) as lines:
                        while True:
                            try:
                                line = next(lines)
                            except StopIteration as done:
                                rc, stderr, cancelled = done.value
                                break
                            if delta := parsed.feed(line):
                                emitted = True
                                yield delta
            finally:
                sem.release()

        if cancelled or _is_cancelled(cancel_event, stream_control):
            return {**parsed.receipt, "stopReason": "cancelled"}
        if rc:
            category = _classify_minimax_error(parsed.error_message, stderr, locked=parsed.locked)
            if category == "sqlite_busy" and not emitted and attempt < 3:
                retry_at = time.monotonic() + 1.2 * (attempt + 1) + random.uniform(0.2, 0.8)
                while not _is_cancelled(cancel_event, stream_control) and time.monotonic() < retry_at:
                    time.sleep(0.05)
                continue
            detail = f"MiniMax Code 调用失败（退出码 {rc}）"
            if category:
                detail += f"：{_MINIMAX_EXEC_FAILURES[category]}"
            raise RuntimeError(detail)
        if parsed.final_text and not parsed.has_text:
            text, thinking = _split_thinking_safe(parsed.final_text)
            yield {"text": text, "thinking": thinking if not emitted else "", "done": False}
        return parsed.receipt


class _AntigravityStreamEvents:
    """读取 agy 的增量输出和最终回执。"""

    def __init__(self):
        self.receipt = {}
        self.recognized = False
        self.has_text = False
        self.step_usage = None
        self.last_tool_event = ""
        self.error_message = ""
        self.failed = False
        self.final_text = ""
        self.denied_actions = []

    def feed(self, line):
        self.last_tool_event = ""
        event = _json_object(line)
        if event is None:
            return None
        event_type = event.get("event")
        if event_type == "init":
            self.recognized = True
            init = event.get("init")
            if isinstance(init, dict) and isinstance(init.get("model"), str):
                self.receipt["reported_model"] = init["model"]
        elif event_type == "step_update":
            self.recognized = True
            step = event.get("step_update")
            if not isinstance(step, dict):
                return None
            step_type = step.get("step_type")
            delta = step.get("text_delta")
            if step_type == "agent_response":
                if isinstance(step.get("usage"), dict) and step["usage"]:
                    self.step_usage = step["usage"]
                if isinstance(delta, str) and delta:
                    self.has_text = True
                    return {"text": delta, "thinking": "", "done": False}
            elif step_type in ("thinking", "thought", "reasoning"):
                if isinstance(delta, str) and delta:
                    return {"text": "", "thinking": delta, "done": False}
            elif step_type == "tool" and isinstance(step.get("tool_name"), str):
                self.last_tool_event = step["tool_name"]
                return antigravity_tool_step(step, delta)
        else:
            if event_type == "result":
                result = event.get("result")
            elif (
                event.get("status") in ("SUCCESS", "ERROR", "CANCELED", "INTERRUPTED")
                and ("response" in event or "error" in event)
            ):
                result = event
            else:
                return None
            if not isinstance(result, dict):
                return None
            self.recognized = True
            self.receipt["usage"] = result.get("usage")
            status = str(result.get("status") or "").upper()
            if status == "ERROR":
                self.error_message = str(result.get("error") or "")
                self.failed = True
            elif status in ("CANCELED", "INTERRUPTED"):
                self.receipt["stopReason"] = "cancelled"
            if isinstance(result.get("response"), str):
                self.final_text = result["response"]
            self.denied_actions = result.get("denied_actions") or []
        return None

    def finish(self):
        if self.step_usage and not self.receipt.get("usage"):
            self.receipt["usage"] = self.step_usage
        return self.receipt


def _classify_antigravity_error(error_text: str, stderr: str) -> str:
    combined = f"{error_text}\n{stderr}".lower()
    if any(marker in combined for marker in (*_AGY_AUTH_MARKERS, "unauthenticated")):
        return "尚未登录，请先在终端运行 agy 完成账号登录"
    if re.search(r"\b429\b|quota|rate[ _-]?limit|too many requests|resource_exhausted", combined):
        return "额度不足或请求频率受限"
    if any(marker in combined for marker in ("invalid model", "unknown model", "model not found", "conflicts with --effort")):
        return "所选模型不可用，请在设置或模型面板重新选择"
    if _CODEX_TIMEOUT_RE.search(combined):
        return "timeout：请求超时"
    if _CODEX_TRANSIENT_RE.search(combined):
        return "connection error：服务连接失败或暂时不可用"
    return "执行失败，请在终端检查 agy 的运行状态"


def _antigravity_command(binary, settings_file, settings, timeout):
    settings_file.write_text(json.dumps(settings) + "\n", encoding="utf-8", newline="\n")
    return [
        binary, "--input-format", "stream-json", "--output-format", "stream-json",
        "--disable-slash-commands", "--settings", str(settings_file),
        "--print-timeout", f"{int(timeout)}s",
    ]


def _antigravity_prompt(content: str) -> str:
    return json.dumps({"event": "user", "message": {"content": content}}, ensure_ascii=False) + "\n"


_AGY_SESSION_SETTINGS = {
    "agentMode": "",
    "allowNonWorkspaceAccess": False,
    "disableSlashCommands": True,
    "notifications": False,
}


def _iter_antigravity_exec(
    binary, system, user, *, model, thinking, reasoning_effort, timeout, stream_control, cancel_event,
):
    if _is_cancelled(cancel_event, stream_control):
        return {"stopReason": "cancelled"}
    effective_system = build_research_assistant_identity_prompt(system)
    chat_guidance = (
        f"{effective_system}\n\n"
        "当前为纯文本科研对话模式，已关闭本地命令行、浏览器与文件读写工具；请勿调用任何内置工具，直接用文字作答。"
    )
    prompt = _antigravity_prompt(f"[System Instructions]\n{chat_guidance}\n\n[User Request]\n{user}")
    parsed = _AntigravityStreamEvents()
    with tempfile.TemporaryDirectory(prefix="ra_antigravity_cli_") as cwd:
        for filename in ("system_prompt.md", "AGENTS.md"):
            _write_private_text((Path(cwd) / filename), effective_system)
        cmd = _antigravity_command(
            binary, Path(cwd) / "settings.json", {**_AGY_SESSION_SETTINGS, "toolPermission": "strict"}, timeout,
        )
        resolved_model, resolved_effort = _resolve_antigravity_model_and_effort(
            binary, model, thinking=thinking, reasoning_effort=reasoning_effort,
        )
        if resolved_model:
            cmd += ["--model", resolved_model]
        if resolved_effort:
            cmd += ["--effort", resolved_effort]
        args = dict(prompt=prompt, cwd=cwd, timeout=timeout, stream_control=stream_control, provider="antigravity_cli")
        if _run_subprocess is not _ORIG_RUN_SUBPROCESS:
            cancel_args = {} if cancel_event is None else {"cancel_event": cancel_event}
            rc, stdout, stderr, cancelled = _run_subprocess(cmd, **args, **cancel_args)
            if not cancelled:
                for line in stdout.splitlines():
                    if delta := parsed.feed(line):
                        yield delta
                if rc == 0 and not parsed.recognized:
                    parsed.final_text = stdout
        else:
            with closing(_stream_subprocess(cmd, **args, cancel_event=cancel_event)) as lines:
                while True:
                    try:
                        line = next(lines)
                    except StopIteration as done:
                        rc, stderr, cancelled = done.value
                        break
                    if delta := parsed.feed(line):
                        yield delta

    receipt = parsed.finish()
    if cancelled or receipt.get("stopReason") == "cancelled" or _is_cancelled(cancel_event, stream_control):
        return {**receipt, "stopReason": "cancelled"}
    if rc or parsed.failed:
        detail = _classify_antigravity_error(parsed.error_message, stderr)
        raise RuntimeError(f"Antigravity CLI：{detail}")
    if not parsed.has_text:
        if parsed.final_text:
            text, thought = _split_thinking_safe(parsed.final_text)
            yield {"text": text, "thinking": thought, "done": False}
        elif parsed.denied_actions:
            raise RuntimeError("Antigravity CLI 尝试调用受限工具而被安全策略拦截，请重试或使用代码工作台执行本地操作")
    return receipt


def _message_content(content):
    """从消息内容块提取文本与思考。"""
    if isinstance(content, str):
        return content, ""
    text, thought = [], []
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") in ("text", "output_text") and isinstance(block.get("text"), str):
                text.append(block["text"])
            elif block.get("type") in ("thinking", "reasoning") and isinstance(block.get("thinking"), str):
                thought.append(block["thinking"])
    return "".join(text), "".join(thought)


class _PiStreamEvents:
    """解析 Pi 的消息增量和最终消息，避免重复输出。"""

    def __init__(self):
        self.receipt = {}
        self.has_text = False
        self.has_thinking = False
        self.failed = False
        self.error_message = ""

    def feed(self, line):
        line = _ANSI_ESCAPE.sub("", line)
        event = _json_object(line)
        if event is None:
            return self._delta(line, "")
        kind = event.get("type")
        message = event.get("message")
        if kind == "agent_end" and not isinstance(message, dict):
            messages = event.get("messages")
            if isinstance(messages, list):
                message = next((msg for msg in reversed(messages)
                                if isinstance(msg, dict) and msg.get("role") == "assistant"), None)
        message = message if isinstance(message, dict) else {}
        for item in (event, message):
            stop = item.get("stopReason")
            if kind == "error" or item.get("isError") or stop == "error":
                self.failed = True
                detail = item.get("errorMessage") or item.get("error") or item.get("message")
                if isinstance(detail, (str, dict)):
                    self.error_message = str(detail)
            elif stop in ("aborted", "cancelled"):
                self.receipt["stopReason"] = "cancelled"
            elif stop == "length":
                self.receipt["stopReason"] = "max_tokens"
            if isinstance(usage := item.get("usage"), dict):
                normalized = _exact_cli_usage("pi_cli", {
                    **usage,
                    "input_tokens": usage.get("input_tokens", usage.get("input", usage.get("inputTokens"))),
                    "output_tokens": usage.get("output_tokens", usage.get("output", usage.get("outputTokens"))),
                })
                if normalized is not None:
                    self.receipt["normalized_usage"] = normalized
            if isinstance(model := item.get("model"), str) and model:
                self.receipt["reported_model"] = model
        if self.failed:
            return None
        if kind == "message_update":
            update = event.get("assistantMessageEvent")
            if isinstance(update, dict) and isinstance(delta := update.get("delta"), str):
                if update.get("type") == "text_delta":
                    return self._delta(delta, "")
                if update.get("type") == "thinking_delta":
                    return self._delta("", delta)
        elif kind in ("tool_execution_start", "tool_execution_update", "tool_execution_end"):
            return pi_tool_step(event, kind)
        elif kind in ("message_end", "agent_end") and message.get("role") in (None, "assistant"):
            text, thinking = _message_content(message.get("content"))
            return self._delta("" if self.has_text else text, "" if self.has_thinking else thinking)
        return None

    def _delta(self, text, thinking):
        if text or thinking:
            self.has_text |= bool(text.strip())
            self.has_thinking |= bool(thinking)
            return {"text": text, "thinking": thinking, "done": False}
        return None


def _pi_prompt(user):
    # Pi 会把前导选项和 @文件 引用作为 CLI 语法解析。
    return f"[User Request]\n{user}" if user.startswith(("-", "@")) else user


def _hermes_command(binary, toolsets, *, model, allow_write=False):
    cmd = [binary, "chat", "--query-file", "-", "--quiet", "--toolsets", toolsets]
    if allow_write:
        cmd.append("--yolo")
    if model:
        cmd += ["--model", model]
    return cmd


def _iter_pi_exec(
    binary, system, user, *, model, thinking, reasoning_effort, timeout, stream_control, cancel_event,
):
    guidance = build_research_assistant_identity_prompt(system)
    cmd = [binary, "--mode", "json", "--no-session", "--no-tools", "--system-prompt", guidance,
           "--no-extensions"]
    if model:
        cmd += ["--model", model]
    effort = "off" if thinking is False else str(reasoning_effort or "").strip().lower()
    if effort == "none":
        effort = "off"
    if effort in ("off", "minimal", *_AGY_EFFORT_LEVELS):
        cmd += ["--thinking", effort]
    cmd += ["-p", _pi_prompt(user)]
    return (yield from _iter_native_cli_exec(
        "pi_cli", cmd, "", timeout=timeout, stream_control=stream_control, cancel_event=cancel_event,
    ))


def _iter_hermes_exec(binary, system, user, *, model, timeout, stream_control, cancel_event):
    guidance = build_research_assistant_identity_prompt(system)
    prompt = f"[System Instructions]\n{guidance}\n\n[User Request]\n{user}"
    return (yield from _iter_native_cli_exec(
        "hermes_cli", _hermes_command(binary, "none", model=model), prompt,
        timeout=timeout, stream_control=stream_control, cancel_event=cancel_event,
    ))


def _iter_native_cli_exec(provider, cmd, prompt, *, timeout, stream_control, cancel_event):
    if _is_cancelled(cancel_event, stream_control):
        return {"stopReason": "cancelled"}
    parsed = _PiStreamEvents() if provider == "pi_cli" else None

    def emit(line):
        if parsed is not None:
            return parsed.feed(line)
        return {"text": _ANSI_ESCAPE.sub("", line), "thinking": "", "done": False}

    with tempfile.TemporaryDirectory(prefix=f"ra_{provider}_") as cwd:
        args = dict(prompt=prompt, cwd=cwd, timeout=timeout, stream_control=stream_control, provider=provider)
        if _run_subprocess is not _ORIG_RUN_SUBPROCESS:
            cancel_args = {} if cancel_event is None else {"cancel_event": cancel_event}
            rc, stdout, stderr, cancelled = _run_subprocess(cmd, **args, **cancel_args)
            if not cancelled:
                for line in stdout.splitlines(keepends=True):
                    if delta := emit(line):
                        yield delta
        else:
            with closing(_stream_subprocess(cmd, **args, cancel_event=cancel_event)) as lines:
                while True:
                    try:
                        line = next(lines)
                    except StopIteration as done:
                        rc, stderr, cancelled = done.value
                        break
                    if delta := emit(line):
                        yield delta
                    if parsed is not None and parsed.failed:
                        rc, stderr, cancelled = 1, "", False
                        break

    receipt = parsed.receipt if parsed is not None else {}
    if cancelled or receipt.get("stopReason") == "cancelled" or _is_cancelled(cancel_event, stream_control):
        return {**receipt, "stopReason": "cancelled"}
    if rc or (parsed is not None and parsed.failed):
        from core.runtime_relay_client import redact_relay_secrets

        detail = (parsed.error_message if parsed is not None else "") or stderr.strip() or f"退出码 {rc}"
        known_secrets = [os.environ.get(key) for key in _PROVIDER_CREDENTIALS[provider] if key.endswith("_KEY")]
        detail = redact_relay_secrets(_ANSI_ESCAPE.sub("", detail), known_secrets=known_secrets)
        raise RuntimeError(f"{CLI_AGENT_SPECS[provider]['label']}：{detail[-500:]}")
    return receipt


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
        self.supports_dynamic_tools = key == "codex_cli"
        self.supports_text_tools = not self.supports_dynamic_tools
        self.binary = binary
        self._spec = CLI_AGENT_SPECS[key]
        cleaned_model = str(model or "").strip()
        if cleaned_model == self._spec["default_model"]:
            cleaned_model = ""
        if key == "minimax_code" and cleaned_model:
            cleaned_model = normalize_minimax_model(cleaned_model)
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
        reasoning_effort: Optional[str] = None,
        stream_control: Any = None,
        cancel_event: Optional[threading.Event] = None,
        track_usage: bool = True,
    ) -> Dict[str, Any]:
        sys_text = str(system or "").strip()
        usr_text = str(user or "").strip()
        effective_system = build_research_assistant_identity_prompt(sys_text)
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
                    "--system-prompt", effective_system,
                ]
                if self.custom_model:
                    cmd += ["--model", self.custom_model]
                use_last_file = False
            else:  # codex_cli
                prompt_file = Path(tmp_dir) / "system_prompt.md"
                _write_private_text(prompt_file, effective_system)
                _write_private_text((Path(tmp_dir) / "AGENTS.md"), effective_system)
                cmd = [
                    self.binary,
                    "exec",
                    "-c", f"model_instructions_file={json.dumps(str(prompt_file))}",
                    "--ephemeral",
                    "--skip-git-repo-check",
                    "-s", "read-only",
                    "--color", "never",
                    "-o", last_msg_path,
                ]
                if self.custom_model:
                    cmd += ["-m", self.custom_model]
                eff = str(reasoning_effort or "").strip().lower()
                if eff in ("low", "medium", "high", "xhigh", "max"):
                    cmd += ["-c", f'model_reasoning_effort="{eff}"']
                cmd.append("-")
                use_last_file = True

            usage_prompt = f"{effective_system}\n{usr_text}"
            try:
                rc, stdout_s, stderr_s, cancelled = _run_subprocess(
                    cmd, prompt=usr_text, cwd=tmp_dir, timeout=timeout,
                    stream_control=stream_control, provider=self.provider, **cancel_args,
                )
            except Exception as exc:
                if track_usage:
                    usage = extract_cli_usage(self.provider, "", usage_prompt, "")
                    _record_cli_usage(self.provider, self.model, "chat", "chat", usage, started, "error")
                if self.provider == "codex_cli" and isinstance(exc, OSError) and not isinstance(exc, TimeoutError):
                    raise RuntimeError("无法执行 Codex CLI") from None
                raise
            raw_output = ""
            if not cancelled:
                if use_last_file and os.path.isfile(last_msg_path):
                    raw_output = Path(last_msg_path).read_text(encoding="utf-8", errors="replace").strip()
                if not raw_output and (rc == 0 or self.provider != "codex_cli"):
                    raw_output = stdout_s

            text, thinking = _split_thinking_safe(raw_output if not cancelled else "")
            usage = extract_cli_usage(self.provider, stdout_s, usage_prompt, text, thinking)
            if track_usage:
                status = "cancelled" if cancelled else "ok" if rc == 0 and text else "error"
                _record_cli_usage(self.provider, self.model, "chat", "chat", usage, started, status)
            if rc != 0 and not raw_output and not cancelled:
                if self.provider == "codex_cli":
                    detail, _ = _format_codex_failure(f"Codex CLI 调用失败（退出码 {rc}）", stderr_s, stdout_s)
                    raise RuntimeError(detail)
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

    def _minimax_transport(
        self, user, *, system, thinking, effort, timeout, stream_control, cancel_event, session_key: str = "",
    ):
        if _is_cancelled(cancel_event, stream_control):
            return {"stopReason": "cancelled"}
        if _minimax_acp_enabled():
            from core.minimax_acp import get_minimax_acp_pool

            # 常驻进程共享固定身份，逐轮变化的任务约束随本轮请求发送。
            extra = system.replace(RESEARCH_ASSISTANT_IDENTITY_PROMPT, "").strip()
            prompt = f"[Task Guidance]\n{extra}\n\n[User Request]\n{user}" if extra else user
            emitted = False
            session_args = {"session_key": session_key} if session_key else {}
            try:
                with closing(get_minimax_acp_pool().iter_prompt(
                    self.binary, prompt, timeout=timeout, model=self.custom_model, thinking=thinking,
                    effort=effort, stream_control=stream_control, cancel_event=cancel_event, **session_args,
                )) as events:
                    while True:
                        try:
                            chunk = next(events)
                        except StopIteration as done:
                            return done.value
                        emitted = True
                        yield chunk
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                if _is_cancelled(cancel_event, stream_control):
                    return {"stopReason": "cancelled"}
                # 已交付的片段属于本次生成，不能和重试生成的新回复拼接。
                if emitted:
                    raise
        return (yield from _iter_minimax_exec(
            self.binary, user, model=self.custom_model, effort=effort, timeout=timeout,
            stream_control=stream_control, cancel_event=cancel_event, system_prompt=system,
        ))

    def _iter_minimax(
        self, system, user, *, thinking, reasoning_effort, max_tokens, track_usage,
        stream_control=None, cancel_event=None, session_key: str = "",
    ):
        system = str(system or "").strip()
        user = str(user or "").strip()
        effort = str(reasoning_effort or "").strip().lower()
        if thinking is False and effort in ("", "default"):
            effort = "low"
        effort = effort if effort in _MINIMAX_EFFORT_LEVELS else None
        yield from self._iter_with_usage(system, user, self._minimax_transport(
            user, system=system, thinking=thinking, effort=effort, timeout=self._effective_timeout(max_tokens),
            stream_control=stream_control, cancel_event=cancel_event, session_key=session_key,
        ), track_usage=track_usage)

    def _iter_antigravity(
        self, system, user, *, thinking, reasoning_effort, max_tokens, track_usage,
        stream_control=None, cancel_event=None,
    ):
        system = str(system or "").strip()
        user = str(user or "").strip()
        yield from self._iter_with_usage(system, user, _iter_antigravity_exec(
            self.binary, system, user, model=self.custom_model, thinking=thinking, reasoning_effort=reasoning_effort,
            timeout=self._effective_timeout(max_tokens), stream_control=stream_control, cancel_event=cancel_event,
        ), track_usage=track_usage)

    def _iter_with_usage(self, system, user, transport, *, track_usage):
        started = time.monotonic()
        text, thought = [], []
        receipt = {}
        status = "error"
        try:
            with closing(transport) as events:
                while True:
                    try:
                        chunk = next(events)
                    except StopIteration as done:
                        receipt = done.value
                        break
                    text.append(chunk["text"])
                    thought.append(chunk["thinking"])
                    yield chunk
            stop_reason = receipt.get("stopReason") or "end_turn"
            status = "cancelled" if stop_reason == "cancelled" else "ok" if any(text) else "error"
        finally:
            usage = receipt.get("normalized_usage") or _exact_cli_usage(self.provider, receipt.get("usage"))
            if usage is None:
                usage_prompt = f"{build_research_assistant_identity_prompt(system)}\n{user}"
                usage = extract_cli_usage(self.provider, "", usage_prompt, "".join(text), "".join(thought))
            model = receipt.get("reported_model") or self.model
            if track_usage:
                _record_cli_usage(self.provider, model, "chat", "chat", usage, started, status)
        yield {
            "text": "", "thinking": "", "done": True,
            "truncated": stop_reason == "max_tokens", "stop_reason": stop_reason,
            "reported_model": model, "usage": usage,
            "output_tokens": usage["output_tokens"] if usage["available"] else None,
        }

    def _use_codex_app_server(self, dynamic_tools):
        return self.provider == "codex_cli" and _codex_app_server_enabled() and (
            _run_subprocess is _ORIG_RUN_SUBPROCESS
            or bool(dynamic_tools)
            or os.environ.get("RA_CODEX_TRANSPORT", "").strip().lower() == "app_server"
        )

    def _iter_codex(
        self, system, user, *, reasoning_effort, max_tokens, track_usage, stream_control, cancel_event,
        dynamic_tools, tool_executor,
    ):
        from core.codex_app_server import CodexAppServerError, get_codex_app_server_pool

        started = time.monotonic()
        system_prompt = build_research_assistant_identity_prompt(str(system or "").strip())
        user_prompt = str(user or "").strip()
        text, thought = [], []
        receipt = {}
        emitted = False
        status = "error"
        try:
            with closing(get_codex_app_server_pool().iter_turn(
                self.binary, system_prompt=system_prompt, user_prompt=user_prompt,
                model=self.custom_model, effort=str(reasoning_effort or "").strip().lower() or None,
                dynamic_tools=dynamic_tools, tool_executor=tool_executor,
                timeout=self._effective_timeout(max_tokens), stream_control=stream_control, cancel_event=cancel_event,
            )) as events:
                while True:
                    try:
                        chunk = next(events)
                    except StopIteration as done:
                        receipt = done.value
                        break
                    text.append(chunk["text"])
                    thought.append(chunk["thinking"])
                    emitted |= bool(chunk["text"] or chunk["thinking"] or chunk.get("tool_event"))
                    yield chunk
        except (RuntimeError, OSError) as exc:
            if _is_cancelled(cancel_event, stream_control):
                receipt = {"stopReason": "cancelled"}
            elif not emitted:
                app_category, _ = _classify_codex_failure(str(exc))
                if app_category in ("quota_exhausted", "rate_limited", "context_overflow"):
                    raise
                # exec 生成自己的完整回复和用量，只在本轮尚未交付任何片段时切换。
                try:
                    effort_args = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
                    yield from self._iter_invoke(system, user, max_tokens=max_tokens, track_usage=track_usage,
                                                 stream_control=stream_control, cancel_event=cancel_event, **effort_args)
                    return
                except RuntimeError as exec_exc:
                    exec_category, _ = _classify_codex_failure(str(exec_exc))
                    if not exec_category and app_category:
                        raise exc from None
                    raise
            else:
                if track_usage:
                    usage = extract_cli_usage(self.provider, "", f"{system_prompt}\n{user_prompt}",
                                              "".join(text), "".join(thought))
                    _record_cli_usage(self.provider, self.model, "chat", "chat", usage, started, status)
                if not isinstance(exc, (CodexAppServerError, TimeoutError)):
                    raise CodexAppServerError("Codex App Server 对话中断") from None
                raise
        stop_reason = receipt.get("stopReason") or "end_turn"
        model = receipt.get("reported_model") or self.model
        usage = receipt.get("usage") or extract_cli_usage(
            self.provider, "", f"{system_prompt}\n{user_prompt}", "".join(text), "".join(thought),
        )
        if track_usage:
            status = "cancelled" if stop_reason == "cancelled" else "ok" if any(text) else "error"
            _record_cli_usage(self.provider, model, "chat", "chat", usage, started, status)
        yield {
            "text": "", "thinking": "", "done": True,
            "truncated": False, "stop_reason": stop_reason, "reported_model": model, "usage": usage,
            "output_tokens": usage["output_tokens"] if usage["available"] else None,
        }

    def chat(self, system: str, user: str, temperature: float = 0.0, *, session_key: str = "") -> str:
        session_args = {"session_key": session_key} if session_key else {}
        return self.chat_full(system, user, temperature=temperature, **session_args)["text"]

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
        cancel_event: Optional[threading.Event] = None,
        session_key: str = "",
        dynamic_tools: Optional[List[Dict[str, Any]]] = None,
        tool_executor: Optional[Callable[[str, Dict[str, Any]], Tuple[bool, str]]] = None,
    ) -> Dict[str, Any]:
        del temperature, service_tier, reasoning_budget_tokens
        if self.provider in ("minimax_code", "antigravity_cli", "pi_cli", "hermes_cli") or self._use_codex_app_server(dynamic_tools):
            text, thought = [], []
            for event in self.iter_chat_full(
                system, user, thinking=thinking, reasoning_effort=reasoning_effort,
                max_tokens=max_tokens, track_usage=track_usage, cancel_event=cancel_event,
                session_key=session_key, dynamic_tools=dynamic_tools, tool_executor=tool_executor,
            ):
                if event["done"]:
                    result = {key: value for key, value in event.items() if key != "done"}
                    if event["stop_reason"] != "cancelled":
                        result.update(text="".join(text).strip(), thinking="".join(thought).strip())
                    return result
                text.append(event["text"])
                thought.append(event["thinking"])
        usage_args = {} if track_usage else {"track_usage": False}
        cancel_args = {} if cancel_event is None else {"cancel_event": cancel_event}
        effort_args = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
        return self._invoke(system, user, max_tokens=max_tokens, **usage_args, **cancel_args, **effort_args)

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
        cancel_event: Optional[threading.Event] = None,
        session_key: str = "",
        dynamic_tools: Optional[List[Dict[str, Any]]] = None,
        tool_executor: Optional[Callable[[str, Dict[str, Any]], Tuple[bool, str]]] = None,
    ) -> Iterator[Dict[str, Any]]:
        del temperature, service_tier, reasoning_budget_tokens
        if self.provider in ("pi_cli", "hermes_cli"):
            system, user = str(system or "").strip(), str(user or "").strip()
            args = dict(model=self.custom_model, timeout=self._effective_timeout(max_tokens),
                        stream_control=stream_control, cancel_event=cancel_event)
            if self.provider == "pi_cli":
                transport = _iter_pi_exec(self.binary, system, user, thinking=thinking,
                                          reasoning_effort=reasoning_effort, **args)
            else:
                transport = _iter_hermes_exec(self.binary, system, user, **args)
            yield from self._iter_with_usage(system, user, transport, track_usage=track_usage)
            return
        if self.provider == "antigravity_cli":
            yield from self._iter_antigravity(
                system, user, thinking=thinking, reasoning_effort=reasoning_effort,
                max_tokens=max_tokens, track_usage=track_usage, stream_control=stream_control,
                cancel_event=cancel_event,
            )
            return
        if self.provider == "minimax_code":
            yield from self._iter_minimax(
                system, user, thinking=thinking, reasoning_effort=reasoning_effort,
                max_tokens=max_tokens, track_usage=track_usage, stream_control=stream_control,
                cancel_event=cancel_event, session_key=session_key,
            )
            return
        if self._use_codex_app_server(dynamic_tools):
            yield from self._iter_codex(
                system, user, reasoning_effort=reasoning_effort, max_tokens=max_tokens, track_usage=track_usage,
                stream_control=stream_control, cancel_event=cancel_event,
                dynamic_tools=dynamic_tools, tool_executor=tool_executor,
            )
            return
        effort_args = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
        yield from self._iter_invoke(system, user, max_tokens=max_tokens, track_usage=track_usage,
                                     stream_control=stream_control, cancel_event=cancel_event, **effort_args)

    def _iter_invoke(
        self, system, user, *, max_tokens, track_usage, stream_control, cancel_event, reasoning_effort=None,
    ):
        usage_args = {} if track_usage else {"track_usage": False}
        cancel_args = {} if cancel_event is None else {"cancel_event": cancel_event}
        effort_args = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
        result = self._invoke(
            system, user, max_tokens=max_tokens, stream_control=stream_control,
            **usage_args, **cancel_args, **effort_args,
        )
        if result.get("stop_reason") == "cancelled":
            yield {"text": "", "thinking": "", "done": True, "truncated": False, "stop_reason": "cancelled", "usage": result.get("usage", {"available": False})}
            return
        if result["thinking"] or result["text"]:
            yield {"text": result["text"], "thinking": result["thinking"], "done": False}
        yield {"text": "", "thinking": "", "done": True, "truncated": False, "stop_reason": "end_turn", "reported_model": result.get("reported_model"), "usage": result.get("usage", {"available": False})}


def run_agent_task(
    provider: str,
    task: str,
    *,
    workdir: str | Path | None = None,
    allow_write: bool = False,
    permission_mode: str = "",
    timeout: int = 300,
    model: str = "",
    cancel_event: Optional[threading.Event] = None,
    track_usage: bool = True,
    on_chunk: Callable[[str, str], None] | None = None,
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
    if key == "minimax_code" and cleaned_model:
        cleaned_model = normalize_minimax_model(cleaned_model)
    model_name = cleaned_model or spec["default_model"]
    cancel_args = {} if cancel_event is None else {"cancel_event": cancel_event}
    chunk_args = {} if on_chunk is None else {"on_chunk": on_chunk}
    prompt = task_text

    resolved_perm_mode = str(permission_mode or "").strip().lower()
    if resolved_perm_mode == "readonly":
        resolved_perm_mode = "plan"
    if resolved_perm_mode in ("plan", "ask", "smart", "auto"):
        allow_write = resolved_perm_mode != "plan"
    else:
        resolved_perm_mode = ""

    with tempfile.TemporaryDirectory(prefix=f"ra_task_{key}_") as tmp_dir:
        last_msg_path = os.path.join(tmp_dir, "last_message.txt")
        if key == "claude_code":
            cmd = [
                binary,
                "-p",
                "--output-format", "text",
                "--no-session-persistence",
            ]
            if resolved_perm_mode == "plan":
                cmd += ["--permission-mode", "plan", "--tools", "Read,Grep,Glob"]
            elif resolved_perm_mode in ("ask", "smart"):
                cmd += ["--permission-mode", "default"]
            elif resolved_perm_mode == "auto" or allow_write:
                cmd += ["--permission-mode", "acceptEdits"]
            else:
                cmd += ["--tools", "Read,Grep,Glob"]
            if cleaned_model:
                cmd += ["--model", cleaned_model]
            use_last_file = False
        elif key == "minimax_code":
            mcode_perm = (
                {"plan": "off", "ask": "smart", "smart": "smart", "auto": "full"}[resolved_perm_mode]
                if resolved_perm_mode
                else ("smart" if allow_write else "off")
            )
            cmd = [
                binary,
                "exec",
                "--input", "-",
                "--cwd", str(cwd_path),
                "--permission", mcode_perm,
                "--output-format", "text",
                "--timeout", f"{int(timeout)}s",
                "-o", last_msg_path,
            ]
            if cleaned_model:
                cmd += ["--model", cleaned_model]
            use_last_file = True
        elif key == "antigravity_cli":
            settings = dict(_AGY_SESSION_SETTINGS)
            if resolved_perm_mode == "auto" or (not resolved_perm_mode and allow_write):
                settings.update(agentMode="auto", toolPermission="proceed-in-sandbox", enableTerminalSandbox=True)
            elif resolved_perm_mode in ("ask", "smart"):
                settings.update(toolPermission="request-review", enableTerminalSandbox=True)
            else:
                settings.update(toolPermission="request-review", permissions={
                    "allow": ["view_file(*)", "list_dir(*)", "find_by_name(*)", "grep_search(*)"],
                    "deny": [
                        "write_to_file(*)", "replace_file_content(*)", "multi_replace_file_content(*)",
                        "run_command(*)", "notebook_edit(*)", "notebook_execution(*)", "sed_file(*)",
                        "delete_knowledge(*)",
                    ],
                })
            cmd = _antigravity_command(binary, Path(tmp_dir) / "task_settings.json", settings, timeout)
            if resolved_perm_mode == "auto" or (not resolved_perm_mode and allow_write):
                cmd += ["--mode", "auto", "--sandbox"]
            elif resolved_perm_mode in ("ask", "smart"):
                cmd += ["--sandbox"]
            if cleaned_model:
                cmd += ["--model", cleaned_model]
            use_last_file = False
            prompt = _antigravity_prompt(task_text)
            if on_chunk is not None:
                live = _AntigravityStreamEvents()

                def emit_antigravity_chunk(channel, line):
                    if channel == "stderr":
                        on_chunk(channel, line)
                    else:
                        delta = live.feed(line)
                        if delta and delta["text"]:
                            on_chunk("stdout", delta["text"])
                        elif live.last_tool_event:
                            on_chunk("stdout", f"[tool] {live.last_tool_event}\n")

                chunk_args["on_chunk"] = emit_antigravity_chunk
        elif key == "pi_cli":
            tools = "read,write,edit,bash,grep,find,ls" if allow_write else "read,grep,find,ls"
            cmd = [binary, "--mode", "json", "--no-session", "--tools", tools, "--no-extensions"]
            if cleaned_model:
                cmd += ["--model", cleaned_model]
            cmd += ["-p", _pi_prompt(task_text)]
            prompt = ""
            use_last_file = False
            if on_chunk is not None:
                live_pi = _PiStreamEvents()

                def emit_pi_chunk(channel, line):
                    if channel == "stderr":
                        on_chunk(channel, line)
                    elif (delta := live_pi.feed(line)) and delta["text"]:
                        on_chunk("stdout", delta["text"])

                chunk_args["on_chunk"] = emit_pi_chunk
        elif key == "hermes_cli":
            cmd = _hermes_command(binary, "file,terminal" if allow_write else "file",
                                  model=cleaned_model, allow_write=allow_write)
            use_last_file = False
            if not allow_write:
                # Hermes 的 file 工具集也含写工具。只允许它们写入一次性目录。
                chunk_args["env_overrides"] = {"HERMES_WRITE_SAFE_ROOT": tmp_dir}
            if on_chunk is not None:
                def emit_hermes_chunk(channel, line):
                    on_chunk(channel, _ANSI_ESCAPE.sub("", line))

                chunk_args["on_chunk"] = emit_hermes_chunk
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
                cmd, prompt=prompt, cwd=str(cwd_path), timeout=timeout, provider=key, **cancel_args, **chunk_args,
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
    failed = False
    usage = None
    thought_parts = []
    if key == "antigravity_cli":
        parsed = _AntigravityStreamEvents()
        text_parts = []
        for line in stdout_s.splitlines():
            if delta := parsed.feed(line):
                text_parts.append(delta["text"])
                thought_parts.append(delta["thinking"])
        receipt = parsed.finish()
        if parsed.recognized:
            output = "".join(text_parts) if parsed.has_text else parsed.final_text
        cancelled = cancelled or receipt.get("stopReason") == "cancelled"
        failed = parsed.failed
        usage = _exact_cli_usage(key, receipt.get("usage"))
        model_name = receipt.get("reported_model") or model_name
        if failed:
            detail = _classify_antigravity_error(parsed.error_message, stderr_s)
            stderr_s = f"{stderr_s}\nAntigravity CLI：{detail}".strip()
    elif key == "pi_cli":
        parsed_pi = _PiStreamEvents()
        text_parts = []
        for line in stdout_s.splitlines(keepends=True):
            if delta := parsed_pi.feed(line):
                text_parts.append(delta["text"])
                thought_parts.append(delta["thinking"])
        output = "".join(text_parts).strip()
        receipt = parsed_pi.receipt
        cancelled = cancelled or receipt.get("stopReason") == "cancelled"
        failed = parsed_pi.failed
        usage = receipt.get("normalized_usage")
        model_name = receipt.get("reported_model") or model_name
        if failed:
            stderr_s = f"{stderr_s}\nPi Agent：{parsed_pi.error_message or '执行失败'}".strip()
    elif key == "hermes_cli":
        output = _ANSI_ESCAPE.sub("", output).strip()
        stderr_s = _ANSI_ESCAPE.sub("", stderr_s)
    text, thinking = _split_thinking_safe(output)
    thinking = "".join(thought_parts).strip() or thinking
    usage = usage or extract_cli_usage(key, stdout_s, task_text, text, thinking)
    # 接力模块依赖 CLI 类型，在执行阶段导入以避免循环导入。
    from core.runtime_relay_client import redact_relay_secrets

    stderr_tail = redact_relay_secrets(stderr_s)[-500:]
    ok = not cancelled and not failed and rc == 0 and bool(text)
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
        "permission_mode": resolved_perm_mode or ("auto" if allow_write else "plan"),
        "output": text,
        "thinking": thinking,
        "stderr": stderr_tail,
        "cancelled": cancelled,
        "usage": usage,
    }
