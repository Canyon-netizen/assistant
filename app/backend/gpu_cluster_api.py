"""本机 GPU 集群配置、只读 SSH 查询及防封号体检。"""
from __future__ import annotations

import asyncio
import fcntl
import inspect
import logging
import os
import re
import shlex
import signal
import subprocess
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import asynccontextmanager, contextmanager, suppress
from copy import deepcopy
from functools import cache
from hashlib import sha256
from ipaddress import ip_address
from itertools import islice
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.file_io import atomic_json_write
from core.gpu_antiban import (
    COSHARE_MARGIN_MIB, DEFAULT_ACCOUNT, FAST_GPU_CAP, OCCUPIED_MIB, ZERO_UTIL_MEMORY_MIB,
    SSH_ALIAS, ZERO_UTIL_THRESHOLD, build_compliant_launch, detect_zero_util_alerts, evaluate_preflight,
    half_quota_limit, identify_own_gpu_usage, is_free_gpu, normalize_ssh_hostname, normalize_ssh_port,
    parse_host_cpu, parse_host_disks, parse_host_memory, parse_nvidia_smi_apps, parse_nvidia_smi_gpus,
    parse_process_owners, parse_process_user_map, parse_training_metrics,
    read_ssh_config, sanitize_process_name, strip_ansi, summarize_cluster_overview,
)
from core.gpu_watchdog import GpuIdleWatchdogTracker, WATCHDOG_BOUNDS, WATCHDOG_DEFAULTS, normalize_watchdog_config
from core.paths import data_root
from core.runtime_relay_client import redact_relay_secrets

_PREFIX = "/api/gpu-cluster"
_NO_STORE = {"Cache-Control": "no-store"}
_BANNED = "节点处于封禁期，按防封号红线严禁 SSH 探测或绕过"
_UNVERIFIED = "存在封禁节点且无法核实目标主机的 SSH 配置，已拒绝发起连接。"
_UNREGISTERED = "节点未在本地配置中登记。"
_REMOTE_PATH = re.compile(r"/home/[A-Za-z0-9_./-]+")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_LOG_BYTES = 512 * 1024
_TAIL_EXCERPT_CHARS = 8000
_SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
        "-o", "StrictHostKeyChecking=accept-new", "--")
_APPS_MARKER = "__RA_GPU_COMPUTE_APPS__"
_OWNERS_MARKER = "__RA_GPU_PROC_OWNERS__"
_MEM_MARKER = "__RA_GPU_HOST_MEM__"
_CPU_MARKER = "__RA_GPU_HOST_CPU__"
_DISK_MARKER = "__RA_GPU_HOST_DISK__"
_DISK_TIMEOUT = "__DISK_TIMEOUT__=1"
_PROBE_SECTION = re.compile(
    rf"^({_APPS_MARKER}|{_OWNERS_MARKER}|{_MEM_MARKER}|{_CPU_MARKER}|{_DISK_MARKER})$", re.MULTILINE,
)
_PROBE_COMMAND = "sh -c " + shlex.quote(
    "nvidia-smi --query-gpu=index,uuid,name,memory.total,memory.used,memory.free,"
    "utilization.gpu,temperature.gpu --format=csv,noheader,nounits"
    f' && printf "\\n{_APPS_MARKER}\\n" && '
    "nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits"
    f' && {{ printf "\\n{_OWNERS_MARKER}\\n" && '
    'printf "__USER__=%s\\n__UID__=%s\\n" "$(id -un 2>/dev/null || true)" "$(id -u 2>/dev/null || true)" && '
    "ps -eo pid=,euid=,user:64= 2>/dev/null || ps -eo pid=,euid=,user= 2>/dev/null || "
    "ps -eo pid=,euid= 2>/dev/null || true; "
    f'printf "\\n{_MEM_MARKER}\\n" && cat /proc/meminfo 2>/dev/null || true; '
    f'printf "\\n{_CPU_MARKER}\\n"; '
    'cores=$(grep -c "^processor" /proc/cpuinfo 2>/dev/null) || '
    'cores=$(getconf _NPROCESSORS_ONLN 2>/dev/null) || cores=; '
    'printf "__CORES__=%s\\n__LOAD__=" "$cores" && cat /proc/loadavg 2>/dev/null || true; '
    f'printf "\\n{_DISK_MARKER}\\n__HOME__=%s\\n" "${{HOME:-/home}}" && '
    'if timeout -k 1 1 true 2>/dev/null; then '
    'for p in / "${HOME:-/home}" /tmp /data /mnt; do timeout -k 1 1 env LC_ALL=C df -Pk "$p" 2>/dev/null || true; done; '
    'elif timeout 1 true 2>/dev/null; then '
    'for p in / "${HOME:-/home}" /tmp /data /mnt; do timeout 1 env LC_ALL=C df -Pk "$p" 2>/dev/null || true; done; '
    'else LC_ALL=C df -Plk / "${HOME:-/home}" /tmp /data /mnt 2>/dev/null || LC_ALL=C df -Plk / 2>/dev/null || true; fi; }'
)
_SSH_DIAGNOSTICS = (
    ("permission denied", "SSH 认证失败，请检查本机 SSH 配置与权限。"),
    ("host key verification failed", "SSH 主机密钥验证失败，请核实本机 SSH 配置。"),
    ("could not resolve hostname", "无法解析 SSH 节点，请检查节点别名。"),
    ("connection refused", "SSH 连接被拒绝，请检查节点状态。"),
    ("no such file or directory", "远端文件或命令不存在，请检查日志路径与节点配置。"),
)
_PRIVATE_KEY_MARKER = re.compile(r"-----(BEGIN|END) ([^-\r\n]*PRIVATE KEY)-----")
_EXTRA_SECRETS = re.compile(
    r"(?<=://)[^:\s/@]{1,128}:[^\s/@]{1,256}(?=@)|\b(?:hf_[A-Za-z0-9]{6,}|"
    r"gh[pousr]_[A-Za-z0-9_]{6,}|github_pat_[A-Za-z0-9_]{6,}|xox[baprs]-[A-Za-z0-9-]{6,})\b"
    r"|(?<!\S)--(?:api[-_]key|access[-_]token|token|password|passwd|client[-_]secret)[ \t]+"
    r"""(?:"[^"\r\n]{0,512}"|'[^'\r\n]{0,512}'|[^\s]{1,512})""",
    re.IGNORECASE,
)


