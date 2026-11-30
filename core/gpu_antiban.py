"""共享 GPU 的配额、遥测解析与启动前检查。"""
from __future__ import annotations

import csv
import json
import math
import re
import shlex
from pathlib import PurePosixPath

FAST_GPU_CAP = 8
OCCUPIED_MIB = 500
COSHARE_MARGIN_MIB = 5120
HIGH_VRAM_MIB = 24 * 1024
ZERO_UTIL_MEMORY_MIB = 4096
ZERO_UTIL_THRESHOLD = 10
DEFAULT_ACCOUNT = "zhourui"

_BLACKWELL = r"RTX\s+PRO\s+(?:6000D?|5000)|RTX\s+5090D?|B200|Blackwell"
_FAST = _BLACKWELL + r"|H100|H20|H200|A100|RTX\s+4090D?"
_BLACKWELL_RE = re.compile(rf"\b(?:{_BLACKWELL})\b", re.IGNORECASE)
_FAST_RE = re.compile(rf"\b(?:{_FAST})\b", re.IGNORECASE)
_UUID = re.compile(r"GPU-[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")
_GPU_NUMBERS = (
    "memory_total_mib", "memory_used_mib", "memory_free_mib", "utilization_gpu", "temperature_gpu",
)


def is_fast_gpu(name: str) -> bool:
    return bool(_FAST_RE.search(name))


def is_blackwell_gpu(name: str) -> bool:
    return bool(_BLACKWELL_RE.search(name))


def is_gpu_uuid(value: str) -> bool:
    return isinstance(value, str) and _UUID.fullmatch(value) is not None


def _nonnegative_int(value: str) -> int | None:
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number >= 0 else None


def _csv_rows(csv_text: str, width: int):
    for row in csv.reader(csv_text.splitlines(), skipinitialspace=True):
        if len(row) == width:
            yield [field.strip() for field in row]


def parse_nvidia_smi_gpus(csv_text: str) -> list[dict]:
    gpus = []
    for index_text, uuid, name, *values in _csv_rows(csv_text, 8):
        index = _nonnegative_int(index_text)
        if index is not None and is_gpu_uuid(uuid) and name:
            gpus.append(dict(zip(_GPU_NUMBERS, map(_nonnegative_int, values)),
                             index=index, uuid=uuid, name=name, is_fast=is_fast_gpu(name),
                             is_blackwell=is_blackwell_gpu(name)))
    return gpus


def parse_nvidia_smi_apps(csv_text: str) -> list[dict]:
    apps = []
    for uuid, pid_text, name, memory in _csv_rows(csv_text, 4):
        pid = _nonnegative_int(pid_text)
        if is_gpu_uuid(uuid) and pid:
            apps.append({"gpu_uuid": uuid, "pid": pid, "process_name": name,
                         "used_memory_mib": _nonnegative_int(memory)})
    return apps


