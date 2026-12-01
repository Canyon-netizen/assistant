"""本机 GPU 集群配置、只读 SSH 查询及防封号体检。"""
from __future__ import annotations

import asyncio
import fcntl
import logging
import re
import shlex
import subprocess
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from functools import cache
from hashlib import sha256
from ipaddress import ip_address
from itertools import islice
from pathlib import Path
from threading import Event, Lock
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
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
    r"(?<=://)[^:\s/@]+:[^\s/@]+(?=@)|\b(?:hf_[A-Za-z0-9]{6,}|"
    r"gh[pousr]_[A-Za-z0-9_]{6,}|github_pat_[A-Za-z0-9_]{6,}|xox[baprs]-[A-Za-z0-9-]{6,})\b"
    r"|(?<!\S)--(?:api[-_]key|access[-_]token|token|password|passwd|client[-_]secret)[ \t]+"
    r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)""",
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


def _alias(value: str) -> str:
    if not SSH_ALIAS.fullmatch(value):
        raise ValueError("节点须使用有效的 SSH 别名。")
    return value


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
def _config_lock(*, write: bool = False):
    path = data_root() / "gpu_cluster_nodes.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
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


def _ssh_config_target(alias: str) -> tuple[str, str]:
    result = subprocess.run(["ssh", "-G", "--", alias], shell=False, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=2, check=True)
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


def register_gpu_cluster_routes(
    app: FastAPI, *, ssh_runner=None, ssh_target_resolver=None, ssh_config_path: Path | None = None,
) -> None:
    """可注入 SSH 执行器、离线目标解析函数与本机配置路径。"""
    routes = APIRouter(prefix=_PREFIX, route_class=_GpuClusterRoute, dependencies=[Depends(_local)])
    run = subprocess.run if ssh_runner is None else ssh_runner
    resolve = _ssh_config_target if ssh_target_resolver is None else ssh_target_resolver

    @app.middleware("http")
    async def gpu_cluster_no_store(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == _PREFIX or path.startswith(_PREFIX + "/"):
            response.headers.update(_NO_STORE)
        return response

    def target(alias: str) -> tuple[str, str] | None:
        try:
            raw_host, raw_port = resolve(alias)
            hostname = normalize_ssh_hostname(raw_host.strip())
            port = normalize_ssh_port(str(raw_port).strip())
            if hostname and port:
                return hostname, port
        except Exception:
            # 解析失败和无效字段都不能当成已核实的主机。
            pass
        return None

    def target_checker(cancel_event: Event | None = None):
        targets = {}
        resolve_lock = Lock()

        def resolve_once(alias: str) -> tuple[str, str] | None:
            # 连核实失败也在本次请求内缓存，并避免并发复核重复解析新别名。
            with resolve_lock:
                if cancel_event is not None and cancel_event.is_set():
                    raise _ProbeCancelled()
                if alias not in targets:
                    targets[alias] = target(alias)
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
            return saved, by_alias.get(blocked.get(requested, ""))

        return check_target

    def ssh(alias: str, *command: str, check_target=None, cancel_event: Event | None = None,
            partial_after_marker: str | None = None) -> str:
        if cancel_event is not None and cancel_event.is_set():
            raise _ProbeCancelled()
        # 共享锁把封禁检查与本次 SSH 请求放在同一个配置版本内。
        with _config_lock() as path:
            check = target_checker() if check_target is None else check_target
            node, banned = check(_load_nodes(path), alias)
            if banned:
                raise HTTPException(403, _BANNED)
            if node is None:
                raise HTTPException(404, "节点未在本地配置中登记，请先保存节点后再执行只读 SSH 查询。")
            if cancel_event is not None and cancel_event.is_set():
                raise _ProbeCancelled()
            try:
                result = run([*_SSH, node.alias, *command], shell=False, capture_output=True,
                             encoding="utf-8", errors="replace", timeout=12)
            except subprocess.TimeoutExpired as exc:
                if partial_after_marker == _DISK_MARKER:
                    partial = exc.stdout or ""
                    if isinstance(partial, bytes):
                        partial = partial.decode("utf-8", errors="replace")
                    partial = partial.replace("\r\n", "\n")
                    marker = re.search(rf"^{_DISK_MARKER}\n", partial, re.MULTILINE)
                    if marker:
                        return partial[:marker.end()] + f"{_DISK_TIMEOUT}\n"
                raise HTTPException(504, "SSH 查询超时，请稍后重试。") from exc
            except OSError as exc:
                raise HTTPException(502, "本机无法运行 SSH。") from exc
        if result.returncode:
            # SSH 错误可能含远端传入的任意内容，只返回对应的固定诊断。
            stderr = (result.stderr or "").casefold()
            diagnostic = next((message for clue, message in _SSH_DIAGNOSTICS if clue in stderr),
                              "SSH 查询失败，请检查节点网络、认证和远端命令。")
            raise HTTPException(502, diagnostic)
        return result.stdout or ""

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
        return _parse_probe_output(alias, ssh(alias, _PROBE_COMMAND, partial_after_marker=_DISK_MARKER))

    def probe_overview(body: _ClusterOverview, cancel_event: Event) -> dict:
        unique_aliases = {}
        for alias in body.aliases:
            unique_aliases.setdefault(alias.casefold(), alias)
        aliases = list(unique_aliases.values())
        explicit_pids = {alias.casefold(): set(pids) for alias, pids in body.my_pids_by_alias.items()}
        results = {}
        allowed = []
        check_target = target_checker(cancel_event)
        with _config_lock() as path:
            configured = _load_nodes(path)
            for alias in aliases:
                if cancel_event.is_set():
                    return {"status": "cancelled"}
                try:
                    node, banned = check_target(configured, alias)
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
                output = ssh(alias, _PROBE_COMMAND, check_target=check_target, cancel_event=cancel_event,
                             partial_after_marker=_DISK_MARKER)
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
            with _config_lock() as path:
                latest = _load_nodes(path)
            same_targets = ([(node.alias, node.banned) for node in latest]
                            == [(node.alias, node.banned) for node in configured])
        except HTTPException:
            same_targets = False
        summary["all_registered_nodes_probed"] = same_targets and all(
            node.banned or statuses.get(node.alias.casefold()) in {"ok", "banned"} for node in configured
        )
        return {"status": "ok", "nodes": nodes, "summary": summary}

    @routes.post("/cluster-overview")
    async def cluster_overview(body: _ClusterOverview, request: Request) -> dict:
        cancel_event = Event()

        async def watch_disconnect():
            while not await request.is_disconnected():
                if (await request.receive())["type"] == "http.disconnect":
                    break
            cancel_event.set()

        listener = asyncio.create_task(watch_disconnect())
        try:
            return await run_in_threadpool(probe_overview, body, cancel_event)
        finally:
            cancel_event.set()
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener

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
            raw = ssh(body.node_alias, "tail", "-n", str(body.tail_lines), "--", body.remote_path)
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