def _local(request: Request) -> None:
    host = request.url.hostname
    origin = request.headers.get("origin")
    peer = request.client.host if request.client else ""
    in_process = peer == "testclient" and host == "testserver"
    try:
        loopback = ip_address(peer).is_loopback
    except ValueError:
        loopback = False
    if (not (in_process or (loopback and host in {"localhost", "127.0.0.1", "::1"}))
            or (origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}")
            or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            or any(name in request.headers for name in
                   ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto"))):
        raise HTTPException(403, "GPU 集群接口仅供本机同源页面使用", headers=_NO_STORE)


class _GpuClusterRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                response = await handler(request)
            except RequestValidationError as exc:
                _local(request)
                details = []
                for error in exc.errors():
                    location = list(error["loc"])
                    if error["type"] == "extra_forbidden":
                        location = location[:-1]
                    details.append({"loc": location, "msg": error["msg"], "type": error["type"]})
                response = JSONResponse({"detail": details}, status_code=422)
            except StarletteHTTPException as exc:
                exc.headers = {**(exc.headers or {}), **_NO_STORE}
                raise
            except Exception as exc:
                logging.getLogger(__name__).error("GPU 集群接口执行失败 (%s)", type(exc).__name__)
                response = JSONResponse({"detail": "GPU 集群接口执行失败"}, status_code=500)
            response.headers.update(_NO_STORE)
            return response

        return handle


class _UnverifiedTarget(HTTPException):
    def __init__(self):
        super().__init__(503, _UNVERIFIED)


class _ProbeCancelled(Exception):
    pass


_SAFE_ALIAS_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-"


def _alias(value: str) -> str:
    if not SSH_ALIAS.fullmatch(value):
        raise ValueError("节点须使用有效的 SSH 别名。")
    return value


def _safe_ssh_alias(value: str) -> str:
    checked = _alias(value)
    return "".join(_SAFE_ALIAS_ALPHABET[_SAFE_ALIAS_ALPHABET.index(ch)] for ch in checked)


def _remote_path(value: str) -> str:
    if not _REMOTE_PATH.fullmatch(value) or ".." in value or value.endswith("/"):
        raise ValueError("远端日志须是 /home/ 下的绝对文件路径。")
    return value


def _unicode_text(value: str) -> str:
    if _SURROGATE.search(value):
        raise ValueError("文本包含无效的 Unicode 字符。")
    return value


def _pasted_text(value: str) -> str:
    _unicode_text(value)
    if len(value.encode("utf-8")) > _LOG_BYTES:
        raise ValueError("粘贴的日志不能超过 512 KiB。")
    return value


_Alias = Annotated[str, Field(max_length=64), AfterValidator(_alias)]
_RemotePath = Annotated[str, Field(max_length=1024), AfterValidator(_remote_path)]
_ShortText = Annotated[str, Field(max_length=256), AfterValidator(_unicode_text)]
_Nonnegative = Annotated[int, Field(ge=0)]
_Pid = Annotated[int, Field(gt=0)]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _SshDiscover(_Request):
    consent: bool
    include_git_hosts: bool = False


class _Node(_Request):
    alias: _Alias
    label: _ShortText = ""
    banned: bool = False
    ban_reason: Annotated[str, Field(max_length=2048), AfterValidator(_unicode_text)] = ""
    notes: Annotated[str, Field(max_length=4096), AfterValidator(_unicode_text)] = ""
    default_log_path: _RemotePath | Literal[""] = ""
    role_hint: _ShortText = ""


class _NodeList(_Request):
    nodes: Annotated[list[_Node], Field(max_length=256)]

    @model_validator(mode="after")
    def check_aliases(self):
        if len({node.alias.casefold() for node in self.nodes}) != len(self.nodes):
            raise ValueError("节点 SSH 别名不能重复。")
        return self


class _ClusterOverview(_Request):
    aliases: Annotated[list[_Alias], Field(min_length=1, max_length=32)]
    my_pids_by_alias: dict[str, Annotated[list[_Pid], Field(max_length=256)]] = Field(default_factory=dict)


class _WatchdogConfig(_Request):
    enabled: bool = WATCHDOG_DEFAULTS["enabled"]
    interval_seconds: int = Field(WATCHDOG_DEFAULTS["interval_seconds"],
                                  ge=WATCHDOG_BOUNDS["interval_seconds"][0], le=WATCHDOG_BOUNDS["interval_seconds"][1])
    consecutive_checks: int = Field(WATCHDOG_DEFAULTS["consecutive_checks"],
                                    ge=WATCHDOG_BOUNDS["consecutive_checks"][0], le=WATCHDOG_BOUNDS["consecutive_checks"][1])
    cooldown_seconds: int = Field(WATCHDOG_DEFAULTS["cooldown_seconds"],
                                  ge=WATCHDOG_BOUNDS["cooldown_seconds"][0], le=WATCHDOG_BOUNDS["cooldown_seconds"][1])
    notify_recovery: bool = WATCHDOG_DEFAULTS["notify_recovery"]
    include_unknown_owner: bool = WATCHDOG_DEFAULTS["include_unknown_owner"]
    aliases: list[_Alias] = Field(default_factory=list, max_length=256)


class _WatchdogCheckNow(_Request):
    dry_run: bool = False


class _Gpu(_Request):
    index: _Nonnegative | None = None
    uuid: _ShortText
    name: _ShortText
    memory_total_mib: _Nonnegative | None = None
    memory_used_mib: _Nonnegative | None = None
    memory_free_mib: _Nonnegative | None = None
    utilization_gpu: Annotated[int, Field(ge=0, le=100)] | None = None
    temperature_gpu: int | None = None
    is_fast: bool | None = None
    is_blackwell: bool | None = None


class _App(_Request):
    gpu_uuid: _ShortText
    pid: _Pid
    process_name: Annotated[str, Field(max_length=4096), AfterValidator(_unicode_text)] = ""
    used_memory_mib: _Nonnegative | None = None


class _Preflight(_Request):
    node_alias: _Alias
    gpus: Annotated[list[_Gpu], Field(max_length=256)]
    apps: Annotated[list[_App], Field(max_length=4096)] = Field(default_factory=list)
    selected_uuids: Annotated[list[_ShortText], Field(max_length=256)]
    task_type: Literal["train", "eval"]
    cluster_active_fast_gpus: _Nonnegative = 0
    my_pids: Annotated[list[_Pid], Field(max_length=4096)] = Field(default_factory=list)
    allow_coshare: bool = False
    requested_vram_mib: _Nonnegative | None = None
    command: Annotated[str, Field(max_length=8192), AfterValidator(_unicode_text)] = ""
    log_path: Annotated[str, Field(max_length=1024), AfterValidator(_unicode_text)] = ""
    banned: bool = False


class _Logs(_Request):
    log_text: Annotated[str, Field(max_length=_LOG_BYTES), AfterValidator(_pasted_text)] | None = None
    node_alias: _Alias | None = None
    remote_path: _RemotePath | None = None
    tail_lines: Annotated[int, Field(ge=1, le=5000)] = 300

    @model_validator(mode="after")
    def check_source(self):
        pasted = self.log_text is not None and self.node_alias is None and self.remote_path is None
        remote = self.log_text is None and self.node_alias is not None and self.remote_path is not None
        if not (pasted or remote):
            raise ValueError("请选择粘贴日志，或提供远端节点与日志路径。")
        return self


@contextmanager
def _config_lock(*, write: bool = False, cancel_event: Event | None = None):
    path = data_root() / "gpu_cluster_nodes.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a", encoding="utf-8") as lock:
            mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
            if cancel_event is None:
                fcntl.flock(lock, mode)
            else:
                while not cancel_event.is_set():
                    try:
                        fcntl.flock(lock, mode | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        cancel_event.wait(timeout=0.1)
                else:
                    raise _ProbeCancelled()
            yield path
    except (OSError, UnicodeError) as exc:
        raise HTTPException(503, "无法访问本地 GPU 节点配置。") from exc


def _load_nodes(path: Path) -> list[_Node]:
    try:
        return _NodeList.model_validate_json(path.read_bytes()).nodes
    except FileNotFoundError:
        return []
    except ValidationError as exc:
        raise HTTPException(503, "本地 GPU 节点配置无效。") from exc


def _terminate_process_tree(process: subprocess.Popen) -> None:
    """终止进程组（含可能残留的代理子进程）并回收主进程与管道；Windows 使用进程级回退。"""
    grouped = os.name != "nt" and hasattr(os, "killpg")
    try:
        if grouped:
            # 即使组长已退出，ProxyCommand 等子进程仍可能滞留同进程组并持有管道。
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except OSError:
                if process.poll() is None:
                    with suppress(OSError):
                        process.terminate()
            with suppress(subprocess.TimeoutExpired, OSError):
                process.wait(timeout=0.3)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                if process.poll() is None:
                    with suppress(OSError):
                        process.kill()
        elif process.poll() is None:
            with suppress(OSError):
                process.terminate()
            try:
                process.wait(timeout=0.3)
            except (subprocess.TimeoutExpired, OSError):
                with suppress(OSError):
                    process.kill()
        with suppress(subprocess.TimeoutExpired, OSError):
            process.wait(timeout=2.0)
    finally:
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                with suppress(OSError):
                    pipe.close()


def _interruptible_ssh(argv, *, timeout: float, cancel_event: Event):
    if cancel_event.is_set():
        raise _ProbeCancelled()
    deadline = time.monotonic() + timeout
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=(os.name != "nt"),
                          encoding="utf-8", errors="replace") as process:
        partial = None
        try:
            while not cancel_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout, output=partial.stdout if partial else None,
                                                    stderr=partial.stderr if partial else None)
                try:
                    stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
                except subprocess.TimeoutExpired as exc:
                    partial = exc
            raise _ProbeCancelled()
        except BaseException:
            # 代理命令也可能持有管道，取消时一并终止同进程组。
            _terminate_process_tree(process)
            raise


