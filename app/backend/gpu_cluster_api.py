"""本机 GPU 集群配置、只读 SSH 查询及防封号体检。"""
from __future__ import annotations

import fcntl
import logging
import re
import subprocess
from contextlib import contextmanager
from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.file_io import atomic_json_write
from core.gpu_antiban import (
    COSHARE_MARGIN_MIB, DEFAULT_ACCOUNT, FAST_GPU_CAP, OCCUPIED_MIB, ZERO_UTIL_MEMORY_MIB,
    SSH_ALIAS, ZERO_UTIL_THRESHOLD, build_compliant_launch, detect_zero_util_alerts, evaluate_preflight,
    half_quota_limit, is_free_gpu, normalize_ssh_hostname, normalize_ssh_port, parse_nvidia_smi_apps,
    parse_nvidia_smi_gpus, parse_training_metrics, read_ssh_config, strip_ansi,
)
from core.paths import data_root
from core.runtime_relay_client import redact_relay_secrets

_PREFIX = "/api/gpu-cluster"
_NO_STORE = {"Cache-Control": "no-store"}
_BANNED = "节点处于封禁期，按防封号红线严禁 SSH 探测或绕过"
_REMOTE_PATH = re.compile(r"/home/[A-Za-z0-9_./-]+")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_LOG_BYTES = 512 * 1024
_TAIL_EXCERPT_CHARS = 8000
_SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
        "-o", "StrictHostKeyChecking=accept-new", "--")
_APPS_MARKER = "__RA_GPU_COMPUTE_APPS__"
_PROBE_COMMAND = (
    "nvidia-smi --query-gpu=index,uuid,name,memory.total,memory.used,memory.free,"
    "utilization.gpu,temperature.gpu --format=csv,noheader,nounits"
    f" && printf '\\n{_APPS_MARKER}\\n' && "
    "nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits"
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

    def target(alias: str) -> tuple[str, str]:
        try:
            raw_host, raw_port = resolve(alias)
            hostname = normalize_ssh_hostname(raw_host.strip())
            port = normalize_ssh_port(str(raw_port).strip())
            if hostname and port:
                return hostname, port
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
            pass
        return normalize_ssh_hostname(alias) or alias.casefold(), "22"

    def check_target(path: Path, alias: str) -> tuple[_Node | None, _Node | None]:
        nodes = _load_nodes(path)
        saved = next((node for node in nodes if node.alias.casefold() == alias.casefold()), None)
        if saved and saved.banned:
            return saved, saved
        banned_nodes = [node for node in nodes if node.banned]
        if not banned_nodes:
            return saved, None
        requested = target(saved.alias if saved else alias)
        return saved, next((node for node in banned_nodes if target(node.alias) == requested), None)

    def ssh(alias: str, *command: str) -> str:
        # 共享锁把封禁检查与本次 SSH 请求放在同一个配置版本内。
        with _config_lock() as path:
            node, banned = check_target(path, alias)
            if banned:
                raise HTTPException(403, _BANNED)
            if node is None:
                raise HTTPException(404, "节点未在本地配置中登记，请先保存节点后再执行只读 SSH 查询。")
            try:
                result = run([*_SSH, node.alias, *command], shell=False, capture_output=True,
                             encoding="utf-8", errors="replace", timeout=12)
            except subprocess.TimeoutExpired as exc:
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
        output = ssh(alias, _PROBE_COMMAND)
        cards, marker, apps_output = output.partition(f"\n{_APPS_MARKER}\n")
        gpus = parse_nvidia_smi_gpus(cards)
        if not marker or (not gpus and "no devices were found" not in cards.casefold()):
            raise HTTPException(502, "未收到可识别的 nvidia-smi GPU 数据。")
        apps = parse_nvidia_smi_apps(apps_output)
        return {
            "status": "ok", "node_alias": alias, "gpus": gpus, "apps": apps,
            "zero_util_alerts": detect_zero_util_alerts(gpus, apps),
            "half_quota_limit": half_quota_limit(len(gpus)),
            "free_gpus": [gpu for gpu in gpus if is_free_gpu(gpu)],
        }

    @routes.post("/preflight")
    def preflight(body: _Preflight) -> dict:
        with _config_lock() as path:
            _, banned = check_target(path, body.node_alias)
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