def half_quota_limit(gpu_count: int) -> int:
    return max(1, gpu_count // 2)


def is_free_gpu(gpu: dict) -> bool:
    used = gpu.get("memory_used_mib")
    return used is not None and used < OCCUPIED_MIB


def detect_zero_util_alerts(gpus: list[dict], apps: list[dict]) -> list[dict]:
    pids_by_gpu: dict[str, set[int]] = {}
    for app in apps:
        pids_by_gpu.setdefault(app["gpu_uuid"].casefold(), set()).add(app["pid"])
    alerts = []
    for gpu in gpus:
        used, util = gpu.get("memory_used_mib"), gpu.get("utilization_gpu")
        if used is None or util is None or used <= ZERO_UTIL_MEMORY_MIB or util >= ZERO_UTIL_THRESHOLD:
            continue
        uuid = gpu["uuid"]
        pids = sorted(pids_by_gpu.get(uuid.casefold(), ()))
        remediation = "检查这些进程是否仍在训练。暂停或释放自己的空转任务，并联系其他进程的所有者。"
        alerts.append({
            "code": "ZERO_UTIL_BAN_RISK", "severity": "critical", "gpu_uuid": uuid, "pids": pids,
            "message": f"{uuid} 占用 {used} MiB 但利用率仅 {util}%。"
                       f" GPU 进程 PID {', '.join(map(str, pids)) or '未知'}。{remediation}",
            "remediation": remediation,
        })
    return alerts


def evaluate_preflight(
    node: dict,
    selected_uuids: list[str],
    task_type: str,
    cluster_active_fast_gpus: int = 0,
    my_pids: set[int] | None = None,
    allow_coshare: bool = False,
    requested_vram_mib: int | None = None,
) -> dict:
    gpus = {gpu["uuid"].casefold(): gpu for gpu in node.get("gpus", []) if is_gpu_uuid(gpu.get("uuid"))}
    apps = node.get("apps", [])
    violations: list[dict] = []

    def report(code: str, message: str, severity: str = "block") -> None:
        violations.append({"code": code, "severity": severity, "message": message})

    if node.get("banned"):
        reason = node.get("ban_reason") or "节点处于封禁期"
        report("BANNED_NODE", f"{reason}。封禁期间严禁 SSH 探测或启动任务。")
    if not selected_uuids:
        report("NO_GPU_SELECTED", "请至少选择一张 GPU。")
    selected = {}
    for uuid in selected_uuids:
        if not is_gpu_uuid(uuid) or uuid.casefold() not in gpus:
            report("INVALID_UUID", "所选卡必须使用该节点上的完整 GPU UUID。")
            continue
        key = uuid.casefold()
        selected[key] = gpus[key]

    own = {app["gpu_uuid"].casefold() for app in apps if my_pids and app["pid"] in my_pids}
    effective = set(selected) | (own & gpus.keys())
    limit = half_quota_limit(len(gpus))
    if len(effective) > limit:
        report("NODE_HALF_QUOTA_EXCEEDED", f"本节点最多可占用 {limit} 张卡，已包含自己正在使用的卡。")
    selected_fast_count = sum(is_fast_gpu(gpu["name"]) for gpu in selected.values())
    effective_fast_count = sum(is_fast_gpu(gpus[key]["name"]) for key in effective)
    if cluster_active_fast_gpus + effective_fast_count > FAST_GPU_CAP:
        report("CLUSTER_FAST_CAP_EXCEEDED", f"集群 Fast GPU 占用将超过 {FAST_GPU_CAP} 张。")

    alerts = detect_zero_util_alerts(list(gpus.values()), apps)
    for alert in alerts:
        if alert["gpu_uuid"].casefold() in selected:
            report(alert["code"], alert["message"])
    for gpu in selected.values():
        uuid = gpu["uuid"]
        used, free = gpu.get("memory_used_mib"), gpu.get("memory_free_mib")
        if used is None or (used > ZERO_UTIL_MEMORY_MIB and gpu.get("utilization_gpu") is None):
            report("GPU_TELEMETRY_UNAVAILABLE", f"{uuid} 的显存或利用率未知，请重新现查后再启动。")
        if used is not None and used >= OCCUPIED_MIB and not allow_coshare:
            report("GPU_OCCUPIED", f"{uuid} 已占用 {used} MiB，请选择空闲卡。")
        if allow_coshare and (free is None or free - (requested_vram_mib or 0) < COSHARE_MARGIN_MIB):
            report("COSHARE_INSUFFICIENT_MARGIN", f"{uuid} 须在预留任务显存后仍有至少 5120 MiB 空闲。")

    required = requested_vram_mib or 0
    if task_type == "eval" and selected_fast_count and required <= HIGH_VRAM_MIB:
        if any(key not in selected and not is_fast_gpu(gpu["name"]) and is_free_gpu(gpu)
               and (gpu.get("memory_free_mib") or 0) >= max(1, required) for key, gpu in gpus.items()):
            report("EVAL_ON_FAST_GPU", "本节点有可用的 Slow GPU，评测请优先使用。", "warn")

    return {
        "allowed": all(item["severity"] != "block" for item in violations),
        "violations": violations, "zero_util_alerts": alerts,
        "half_quota_limit": limit, "selected_fast_count": selected_fast_count,
    }


def build_compliant_launch(
    selected_uuids: list[str],
    gpus: list[dict],
    command: str,
    log_path: str,
    *,
    account: str = DEFAULT_ACCOUNT,
) -> str:
    """生成供复制的 shell 片段。command 为一个可执行文件及其参数。"""
    base = PurePosixPath("/home") / account
    path = PurePosixPath(log_path)
    if (not re.fullmatch(r"[A-Za-z0-9_-]+", account) or not path.is_relative_to(base)
            or path == base or ".." in path.parts or log_path.endswith("/")
            or not log_path.isprintable()):
        raise ValueError(f"持久日志须写到 /home/{account}/ 下的文件。")

    by_uuid = {gpu["uuid"].casefold(): gpu for gpu in gpus}
    if not selected_uuids or any(not is_gpu_uuid(uuid) or uuid.casefold() not in by_uuid for uuid in selected_uuids):
        raise ValueError("启动命令须使用节点上的完整 GPU UUID。")
    selected = [by_uuid[key] for key in dict.fromkeys(uuid.casefold() for uuid in selected_uuids)]
    if any(not char.isprintable() and char != "\t" for char in command):
        raise ValueError("启动命令须为单行。")
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        args = list(lexer)
    except ValueError as exc:
        raise ValueError("启动命令的引号不完整。") from exc
    if (not args or not args[0] or args[0].startswith(("-", "#")) or re.match(r"[A-Za-z_]\w*=", args[0])
            or any(re.fullmatch(r"[();<>|&]+", arg) for arg in args)):
        raise ValueError("请填写一个可执行命令及其参数，管道和重定向请放在脚本中。")

    uuids = ",".join(gpu["uuid"] for gpu in selected)
    lines = [
        "export CUDA_DEVICE_ORDER=PCI_BUS_ID",
        f'export CUDA_VISIBLE_DEVICES="{uuids}"',
        "export VLLM_WORKER_MULTIPROC_METHOD=spawn",
    ]
    if any(is_blackwell_gpu(gpu["name"]) for gpu in selected):
        lines.append("export VLLM_USE_FLASHINFER_SAMPLER=0")
    lines.append(f"nohup setsid {shlex.join(args)} > {shlex.quote(str(path))} 2>&1 < /dev/null &")
    return "\n".join(lines)


_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_METRIC = (
    r"(?:(?:train|training|val|valid|validation|eval|test)[_/-])?"
    r"(?:loss|(?:[ov][_-])?iou|miou|[rp]@\d+|accuracy|acc|reward|precision|recall|f1|exact_match|"
    r"perplexity|learning_rate|lr|grad_norm|map|bleu|rouge[12l])(?:_step|_epoch)?"
)
_TEXT_METRIC = re.compile(
    rf"(?<![\w@/-])(?P<name>{_METRIC})['\"]?\s*[:=]\s*(?P<value>{_NUMBER})(?![\w.+-])",
    re.IGNORECASE,
)
_METRIC_NAME = re.compile(_METRIC, re.IGNORECASE)
_PROGRESS = re.compile(
    rf"(?<![\w/-])(?P<name>global_step|step|epoch)['\"]?(?:\s*[:=]\s*|\s+)"
    rf"(?P<value>{_NUMBER})(?![\w.+-])",
    re.IGNORECASE,
)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ALERTS = {
    "Traceback": r"\bTraceback\b",
    "CUDA out of memory": r"\bCUDA\s+out\s+of\s+memory\b",
    "RuntimeError": r"\bRuntimeError\b",
    "Segmentation fault": r"\bSegmentation\s+fault\b",
    "cuInit": r"\bcuInit\b",
    "SIGKILL": r"\bSIGKILL\b",
}
_ALERT_RE = re.compile("|".join(f"(?P<alert_{index}>{pattern})"
                               for index, pattern in enumerate(_ALERTS.values())), re.IGNORECASE)
_ALERT_NAMES = tuple(_ALERTS)


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_training_metrics(log_text: str) -> dict:
    """提取有限数值，按进度排序，并用同一步的最后一次记录更新曲线。"""
    lines = log_text.splitlines()
    metrics: dict[str, tuple[str, dict[float, float]]] = {}
    alerts: dict[str, None] = {}
    progress = None
    for line_number, raw in enumerate(lines, 1):
        line = strip_ansi(raw).strip()
        for alert in _ALERT_RE.finditer(line):
            alerts[_ALERT_NAMES[int(alert.lastgroup.removeprefix("alert_"))]] = None
        try:
            record = json.loads(line) if line.startswith("{") else None
        except (ValueError, RecursionError):
            record = None
        if isinstance(record, dict):
            fields = [(name, value) for name, value in record.items() if type(value) in (int, float)]
            counters = {name.casefold(): value for name, value in fields}
            values = [(name, value) for name, value in fields if _METRIC_NAME.fullmatch(name)]
        else:
            counters = {match["name"].casefold(): match["value"] for match in _PROGRESS.finditer(line)}
            values = [(match["name"], match["value"]) for match in _TEXT_METRIC.finditer(line)]
        for key in ("global_step", "step", "epoch"):
            if key in counters and (number := _finite(counters[key])) is not None and number >= 0:
                progress = number
                break
        for name, value in values:
            if (number := _finite(value)) is not None:
                _, points = metrics.setdefault(name.casefold(), (name, {}))
                points[progress if progress is not None else line_number] = number

    series = []
    for name, mapping in metrics.values():
        points = [{"step": step, "value": value} for step, value in sorted(mapping.items())]
        series.append({"name": name, "points": points, "latest": points[-1]["value"],
                       "min": min(mapping.values()), "max": max(mapping.values())})
    return {"series": series, "alerts": list(alerts), "line_count": len(lines)}