def _ssh_config_target_sync(alias: str) -> tuple[str, str]:
    argv = ["ssh", "-G", "--", _safe_ssh_alias(alias)]
    result = subprocess.run(argv, shell=False, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=2, check=True)
    fields = {}
    for line in result.stdout.splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) == 2 and parts[0].casefold() in {"hostname", "port"}:
            fields[parts[0].casefold()] = parts[1].strip()
    return fields.get("hostname", ""), fields.get("port", "")


def _ssh_config_target(alias: str, *, cancel_event: Event | None = None) -> tuple[str, str]:
    if cancel_event is None:
        return _ssh_config_target_sync(alias)
    argv = ["ssh", "-G", "--", _safe_ssh_alias(alias)]
    result = _interruptible_ssh(argv, timeout=2, cancel_event=cancel_event)
    result.check_returncode()
    fields = {}
    for line in result.stdout.splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) == 2 and parts[0].casefold() in {"hostname", "port"}:
            fields[parts[0].casefold()] = parts[1].strip()
    return fields.get("hostname", ""), fields.get("port", "")


def _discovered_target(entry: dict) -> tuple[str, str] | None:
    if entry.get("target_uncertain"):
        return None
    hostname = normalize_ssh_hostname(entry.get("hostname", entry["alias"]))
    port = normalize_ssh_port(entry.get("port", "22"))
    return (hostname, port) if hostname and port else None


def _nodes_etag(nodes: list[_Node]) -> str:
    encoded = _NodeList(nodes=nodes).model_dump_json().encode("utf-8")
    return '"' + sha256(encoded).hexdigest() + '"'


def _watchdog_etag(config: dict) -> str:
    encoded = _WatchdogConfig(**config).model_dump_json().encode("utf-8")
    return '"' + sha256(encoded).hexdigest() + '"'


def _node_view(nodes: list[_Node]) -> dict:
    return {
        "status": "ok", "nodes": [node.model_dump() for node in nodes],
        "rules_summary": {
            "cluster_fast_cap": FAST_GPU_CAP, "occupied_memory_mib": OCCUPIED_MIB,
            "coshare_margin_mib": COSHARE_MARGIN_MIB, "zero_util_memory_mib": ZERO_UTIL_MEMORY_MIB,
            "zero_util_threshold": ZERO_UTIL_THRESHOLD, "default_workspace": f"/home/{DEFAULT_ACCOUNT}",
        },
    }


def _redact_private_keys(text: str) -> str:
    parts = []
    end = 0
    begin = None
    for marker in _PRIVATE_KEY_MARKER.finditer(text):
        if marker.start() < end:
            continue
        if marker[1] == "BEGIN":
            if begin is None:
                begin = marker
            continue
        if begin is not None and begin[2] == marker[2]:
            start, block_end = begin.start(), marker.end()
        else:
            # tail 可能从私钥正文中间开始，整段都按敏感内容处理。
            start, block_end = end, text.find("\n", marker.end())
            if block_end == -1:
                block_end = len(text)
        parts.extend((text[end:start], "[REDACTED]", "\n" * text.count("\n", start, block_end)))
        end, begin = block_end, None
    if begin is not None:
        parts.extend((text[end:begin.start()], "[REDACTED]", "\n" * text.count("\n", begin.start())))
    else:
        parts.append(text[end:])
    return "".join(parts)


def _redact_log(text: str) -> str:
    text = _redact_private_keys(strip_ansi(text))
    return _EXTRA_SECRETS.sub("[REDACTED]", redact_relay_secrets(text))


def _parse_probe_output(alias: str, output: str, explicit_pids: set[int] | None = None) -> dict:
    cards, *parts = _PROBE_SECTION.split(output.replace("\r\n", "\n"))
    sections = dict(zip(parts[::2], parts[1::2]))
    gpus = parse_nvidia_smi_gpus(cards)
    if _APPS_MARKER not in sections or (not gpus and "no devices were found" not in cards.casefold()):
        raise HTTPException(502, "未收到可识别的 nvidia-smi GPU 数据。")
    apps = parse_nvidia_smi_apps(sections[_APPS_MARKER])
    owners_output = sections.get(_OWNERS_MARKER, "")
    current_user, current_uid, pid_owners = parse_process_owners(owners_output)
    owners = identify_own_gpu_usage(gpus, apps, current_uid, pid_owners, explicit_pids)
    own_pids = set(owners["own_pids"])
    unknown_pids = set(owners["unknown_owner_pids"])
    usernames = parse_process_user_map(owners_output)
    for app in apps:
        app.update(process_name=sanitize_process_name(app["process_name"]),
                   owner_user=usernames.get(app["pid"]), is_own=app["pid"] in own_pids)
    zero_util_alerts = detect_zero_util_alerts(gpus, apps)
    for alert in zero_util_alerts:
        pids = alert["pids"]
        alert.update(involves_own=any(pid in own_pids for pid in pids),
                     owner_unknown=not pids or any(pid in unknown_pids for pid in pids))
    memory = parse_host_memory(sections.get(_MEM_MARKER, ""))
    cpu = parse_host_cpu(sections.get(_CPU_MARKER, ""))
    disk_output = sections.get(_DISK_MARKER, "")
    disks_unavailable = _DISK_TIMEOUT in disk_output.splitlines()
    disks = [] if disks_unavailable else parse_host_disks(disk_output)
    host_metrics = None
    if memory or cpu or disks or disks_unavailable:
        host_metrics = {"memory": memory, "cpu": cpu, "disks": disks}
        if disks_unavailable:
            host_metrics["disks_unavailable"] = True
    return {
        "status": "ok", "node_alias": alias, "gpus": gpus, "apps": apps,
        "host_metrics": host_metrics,
        "zero_util_alerts": zero_util_alerts,
        "half_quota_limit": half_quota_limit(len(gpus)),
        "free_gpus": [gpu for gpu in gpus if is_free_gpu(gpu)],
        "current_user": current_user, "current_uid": current_uid,
        **owners,
    }


class GpuWatchdogService:
    """串行评估手动与后台采样，配置变更时丢弃旧配置下的在途采样。"""

    def __init__(self, probe, push_alert, ready_push_channels):
        self._path = data_root() / "gpu_watchdog_config.json"
        self._probe = probe
        self._push = push_alert
        self._ready = ready_push_channels
        self._lock = Lock()
        self._check_lock = Lock()
        self._wake = Event()
        self._cancel = Event()
        self._active_cancel: Event | None = None
        self._thread: Thread | None = None
        self._started = False
        self._last_check_at = None
        self._last_error = None
        self._notifications = deque(maxlen=20)
        self._config = self._load()
        self._tracker = GpuIdleWatchdogTracker(self._config)

    def _load(self) -> dict:
        try:
            return normalize_watchdog_config(_WatchdogConfig.model_validate_json(self._path.read_bytes()).model_dump())
        except FileNotFoundError:
            return normalize_watchdog_config(None)
        except (OSError, ValidationError):
            self._last_error = "无法读取 GPU 守护配置，已保持关闭。"
            return normalize_watchdog_config(None)

    def _ensure_thread(self):
        if self._started and self._config["enabled"] and self._thread is None:
            self._thread = Thread(target=self._loop, name="gpu-idle-watchdog", daemon=True)
            self._thread.start()

    def start(self):
        with self._lock:
            if self._started:
                return
            self._last_error = None
            self._config = self._load()
            self._tracker = GpuIdleWatchdogTracker(self._config)
            self._cancel = Event()
            self._started = True
            self._ensure_thread()

    def stop(self):
        with self._lock:
            self._started = False
            self._cancel.set()
            if self._active_cancel is not None:
                self._active_cancel.set()
            self._wake.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=2)

    def save(self, body: _WatchdogConfig, if_match: str | None = None):
        config = normalize_watchdog_config(body.model_dump())
        with self._lock:
            if if_match is not None and if_match != _watchdog_etag(self._config):
                raise HTTPException(412, "守护配置已在其他窗口更新，请重新读取后再保存。")
            try:
                atomic_json_write(self._path, config)
            except OSError as exc:
                raise HTTPException(503, "无法保存 GPU 守护配置。") from exc
            if config != self._config:
                if any(config[key] != self._config[key] for key in ("enabled", "aliases", "include_unknown_owner")):
                    self._cancel.set()
                    if self._active_cancel is not None:
                        self._active_cancel.set()
                    self._cancel = Event()
                    self._tracker = GpuIdleWatchdogTracker(config)
                else:
                    self._tracker.config = config
                self._config = config
                self._wake.set()
            self._last_error = None
            self._ensure_thread()
            result = self._snapshot_locked()
        return self._with_ready_channels(result)

    def snapshot(self) -> dict:
        with self._lock:
            result = self._snapshot_locked()
        return self._with_ready_channels(result)

    def _snapshot_locked(self) -> dict:
        config = deepcopy(self._config)
        state = self._tracker.snapshot_state()
        runtime = {
            "running": self._started and config["enabled"] and self._thread is not None,
            "last_check_at": self._last_check_at, "last_error": self._last_error,
            "tracked_idle_count": state["tracked_idle_count"], "active_alert_uuids": state["active_alert_uuids"],
            "telemetry_degraded": state["telemetry_degraded"], "recent_notifications": deepcopy(list(self._notifications)),
        }
        return {"status": "ok", "config": config, "runtime": runtime}

    def _with_ready_channels(self, result: dict) -> dict:
        try:
            available = self._ready()
            channels = [channel for channel in ("feishu", "telegram") if channel in available]
        except Exception:
            channels = []
        result["runtime"]["im_push_ready_channels"] = channels
        return result

    def _loop(self):
        try:
            while True:
                with self._lock:
                    if not self._started or not self._config["enabled"]:
                        return
                    interval, cancel = self._config["interval_seconds"], self._cancel
                    self._wake.clear()
                if not self._wake.wait(timeout=interval):
                    self.check_now(expected_cancel=cancel)
        finally:
            with self._lock:
                self._thread = None
                self._ensure_thread()

    def check_now(self, *, dry_run: bool = False, expected_cancel: Event | None = None,
                  cancel_event: Event | None = None) -> dict:
        if not self._check_lock.acquire(blocking=False):
            return {"status": "busy", "detail": "已有巡检正在执行，请稍后重试。"}
        try:
            with self._lock:
                if self._cancel.is_set() or (expected_cancel is not None and expected_cancel is not self._cancel):
                    return {"status": "cancelled"}
                aliases, cancel = self._config["aliases"], cancel_event or self._cancel
                initial_tracker = self._tracker
                self._active_cancel = cancel
                if cancel.is_set():
                    return {"status": "cancelled"}
            try:
                overview = self._probe(aliases, cancel)
                if overview["status"] == "cancelled" or cancel.is_set():
                    return {"status": "cancelled"}
                summary = overview["summary"]
                now = time.time()
                with self._lock:
                    if cancel.is_set() or (not dry_run and self._tracker is not initial_tracker):
                        return {"status": "cancelled"}
                    tracker = deepcopy(self._tracker) if dry_run else self._tracker
                    events = tracker.evaluate_snapshot(overview, now=now)
                    if not dry_run:
                        self._last_check_at = now
                        self._last_error = (
                            f"{summary['failed_nodes']} 台 GPU 节点探查失败。" if summary["failed_nodes"] else None
                        )
            except Exception:
                with self._lock:
                    if cancel.is_set() or self._tracker is not initial_tracker:
                        return {"status": "cancelled"}
                    detail = "无法完成 GPU 守护巡检，请检查本地节点配置。"
                    if not dry_run:
                        self._last_check_at = time.time()
                        self._last_error = detail
                    return {"status": "failed", "detail": detail}
            notifications = []
            stale = False
            if not dry_run:
                for event in events:
                    if cancel.is_set():
                        break
                    receipt = {
                        "timestamp": now, "kind": event["kind"], "node_alias": event["node_alias"],
                        "gpu_uuid": event["gpu_uuid"], "result": self._send(event, cancel),
                    }
                    with self._lock:
                        if self._tracker is not tracker:
                            stale = True
                            break
                        tracker.record_delivery(event, delivered=receipt["result"]["sent"] > 0, now=time.time())
                        self._notifications.append(receipt)
                    notifications.append(receipt)
            nodes = [{key: node[key] for key in ("node_alias", "status")} for node in overview["nodes"]]
            return {"status": "cancelled" if (stale or cancel.is_set()) else "ok", "dry_run": dry_run,
                    "summary": summary, "nodes": nodes,
                    "events": events, "notifications": notifications}
        finally:
            with self._lock:
                self._active_cancel = None
            self._check_lock.release()

    def _send(self, event: dict, cancel: Event) -> dict:
        try:
            result = self._push(event["title"], event["body"], severity=event["severity"], cancel=cancel)
            counts = {key: value if type(value) is int and value >= 0 else 0
                      for key in ("sent", "failed", "cancelled") for value in [result.get(key, 0)]}
            if not counts["cancelled"]:
                del counts["cancelled"]
            return {"status": "ok" if counts["sent"] else "failed", **counts}
        except Exception:
            return {"status": "failed", "sent": 0, "failed": 0}


def register_gpu_cluster_routes(
    app: FastAPI, *, ssh_runner=None, ssh_target_resolver=None, ssh_config_path: Path | None = None,
    push_alert=None, ready_push_channels=None,
) -> None:
    """可注入 SSH 执行器、离线目标解析函数与本机配置路径。"""
    routes = APIRouter(prefix=_PREFIX, route_class=_GpuClusterRoute, dependencies=[Depends(_local)])
    run = subprocess.run if ssh_runner is None else ssh_runner

    # 不再给全站注册 @app.middleware("http")；命中路由已由 _GpuClusterRoute 附带 Cache-Control: no-store，
    # 未命中路由（404/405）仅在 HTTP 异常路径按前缀补齐 no-store，对全站正常请求零开销。
    prev_http_handler = app.exception_handlers.get(StarletteHTTPException) or http_exception_handler
    if not getattr(prev_http_handler, "_gpu_cluster_no_store", False):
        async def _gpu_cluster_http_exception_handler(request: Request, exc: StarletteHTTPException):
            if inspect.iscoroutinefunction(prev_http_handler):
                response = await prev_http_handler(request, exc)
            else:
                response = await run_in_threadpool(prev_http_handler, request, exc)
            path = request.url.path
            if path == _PREFIX or path.startswith(_PREFIX + "/"):
                response.headers.update(_NO_STORE)
            return response

        _gpu_cluster_http_exception_handler._gpu_cluster_no_store = True  # type: ignore[attr-defined]
        app.add_exception_handler(StarletteHTTPException, _gpu_cluster_http_exception_handler)

    def target_sync(alias: str) -> tuple[str, str] | None:
        try:
            raw_host, raw_port = (ssh_target_resolver(alias)
                                  if ssh_target_resolver is not None else _ssh_config_target_sync(alias))
            hostname = normalize_ssh_hostname(raw_host.strip())
            port = normalize_ssh_port(str(raw_port).strip())
            if hostname and port:
                return hostname, port
        except Exception:
            pass
        return None

    def target_interruptible(alias: str, cancel_event: Event) -> tuple[str, str] | None:
        try:
            raw_host, raw_port = (ssh_target_resolver(alias)
                                  if ssh_target_resolver is not None
                                  else _ssh_config_target(alias, cancel_event=cancel_event))
            hostname = normalize_ssh_hostname(raw_host.strip())
            port = normalize_ssh_port(str(raw_port).strip())
            if hostname and port:
                return hostname, port
        except _ProbeCancelled:
            raise
        except Exception:
            # 解析失败和无效字段都不能当成已核实的主机。
            pass
        return None

    def target_checker(cancel_event: Event | None = None, *, strict_host_identity: bool = False,
                       resolver=None):
        targets = {}
        resolve_lock = Lock()
        resolve_fn = target_sync if resolver is None else resolver

        def resolve_once(alias: str) -> tuple[str, str] | None:
            # 连核实失败也在本次请求内缓存，并避免并发复核重复解析新别名。
            with resolve_lock:
                if cancel_event is not None and cancel_event.is_set():
                    raise _ProbeCancelled()
                if alias not in targets:
                    targets[alias] = resolve_fn(alias)
                return targets[alias]

        @cache
        def banned_targets(aliases: tuple[str, ...]) -> dict[tuple[str, str], str] | None:
            endpoints = {}
            for alias in aliases:
                endpoint = resolve_once(alias)
                if endpoint is None:
                    return None
                endpoints.setdefault(endpoint, alias.casefold())
            return endpoints

        def ip_endpoint(endpoint: tuple[str, str]) -> tuple[str, str]:
            host, port = endpoint
            address = ip_address(host.partition("%")[0])
            return str(getattr(address, "ipv4_mapped", None) or address), port

        def check_target(nodes: list[_Node], alias: str) -> tuple[_Node | None, _Node | None]:
            by_alias = {node.alias.casefold(): node for node in nodes}
            saved = by_alias.get(alias.casefold())
            if saved and saved.banned:
                return saved, saved
            banned_aliases = tuple(node.alias for node in nodes if node.banned)
            if not banned_aliases:
                return saved, None
            requested = resolve_once(saved.alias if saved else alias)
            if requested is None or (blocked := banned_targets(banned_aliases)) is None:
                raise _UnverifiedTarget()
            match = blocked.get(requested)
            if match is None and strict_host_identity:
                try:
                    blocked_ips = {ip_endpoint(endpoint): name for endpoint, name in blocked.items()}
                    match = blocked_ips.get(ip_endpoint(requested))
                except ValueError as exc:
                    raise _UnverifiedTarget() from exc
            return saved, by_alias.get(match)

        return check_target

    def probe_lock(cancel_event, interruptible):
        return _config_lock(cancel_event=cancel_event) if interruptible else _config_lock()

    def _ssh_timeout_output(exc: subprocess.TimeoutExpired, partial_after_marker: str | None) -> str:
        if partial_after_marker == _DISK_MARKER:
            partial = exc.stdout or ""
            if isinstance(partial, bytes):
                partial = partial.decode("utf-8", errors="replace")
            partial = partial.replace("\r\n", "\n")
            marker = re.search(rf"^{_DISK_MARKER}\n", partial, re.MULTILINE)
            if marker:
                return partial[:marker.end()] + f"{_DISK_TIMEOUT}\n"
        raise HTTPException(504, "SSH 查询超时，请稍后重试。") from exc

    def _finish_ssh_result(result) -> str:
        if result.returncode:
            # SSH 错误可能含远端传入的任意内容，只返回对应的固定诊断。
            stderr = (result.stderr or "").casefold()
            diagnostic = next((message for clue, message in _SSH_DIAGNOSTICS if clue in stderr),
                              "SSH 查询失败，请检查节点网络、认证和远端命令。")
            raise HTTPException(502, diagnostic)
        return result.stdout or ""

    def _execute_ssh_command(alias: str, argv_tail: tuple[str, ...], *, executor, check_target,
                             lock_cm, cancel_event: Event | None = None,
                             partial_after_marker: str | None = None) -> str:
        with lock_cm as path:
            node, banned = check_target(_load_nodes(path), alias)
            if banned:
                raise HTTPException(403, _BANNED)
            if node is None:
                raise HTTPException(404, "节点未在本地配置中登记，请先保存节点后再执行只读 SSH 查询。")
            if cancel_event is not None and cancel_event.is_set():
                raise _ProbeCancelled()
            argv = [*_SSH, node.alias, *argv_tail]
            try:
                result = executor(argv)
            except subprocess.TimeoutExpired as exc:
                return _ssh_timeout_output(exc, partial_after_marker)
            except OSError as exc:
                raise HTTPException(502, "本机无法运行 SSH。") from exc
        return _finish_ssh_result(result)

    def _run_sync_executor(argv: list[str]):
        return run(argv, shell=False, capture_output=True, encoding="utf-8", errors="replace", timeout=12)

    def _ssh_exec(alias: str, argv_tail: tuple[str, ...], *, check_target=None, cancel_event: Event,
                  partial_after_marker: str | None = None) -> str:
        if cancel_event.is_set():
            raise _ProbeCancelled()
        check = (target_checker(cancel_event, resolver=lambda a: target_interruptible(a, cancel_event))
                 if check_target is None else check_target)
        executor = (_run_sync_executor if ssh_runner is not None
                    else (lambda argv: _interruptible_ssh(argv, timeout=12, cancel_event=cancel_event)))
        return _execute_ssh_command(
            alias, argv_tail, executor=executor, check_target=check,
            lock_cm=_config_lock(cancel_event=cancel_event), cancel_event=cancel_event,
            partial_after_marker=partial_after_marker,
        )

    def ssh_sync(alias: str, *command: str, check_target=None, partial_after_marker: str | None = None) -> str:
        # 同步路由路径不经过 _interruptible_ssh，避免可中断子进程包装器承接同步调用入口。
        check = target_checker() if check_target is None else check_target
        return _execute_ssh_command(
            alias, command, executor=_run_sync_executor, check_target=check,
            lock_cm=_config_lock(), cancel_event=None,
            partial_after_marker=partial_after_marker,
        )

    @routes.get("/nodes")
    def get_nodes(response: Response) -> dict:
        with _config_lock() as path:
            nodes = _load_nodes(path)
            response.headers["ETag"] = _nodes_etag(nodes)
            return _node_view(nodes)

    @routes.put("/nodes")
    def put_nodes(body: _NodeList, response: Response, if_match: Annotated[str | None, Header()] = None) -> dict:
        with _config_lock(write=True) as path:
            if if_match is not None and if_match != _nodes_etag(_load_nodes(path)):
                raise HTTPException(412, "节点配置已在其他窗口更新，请重新读取后再合并保存。")
            atomic_json_write(path, body.model_dump())
        response.headers["ETag"] = _nodes_etag(body.nodes)
        return _node_view(body.nodes)

    @routes.post("/ssh-config/discover")
    def discover_ssh_config(body: _SshDiscover) -> dict:
        if not body.consent:
            raise HTTPException(403, "请先明确授权后，再只读解析本机 ~/.ssh/config。")
        try:
            cfg_path = ssh_config_path if ssh_config_path is not None else Path.home() / ".ssh" / "config"
            config = read_ssh_config(cfg_path)
            result = config.discover(include_git_hosts=body.include_git_hosts)
        except (OSError, RuntimeError) as exc:
            raise HTTPException(503, "无法读取本机 SSH 配置，请检查文件权限后重试。") from exc
        with _config_lock() as path:
            nodes = _load_nodes(path)
        saved = {node.alias.casefold(): node for node in nodes}
        # 包含只匹配通配条件或被 Git 过滤的已登记别名。整个发现路径只使用内存快照。
        banned_aliases = [node.alias for node in nodes if node.banned]
        checked = {}
        if result["candidates"] and not (config.truncated_reason or config.partial):
            checked = config.saved_entries(banned_aliases)
        incomplete = bool(config.truncated_reason or config.partial)
        banned_targets = {}
        banned_uncertain = False
        for alias, entry in checked.items():
            endpoint = _discovered_target(entry)
            if endpoint is None:
                banned_uncertain = True
            else:
                banned_targets.setdefault(endpoint, alias)
        for candidate in result["candidates"]:
            existing = saved.get(candidate["alias"].casefold())
            endpoint = _discovered_target(candidate)
            banned_alias = banned_targets.get(endpoint, "") if not incomplete else ""
            candidate.update(
                already_saved=existing is not None,
                saved_banned=bool(existing and existing.banned),
                matches_banned_target=bool(banned_alias),
                banned_match_alias=banned_alias,
                target_uncertain=incomplete or endpoint is None or (banned_uncertain and not banned_alias),
            )
        if incomplete or banned_uncertain or any(entry["target_uncertain"] for entry in result["candidates"]):
            result["target_uncertain"] = True
        return {"status": "ok", "source_summary": "~/.ssh/config", **result, **config.flags()}

    @routes.post("/nodes/{alias}/probe")
    def probe(alias: _Alias) -> dict:
        return _parse_probe_output(alias, ssh_sync(alias, _PROBE_COMMAND, partial_after_marker=_DISK_MARKER))

    def probe_overview(aliases: list[str], cancel_event: Event, *, my_pids_by_alias=None,
                       interruptible=False, strict_host_identity: bool = False,
                       check_target=None, node_runner=None) -> dict:
        unique_aliases = {}
        for alias in aliases:
            unique_aliases.setdefault(alias.casefold(), alias)
        aliases = list(unique_aliases.values())
        explicit_pids = {alias.casefold(): set(pids) for alias, pids in (my_pids_by_alias or {}).items()}
        results = {}
        allowed = []
        checker = (check_target if check_target is not None else target_checker(
            cancel_event,
            strict_host_identity=strict_host_identity,
            resolver=(lambda a: target_interruptible(a, cancel_event)) if interruptible else target_sync,
        ))
        runner = (node_runner if node_runner is not None else
                  ((lambda a: _ssh_exec(a, (_PROBE_COMMAND,), check_target=checker, cancel_event=cancel_event,
                                        partial_after_marker=_DISK_MARKER))
                   if interruptible else
                   (lambda a: ssh_sync(a, _PROBE_COMMAND, check_target=checker,
                                       partial_after_marker=_DISK_MARKER))))
        with probe_lock(cancel_event, interruptible) as path:
            configured = _load_nodes(path)
            for alias in aliases:
                if cancel_event.is_set():
                    return {"status": "cancelled"}
                try:
                    node, banned = checker(configured, alias)
                except _UnverifiedTarget:
                    results[alias] = {"node_alias": alias, "status": "unverified", "error": _UNVERIFIED}
                    continue
                except _ProbeCancelled:
                    return {"status": "cancelled"}
                if banned:
                    results[alias] = {"node_alias": alias, "status": "banned", "error": _BANNED}
                elif node is None:
                    results[alias] = {"node_alias": alias, "status": "unregistered", "error": _UNREGISTERED}
                else:
                    allowed.append(alias)

        def probe_node(alias: str) -> dict | None:
            try:
                # 每个线程用既有 SSH 路径的共享锁复核，避免排队期间配置变化。
                output = runner(alias)
                return _parse_probe_output(alias, output, explicit_pids.get(alias.casefold()))
            except _ProbeCancelled:
                return None
            except _UnverifiedTarget:
                return {"node_alias": alias, "status": "unverified", "error": _UNVERIFIED}
            except HTTPException as exc:
                if exc.status_code == 403:
                    return {"node_alias": alias, "status": "banned", "error": _BANNED}
                if exc.status_code == 404:
                    return {"node_alias": alias, "status": "unregistered", "error": _UNREGISTERED}
                return {"node_alias": alias, "status": "failed", "error": exc.detail}
            except Exception as exc:
                logging.getLogger(__name__).error("GPU 节点探查失败 (%s)", type(exc).__name__)
                return {"node_alias": alias, "status": "failed", "error": "GPU 节点探查失败，请稍后重试。"}

        if allowed and not cancel_event.is_set():
            workers = min(4, len(allowed))
            queued = iter(allowed)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pending = {pool.submit(probe_node, alias) for alias in islice(queued, workers)}
                while pending and not cancel_event.is_set():
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for finished in done:
                        result = finished.result()
                        if result is not None:
                            results[result["node_alias"]] = result
                        if not cancel_event.is_set() and (alias := next(queued, None)) is not None:
                            pending.add(pool.submit(probe_node, alias))
        if cancel_event.is_set():
            return {"status": "cancelled"}
        nodes = [results[alias] for alias in aliases]
        summary = summarize_cluster_overview(nodes)
        statuses = {item["node_alias"].casefold(): item["status"] for item in nodes}
        try:
            with probe_lock(cancel_event, interruptible) as path:
                latest = _load_nodes(path)
            same_targets = ([(node.alias, node.banned) for node in latest]
                            == [(node.alias, node.banned) for node in configured])
        except HTTPException:
            same_targets = False
        summary["all_registered_nodes_probed"] = same_targets and all(
            node.banned or statuses.get(node.alias.casefold()) in {"ok", "banned"} for node in configured
        )
        return {"status": "ok", "nodes": nodes, "summary": summary}

    async def probe_until_disconnect(request: Request, operation) -> dict:
        cancel_event = Event()

        async def watch_disconnect():
            while not await request.is_disconnected():
                if (await request.receive())["type"] == "http.disconnect":
                    break
            cancel_event.set()

        listener = asyncio.create_task(watch_disconnect())
        try:
            return await run_in_threadpool(operation, cancel_event)
        finally:
            cancel_event.set()
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener

    @routes.post("/cluster-overview")
    async def cluster_overview(body: _ClusterOverview, request: Request) -> dict:
        def _run_overview(cancel: Event) -> dict:
            checker = target_checker(cancel, resolver=target_sync)
            return probe_overview(
                body.aliases, cancel, my_pids_by_alias=body.my_pids_by_alias,
                check_target=checker,
                node_runner=lambda a: ssh_sync(a, _PROBE_COMMAND, check_target=checker,
                                               partial_after_marker=_DISK_MARKER),
            )
        return await probe_until_disconnect(request, _run_overview)

    def probe_registered(aliases: list[str], cancel: Event, *, alias: str | None = None, interruptible=False) -> dict:
        with probe_lock(cancel, interruptible) as path:
            nodes = _load_nodes(path)
        if alias is not None:
            node = next((node for node in nodes if node.alias.casefold() == alias.casefold()), None)
            if node is None or node.banned:
                status, error = ("banned", _BANNED) if node else ("unregistered", _UNREGISTERED)
                return {"status": status, "nodes": [{"node_alias": alias, "status": status, "error": error}]}
            selected = [node.alias]
        else:
            allowed = {name.casefold() for name in aliases}
            selected = [node.alias for node in nodes if not node.banned
                        and (not allowed or node.alias.casefold() in allowed)]
        return probe_overview(selected, cancel, interruptible=interruptible, strict_host_identity=True)

    def push_watchdog(title, body, *, severity, cancel):
        hook = push_alert if push_alert is not None else getattr(app.state, "im_bot_push_alert", None)
        if hook is None:
            return {}
        from app.backend.im_bot_gateway import _IM_CANCEL_EVENT

        token = _IM_CANCEL_EVENT.set(cancel)
        try:
            return hook(title, body, severity=severity, require_gpu_flag=True)
        finally:
            _IM_CANCEL_EVENT.reset(token)

    def ready_watchdog():
        hook = (ready_push_channels if ready_push_channels is not None
                else getattr(app.state, "im_bot_ready_push_channels", None))
        return hook(require_gpu_flag=True) if hook is not None else []

    watchdog = GpuWatchdogService(
        lambda aliases, cancel: probe_registered(aliases, cancel, interruptible=True),
        push_watchdog, ready_watchdog,
    )

    def im_overview(*, alias=None):
        from app.backend.im_bot_gateway import _IM_CANCEL_EVENT

        cancel = _IM_CANCEL_EVENT.get()
        return probe_registered([], cancel or Event(), alias=alias, interruptible=cancel is not None)

    app.state.gpu_cluster_overview = im_overview
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def watchdog_lifespan(application):
        async with lifespan(application) as state:
            watchdog.start()
            try:
                yield state
            finally:
                await run_in_threadpool(watchdog.stop)

    app.router.lifespan_context = watchdog_lifespan

    @routes.get("/watchdog")
    def get_watchdog(response: Response) -> dict:
        result = watchdog.snapshot()
        response.headers["ETag"] = _watchdog_etag(result["config"])
        return result

    @routes.put("/watchdog")
    def put_watchdog(body: _WatchdogConfig, response: Response,
                     if_match: Annotated[str | None, Header()] = None) -> dict:
        result = watchdog.save(body, if_match)
        response.headers["ETag"] = _watchdog_etag(result["config"])
        return result

    @routes.post("/watchdog/check-now")
    async def check_watchdog(request: Request, body: _WatchdogCheckNow | None = None) -> dict:
        result = await probe_until_disconnect(request, lambda cancel: watchdog.check_now(
            dry_run=body.dry_run if body else False, cancel_event=cancel,
        ))
        return {**result, "runtime": watchdog.snapshot()["runtime"]}

    @routes.post("/preflight")
    def preflight(body: _Preflight) -> dict:
        with _config_lock() as path:
            _, banned = target_checker()(_load_nodes(path), body.node_alias)
        node = {
            "alias": body.node_alias, "banned": body.banned or banned is not None,
            "ban_reason": banned.ban_reason if banned else "",
            "gpus": [gpu.model_dump() for gpu in body.gpus], "apps": [process.model_dump() for process in body.apps],
        }
        verdict = evaluate_preflight(node, body.selected_uuids, body.task_type, body.cluster_active_fast_gpus,
                                     set(body.my_pids), body.allow_coshare, body.requested_vram_mib)
        launch_command = None
        if verdict["allowed"]:
            try:
                launch_command = build_compliant_launch(body.selected_uuids, node["gpus"], body.command, body.log_path)
            except ValueError as exc:
                verdict["allowed"] = False
                verdict["violations"].append({"code": "INVALID_LAUNCH", "severity": "block", "message": str(exc)})
        return {"status": "ok", **verdict, "launch_command": launch_command}

    @routes.post("/logs/parse")
    def parse_logs(body: _Logs) -> dict:
        truncated = False
        if body.log_text is None:
            raw = ssh_sync(body.node_alias, "tail", "-n", str(body.tail_lines), "--", body.remote_path)
            redacted = _redact_log(raw)
            encoded = redacted.encode("utf-8")
            truncated = len(encoded) > _LOG_BYTES
            if truncated:
                start = len(encoded) - _LOG_BYTES
                # 从完整行边界解码，避免留下半个 UTF-8 字符。
                if encoded[start - 1] != 10:
                    newline = encoded.find(b"\n", start)
                    start = newline + 1 if newline != -1 else len(encoded)
                redacted = encoded[start:].decode("utf-8")
        else:
            redacted = _redact_log(body.log_text)
        metrics = parse_training_metrics(redacted)
        return {
            "status": "ok", **metrics, "truncated": truncated,
            "tail_excerpt": redacted[-_TAIL_EXCERPT_CHARS:],
        }

    app.include_router(routes)
