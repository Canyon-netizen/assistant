"""共享 GPU 的配额、遥测解析与启动前检查。"""
from __future__ import annotations

import csv
import errno
import json
import math
import os
import re
import shlex
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from fnmatch import fnmatchcase
from glob import has_magic
from heapq import merge
from ipaddress import ip_address
from pathlib import Path, PurePosixPath
from stat import S_ISREG

FAST_GPU_CAP = 8
OCCUPIED_MIB = 500
COSHARE_MARGIN_MIB = 5120
HIGH_VRAM_MIB = 24 * 1024
ZERO_UTIL_MEMORY_MIB = 4096
ZERO_UTIL_THRESHOLD = 10
DEFAULT_ACCOUNT = "zhourui"

_BLACKWELL = r"RTX\s+(?:(?:PRO\s+)?6000D|PRO\s+(?:6000|5000)|5090D?)|B200|Blackwell"
_FAST = _BLACKWELL + r"|H100|H20|H200|A100|RTX\s+4090D?"
_BLACKWELL_RE = re.compile(rf"\b(?:{_BLACKWELL})\b", re.IGNORECASE)
_FAST_RE = re.compile(rf"\b(?:{_FAST})\b", re.IGNORECASE)
_UUID = re.compile(r"GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE | re.ASCII)
_GPU_NUMBERS = (
    "memory_total_mib", "memory_used_mib", "memory_free_mib", "utilization_gpu", "temperature_gpu",
)
SSH_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SSH_DIRECTIVE = re.compile(r"^\s*([A-Za-z]+)(?:\s*=\s*|\s+|$)(.*)$")
_SSH_FIELDS = {"hostname": "hostname", "user": "user", "port": "port",
               "proxyjump": "proxy_jump", "proxycommand": "proxy_jump"}
_SSH_USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_DNS_LABEL = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?")
_SSH_TOKEN = re.compile(r"%(.|$)")
_GIT_DOMAINS = {
    "github.com", "ssh.github.com", "gitlab.com", "altssh.gitlab.com", "bitbucket.org",
    "altssh.bitbucket.org", "gitee.com", "codeberg.org", "ssh.dev.azure.com",
    "vs-ssh.visualstudio.com", "source.developers.google.com", "git.sr.ht",
}
_SSH_MAX_DEPTH = 5
_SSH_MAX_FILES = 32
_SSH_MAX_BYTES = 256 * 1024
_SSH_MAX_ENTRIES = 2048
_SSH_MAX_EXPANSIONS = 256
_SSH_MAX_CANDIDATES = 256
_SSH_MAX_RULE_CHECKS = 100_000
_SSH_MAX_DIRECTIVES = 32_768
_OPEN_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_ANCHORED_OPEN = bool(_OPEN_DIRECTORY and _NOFOLLOW and _NONBLOCK and os.open in os.supports_dir_fd)
_SCAN_FD = os.scandir in os.supports_fd
_SKIP_PATH_ERRNOS = {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}

_SshScope = tuple[tuple[str, ...], ...]


def normalize_ssh_hostname(value: str) -> str:
    """规范化 DNS 名称、IP 地址及带方括号的 IPv6。"""
    if not value or len(value) > 255:
        return ""
    bracketed = value.startswith("[") and value.endswith("]")
    host = value[1:-1] if bracketed else value.rstrip(".")
    if ":" in host:
        address, separator, zone = host.partition("%")
        if separator and not _SSH_USER.fullmatch(zone):
            return ""
        try:
            return str(ip_address(address)) + separator + zone
        except ValueError:
            return ""
    if not bracketed and all(_DNS_LABEL.fullmatch(label) for label in host.split(".")):
        return host.lower()
    return ""


def normalize_ssh_port(value: str | int) -> str:
    value = str(value)
    if re.fullmatch(r"[0-9]{1,16}", value) and 0 < int(value) <= 65535:
        return str(int(value))
    return ""


def _ssh_jump(value: str) -> str:
    if not value or len(value) > 256:
        return ""
    for hop in value.split(","):
        user, separator, address = hop.rpartition("@")
        if separator and not _SSH_USER.fullmatch(user):
            return ""
        parts = re.fullmatch(r"(\[[^\[\]]+\]|[^:\[\]]+)(?::([0-9]+))?", address)
        if not parts or not normalize_ssh_hostname(parts[1]) or (parts[2] and not normalize_ssh_port(parts[2])):
            return ""
    return value


def _expand_ssh_tokens(value: str, hostname: str | None) -> str:
    def replace(match):
        token = match[1]
        if token == "%":
            return "%"
        if token == "h" and hostname is not None:
            return hostname
        raise ValueError("不支持的 SSH 展开标记")

    return _SSH_TOKEN.sub(replace, value)


def _resolve_ssh_path(path: Path) -> Path | None:
    try:
        return path.resolve(strict=True)
    except RuntimeError:  # Python 3.12 用 RuntimeError 报告符号链接循环。
        return None
    except OSError as exc:
        if exc.errno in _SKIP_PATH_ERRNOS:
            return None
        raise


@contextmanager
def _ssh_directory_fd(root_fd: int, directories: tuple[str, ...]):
    with ExitStack() as stack:
        for name in directories:
            root_fd = os.open(name, os.O_RDONLY | _OPEN_DIRECTORY | _NOFOLLOW, dir_fd=root_fd)
            stack.callback(os.close, root_fd)
        yield root_fd


@contextmanager
def _ssh_file_fd(root_fd: int | None, relative: Path, real: Path):
    flags = os.O_RDONLY | _NOFOLLOW | _NONBLOCK
    if root_fd is not None:
        with _ssh_directory_fd(root_fd, relative.parent.parts) as directory:
            fd = os.open(relative.name, flags, dir_fd=directory)
    else:
        # 无 dir_fd 的平台在读取内容前复核目标路径和文件标识。
        before = real.stat()
        if not S_ISREG(before.st_mode):
            yield None
            return
        fd = os.open(real, flags)
    try:
        if root_fd is None:
            after = os.fstat(fd)
            if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino) or _resolve_ssh_path(real) != real:
                yield None
                return
        yield fd
    finally:
        os.close(fd)


class _SshRuleLimit(Exception):
    pass


class _SshConfig:
    def __init__(self, max_candidates: int, max_rule_checks: int):
        self.config_exists = False
        self.partial = False
        self.truncated_reason = ""
        self.max_candidates = max_candidates
        self.remaining_checks = max_rule_checks
        self.declarations: list[tuple[_SshScope, tuple[str, ...]]] = []
        self.specific = defaultdict(list)
        self.wildcard = []
        self.rule_order = 0

    def truncate(self, reason: str):
        if not self.truncated_reason:
            self.truncated_reason = reason

    def flags(self) -> dict:
        flags = {}
        if self.truncated_reason:
            flags.update(truncated=True, truncated_reason=self.truncated_reason)
        if self.partial:
            flags["partial"] = True
        return flags

    def check_rule(self):
        if self.remaining_checks <= 0:
            self.truncate("max_rule_checks")
            raise _SshRuleLimit
        self.remaining_checks -= 1

    def matches(self, alias: str, scope: _SshScope) -> bool:
        self.check_rule()
        for patterns in scope:
            matched = False
            for pattern in patterns:
                self.check_rule()
                negated = pattern.startswith("!")
                # OpenSSH 的 Host 模式只有 * 和 ?，没有 glob 的字符组。
                if fnmatchcase(alias, pattern.removeprefix("!").replace("[", "[[]")):
                    if negated:
                        return False
                    matched = True
            if not matched:
                return False
        return True

    def add_rule(self, scope: _SshScope, options: dict):
        block = (self.rule_order, scope, options)
        self.rule_order += 1
        # 有精确正向条件时按原始大小写索引，并在取值时复核其余条件和否定项。
        for patterns in reversed(scope):
            if len(patterns) > _SSH_MAX_CANDIDATES:
                continue
            positive = {pattern for pattern in patterns if not pattern.startswith("!")}
            if all("*" not in pattern and "?" not in pattern for pattern in positive):
                for alias in positive:
                    if SSH_ALIAS.fullmatch(alias):
                        self.specific[alias].append(block)
                return
        self.wildcard.append(block)

    def entry(self, alias: str) -> dict:
        options = {}
        for _, scope, fields in merge(self.specific.get(alias, ()), self.wildcard, key=lambda rule: rule[0]):
            if self.matches(alias, scope):
                for key, value in fields.items():
                    options.setdefault(key, value)
        uncertain = bool(options.pop("target_uncertain", False))
        display = {"alias": alias}
        for key in ("hostname", "port", "user", "proxy_jump"):
            if key not in options or options[key] is None:
                continue
            try:
                value = _expand_ssh_tokens(options[key], display.get("hostname", alias))
            except ValueError:
                uncertain = True
                continue
            if key == "hostname":
                value = normalize_ssh_hostname(value)
            elif key == "port":
                value = normalize_ssh_port(value)
            elif key == "user":
                value = value if _SSH_USER.fullmatch(value) else ""
            else:
                value = _ssh_jump(value)
            if value:
                display[key] = value
            elif key in {"hostname", "port"}:
                uncertain = True
        return {**display, "target_uncertain": uncertain}

    def discover(self, *, include_git_hosts: bool) -> dict:
        candidates = []
        seen = set()
        filtered_git_count = 0
        try:
            for scope, aliases in self.declarations:
                for alias in aliases:
                    key = alias.casefold()
                    if key in seen or not self.matches(alias, scope):
                        continue
                    seen.add(key)
                    entry = self.entry(alias)
                    is_git_host = (entry.get("hostname") or alias).rstrip(".").casefold() in _GIT_DOMAINS
                    if is_git_host and not include_git_hosts:
                        filtered_git_count += 1
                    elif len(candidates) >= self.max_candidates:
                        self.truncate("max_candidates")
                        return self.discovery_result(candidates, filtered_git_count)
                    else:
                        candidates.append({**entry, "is_git_host": is_git_host})
        except _SshRuleLimit:
            pass
        return self.discovery_result(candidates, filtered_git_count)

    def discovery_result(self, candidates: list[dict], filtered_git_count: int) -> dict:
        incomplete = bool(self.truncated_reason or self.partial)
        if incomplete:
            for entry in candidates:
                entry["target_uncertain"] = True
        result = {"config_exists": self.config_exists, "candidates": candidates,
                  "filtered_git_count": filtered_git_count, **self.flags()}
        if incomplete or any(entry["target_uncertain"] for entry in candidates):
            result["target_uncertain"] = True
        return result

    def saved_entries(self, aliases: list[str]) -> dict[str, dict]:
        entries = {}
        try:
            for alias in aliases:
                entries[alias] = self.entry(alias)
        except _SshRuleLimit:
            pass
        return entries


def _ssh_directives(data: str):
    for line in data.split("\n"):
        directive = _SSH_DIRECTIVE.match(line)
        if not directive:
            continue
        keyword, args = directive.groups()
        keyword = keyword.lower()
        if keyword == "match":
            # 其他 Match 条件只留不确定标记。
            yield keyword, bool(re.fullmatch(r'\s*(?:all|"all")\s*(?:#.*)?', args, re.IGNORECASE))
        elif keyword == "proxycommand":
            if args.strip() and not args.lstrip().startswith("#"):
                yield keyword, None
        elif keyword in {"host", "include"} or keyword in _SSH_FIELDS:
            lexer = shlex.shlex(args, posix=True)
            lexer.whitespace_split = True
            if keyword in _SSH_FIELDS:
                lexer.escape = ""  # 保留反斜线，由字段语法拒绝。
            try:
                tokens = tuple(lexer)
            except ValueError:
                tokens = ()
            if keyword == "host":
                # 能匹配有效别名的模式最多有 64 个必选字符，连续的 * 等价于一个。
                patterns = tuple(re.sub(r"\*+", "*", token) for token in tokens
                                 if len(token.removeprefix("!").replace("*", "")) <= 64)
                yield keyword, patterns
            elif keyword == "include":
                yield keyword, tokens
            else:
                yield keyword, tokens[0] if len(tokens) == 1 else ""


def read_ssh_config(
    config_path: Path, *, max_depth: int = _SSH_MAX_DEPTH, max_files: int = _SSH_MAX_FILES,
    max_bytes: int = _SSH_MAX_BYTES, max_entries: int = _SSH_MAX_ENTRIES,
    max_expansions: int = _SSH_MAX_EXPANSIONS, max_candidates: int = _SSH_MAX_CANDIDATES,
    max_rule_checks: int = _SSH_MAX_RULE_CHECKS,
) -> _SshConfig:
    """在本机目录内建立 SSH 规则快照，留给发现和已登记目标比对共用。"""
    snapshot = _SshConfig(max_candidates, max_rule_checks)
    root = _resolve_ssh_path(config_path.parent)
    if root is None:
        return snapshot
    root_fd = None
    stack: set[tuple[int, int]] = set()
    cache: dict[tuple[int, int], list | None] = {}
    entries_left, expansions_left = max_entries, max_expansions
    expansion_limit_hit = False
    applied = 0

    def scan_names(directory: Path) -> list[str]:
        nonlocal entries_left
        with ExitStack() as resources:
            location = directory
            if root_fd is not None and _SCAN_FD:
                location = resources.enter_context(_ssh_directory_fd(root_fd, directory.relative_to(root).parts))
            scan = resources.enter_context(os.scandir(location))
            names = []
            while entries_left > 0:
                child = next(scan, None)
                if child is None:
                    return sorted(names)
                entries_left -= 1
                names.append(child.name)
        snapshot.truncate("max_entries")
        return []

    def expand(prefix: Path, parts: tuple[str, ...]):
        nonlocal expansions_left, expansion_limit_hit
        if expansions_left <= 0:
            snapshot.truncate("max_expansions")
            expansion_limit_hit = True
            return
        expansions_left -= 1
        for index, part in enumerate(parts):
            if not has_magic(part):
                prefix /= part
                continue
            directory = _resolve_ssh_path(prefix)
            if directory is None or not directory.is_relative_to(root):
                return
            try:
                names = scan_names(directory)
            except OSError as exc:
                if exc.errno in _SKIP_PATH_ERRNOS:
                    return
                raise
            for name in names:
                if (not name.startswith(".") or part.startswith(".")) and fnmatchcase(name, part):
                    yield from expand(prefix / name, parts[index + 1:])
                    if expansion_limit_hit or entries_left <= 0:
                        break
            return
        yield prefix

    def read(path: Path, depth: int, enclosing: _SshScope = ()) -> bool:
        real = _resolve_ssh_path(path)
        if real is None:
            return False
        if not real.is_relative_to(root) or real == root:
            return True
        try:
            with _ssh_file_fd(root_fd, real.relative_to(root), real) as fd:
                if fd is None:
                    return True
                info = os.fstat(fd)
                if not S_ISREG(info.st_mode):
                    return True
                inode = (info.st_dev, info.st_ino)
                if inode in stack:
                    return True
                if inode not in cache:
                    if len(cache) >= max_files:
                        snapshot.truncate("max_files")
                        return True
                    cache[inode] = None
                    if info.st_size > max_bytes:
                        snapshot.truncate("max_bytes")
                        return True
                    with os.fdopen(fd, "rb", closefd=False) as stream:
                        data = stream.read(max_bytes + 1)
                    if len(data) > max_bytes:
                        snapshot.truncate("max_bytes")
                        return True
                    try:
                        cache[inode] = list(_ssh_directives(data.decode("utf-8-sig")))
                    except UnicodeDecodeError:
                        snapshot.partial = True
        except OSError as exc:
            if exc.errno in _SKIP_PATH_ERRNOS:
                return False
            raise
        if cache[inode] is not None:
            stack.add(inode)
            try:
                apply(cache[inode], depth, enclosing)
            finally:
                stack.remove(inode)
        return True

    def apply(directives: list, depth: int, enclosing: _SshScope):
        nonlocal applied
        scope = enclosing
        fields = None
        for keyword, value in directives:
            applied += 1 + (len(value) if keyword in {"host", "include"} else 0)
            if applied > _SSH_MAX_DIRECTIVES:
                snapshot.truncate("max_directives")
                return
            if keyword == "match":
                scope = enclosing if value else None
                fields = None
                if not value:
                    snapshot.add_rule(enclosing, {"target_uncertain": True})
            elif keyword == "host":
                scope = (*enclosing, value)
                fields = None
                aliases = tuple(alias for alias in value if SSH_ALIAS.fullmatch(alias))
                if aliases:
                    snapshot.declarations.append((scope, aliases))
            elif scope is None:
                continue
            elif keyword == "include":
                if depth >= max_depth and value:
                    snapshot.truncate("max_depth")
                    continue
                for token in value:
                    if entries_left <= 0 or expansions_left <= 0:
                        snapshot.truncate("max_entries" if entries_left <= 0 else "max_expansions")
                        break
                    if not token or "\0" in token:
                        continue
                    try:
                        pattern = Path(_expand_ssh_tokens(token, None)).expanduser()
                    except (ValueError, RuntimeError):
                        snapshot.add_rule(scope, {"target_uncertain": True})
                        continue
                    prefix = Path(pattern.anchor) if pattern.is_absolute() else root
                    parts = pattern.parts[1:] if pattern.is_absolute() else pattern.parts
                    for match in sorted(expand(prefix, parts), key=str):
                        read(match, depth + 1, scope)
                # Include 按出现顺序取值，之后恢复当前文件的条件。
                fields = None
            else:
                if fields is None:
                    fields = {}
                    snapshot.add_rule(scope, fields)
                fields.setdefault(_SSH_FIELDS[keyword], value)

    try:
        if _ANCHORED_OPEN:
            root_fd = os.open(root, os.O_RDONLY | _OPEN_DIRECTORY | _NOFOLLOW)
        snapshot.config_exists = read(config_path, 0)
    except OSError as exc:
        if exc.errno not in _SKIP_PATH_ERRNOS:
            raise
    finally:
        if root_fd is not None:
            os.close(root_fd)
    return snapshot


def parse_ssh_config_hosts(
    config_path: Path, *, include_git_hosts: bool = False, max_depth: int = _SSH_MAX_DEPTH,
    max_files: int = _SSH_MAX_FILES, max_bytes: int = _SSH_MAX_BYTES, max_entries: int = _SSH_MAX_ENTRIES,
    max_expansions: int = _SSH_MAX_EXPANSIONS, max_candidates: int = _SSH_MAX_CANDIDATES,
    max_rule_checks: int = _SSH_MAX_RULE_CHECKS,
) -> dict:
    """只读采集用户 SSH 配置的具体别名及四项展示字段。"""
    snapshot = read_ssh_config(config_path, max_depth=max_depth, max_files=max_files, max_bytes=max_bytes,
                               max_entries=max_entries, max_expansions=max_expansions,
                               max_candidates=max_candidates, max_rule_checks=max_rule_checks)
    return snapshot.discover(include_git_hosts=include_git_hosts)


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


def _process_number(text: str) -> int | None:
    return _nonnegative_int(text) if text.isascii() and text.isdecimal() else None


def parse_process_owners(text: str) -> tuple[str | None, int | None, dict[int, int]]:
    current_user = None
    current_uid = None
    pid_owners: dict[int, int] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("__USER__="):
            fields = line.removeprefix("__USER__=").split()
            if current_user is None and len(fields) == 1 and fields[0].isprintable():
                current_user = fields[0]
            continue
        if line.startswith("__UID__="):
            if current_uid is None:
                current_uid = _process_number(line.removeprefix("__UID__=").strip())
            continue
        fields = line.split(maxsplit=2)
        if len(fields) >= 2:
            pid, uid = map(_process_number, fields[:2])
            if pid and uid is not None:
                pid_owners[pid] = uid
    return current_user, current_uid, pid_owners


def parse_process_user_map(text: str) -> dict[int, str]:
    """读取 ps 的展示用户名，跳过截断、缺失和格式异常的值。"""
    users = {}
    for line in text.splitlines():
        fields = line.split(maxsplit=2)
        if len(fields) != 3:
            continue
        pid, euid = map(_process_number, fields[:2])
        user = fields[2].strip()
        if pid and euid is not None and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", user):
            users[pid] = user
    return users


def parse_host_memory(text: str) -> dict | None:
    """解析 Linux meminfo，旧内核用空闲、缓冲区与缓存估算可用内存。"""
    values = {key: int(value) for key, value in re.findall(
        r"^[ \t]*(MemTotal|MemAvailable|MemFree|Buffers|Cached|SwapTotal|SwapFree):[ \t]+([0-9]{1,20})[ \t]+kB[ \t\r]*$",
        text, re.MULTILINE,
    )}
    total = values.get("MemTotal", 0)
    if not total:
        return None
    available = values.get("MemAvailable")
    if available is None and "MemFree" in values:
        available = values["MemFree"] + values.get("Buffers", 0) + values.get("Cached", 0)
    used_mib = available_mib = percent = None
    if available is not None:
        available = min(available, total)
        used = total - available
        available_mib = available / 1024
        used_mib = used / 1024
        percent = round(100 * used / total, 1)

    swap_total = values.get("SwapTotal")
    swap_free = values.get("SwapFree")
    swap_used_mib = None
    if swap_total == 0:
        swap_used_mib = 0.0
    elif swap_total is not None and swap_free is not None:
        swap_used_mib = max(0, swap_total - swap_free) / 1024
    return {
        "total_mib": total / 1024, "used_mib": used_mib, "available_mib": available_mib,
        "used_percent": percent, "high_usage": percent is not None and percent >= 90,
        "swap_total_mib": swap_total / 1024 if swap_total is not None else None,
        "swap_used_mib": swap_used_mib,
    }


def parse_host_cpu(text: str) -> dict | None:
    """核心数和负载分别解析，允许其中一项探查失败。"""
    cores = load_1m = load_5m = load_15m = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("__CORES__="):
            cores = _process_number(line.removeprefix("__CORES__=").strip()) or None
            continue
        fields = line.removeprefix("__LOAD__=").split()
        if len(fields) >= 3:
            loads = [_finite(value) for value in fields[:3]]
            if any(load is not None and load >= 0 for load in loads):
                load_1m, load_5m, load_15m = (load if load is not None and load >= 0 else None for load in loads)
    if all(value is None for value in (cores, load_1m, load_5m, load_15m)):
        return None
    return {
        "cores": cores, "load_1m": load_1m, "load_5m": load_5m, "load_15m": load_15m,
        "high_load": cores is not None and load_1m is not None and load_1m >= cores,
    }


_DF_ROW = re.compile(
    r"(?:(?P<filesystem>.+?)\s+)?(?P<total>[0-9]{1,20})\s+(?P<used>[0-9]{1,20})\s+"
    r"(?P<available>-?[0-9]{1,20})\s+(?P<percent>[0-9]{1,20})%\s+(?P<mount>/.*)"
)
_PSEUDO_FILESYSTEMS = {"tmpfs", "devtmpfs", "overlay", "squashfs"}


def parse_host_disks(text: str) -> list[dict]:
    """解析 df -Pk 的挂载点与容量，优先展示常用目录所在的文件系统。"""
    home = ""
    disks: dict[tuple[str, str], dict] = {}
    wrapped_device = ""
    for raw in strip_ansi(text).splitlines():
        line = raw.strip()
        if line.startswith("__HOME__="):
            home = line.removeprefix("__HOME__=").rstrip("/")
            wrapped_device = ""
            continue
        row = _DF_ROW.fullmatch(line)
        if row is None:
            wrapped_device = line if len(line.split()) == 1 else ""
            continue
        filesystem = row["filesystem"] or wrapped_device
        wrapped_device = ""
        mount = "".join(char for char in row["mount"] if char.isprintable())
        if not filesystem or (filesystem in _PSEUDO_FILESYSTEMS and mount != "/tmp"):
            continue
        percent = float(min(100, int(row["percent"])))
        disks.setdefault((filesystem, mount), {
            "mount": mount, "total_gib": int(row["total"]) / (1024 ** 2),
            "used_gib": int(row["used"]) / (1024 ** 2), "avail_gib": max(0, int(row["available"])) / (1024 ** 2),
            "used_percent": percent, "high_usage": percent >= 90,
        })

    mounts = {disk["mount"] for disk in disks.values()}
    home_mount = max((mount for mount in mounts if home == mount or home.startswith(mount + "/")),
                     key=len, default="/home")
    priorities = {"/data": 2, "/mnt": 3, "/tmp": 4, home_mount: 1, "/home": 1, "/": 0}
    return sorted(disks.values(), key=lambda disk: priorities.get(disk["mount"], 5))[:6]


def identify_own_gpu_usage(
    gpus: list[dict], apps: list[dict], current_uid: int | None, pid_owners: dict[int, int],
    explicit_pids: set[int] | None = None,
) -> dict:
    own_pids, unknown_pids, used_uuids = set(), set(), set()
    for app in apps:
        pid = app["pid"]
        owner_uid = pid_owners.get(pid)
        if (explicit_pids and pid in explicit_pids) or (owner_uid is not None and owner_uid == current_uid):
            own_pids.add(pid)
            used_uuids.add(app["gpu_uuid"].casefold())
        elif owner_uid is None or current_uid is None:
            unknown_pids.add(pid)
    by_uuid = {gpu["uuid"].casefold(): gpu for gpu in gpus}
    own_uuids = used_uuids & by_uuid.keys()
    return {
        "own_pids": sorted(own_pids),
        "own_gpu_uuids": sorted(own_uuids),
        "own_fast_gpu_uuids": sorted(key for key in own_uuids if is_fast_gpu(by_uuid[key]["name"])),
        "unknown_owner_pids": sorted(unknown_pids), "owner_complete": not unknown_pids,
    }


def summarize_cluster_overview(node_results: list[dict]) -> dict:
    local_gpus_by_alias = {}
    all_own_fast = set()
    all_gpus, free_gpus, unavailable_gpus, fast_gpus = set(), set(), set(), set()
    unknown_owners_by_alias = {}
    owner_complete = True
    alerts = []
    probed_nodes = banned_nodes = 0
    for node in node_results:
        if node["status"] != "ok":
            banned_nodes += node["status"] == "banned"
            continue
        probed_nodes += 1
        alias = node["node_alias"]
        all_own_fast.update(uuid.casefold() for uuid in node.get("own_fast_gpu_uuids", []))
        unknown_pids = node.get("unknown_owner_pids", [])
        if unknown_pids:
            unknown_owners_by_alias[alias] = unknown_pids
        if not node.get("owner_complete", True) or node.get("owner_unknown") or unknown_pids:
            owner_complete = False
        alerts.extend({**alert, "node_alias": alias} for alert in node.get("zero_util_alerts", []))
        local_gpus = local_gpus_by_alias.setdefault(alias, set())
        for gpu in node["gpus"]:
            if not is_gpu_uuid(gpu.get("uuid")):
                continue
            key = gpu["uuid"].casefold()
            local_gpus.add(key)
            all_gpus.add(key)
            if is_fast_gpu(gpu["name"]):
                fast_gpus.add(key)
            if is_free_gpu(gpu):
                free_gpus.add(key)
            else:
                unavailable_gpus.add(key)

    # 同一卡的两次采样不一致时，按占用或遥测未知处理。
    free_gpus.difference_update(unavailable_gpus)
    return {
        "probed_nodes": probed_nodes, "failed_nodes": len(node_results) - probed_nodes - banned_nodes,
        "banned_nodes": banned_nodes, "total_gpus": len(all_gpus), "free_gpus": len(free_gpus),
        "total_fast_gpus": len(fast_gpus), "free_fast_gpus": len(fast_gpus & free_gpus),
        "own_fast_uuids": sorted(all_own_fast), "own_fast_gpus_total": len(all_own_fast),
        "cluster_fast_cap": FAST_GPU_CAP, "own_fast_remaining": max(0, FAST_GPU_CAP - len(all_own_fast)),
        "own_fast_over_cap": len(all_own_fast) > FAST_GPU_CAP,
        "other_nodes_fast_count_by_alias": {
            alias: len(all_own_fast - local_gpus) for alias, local_gpus in local_gpus_by_alias.items()
        },
        "owner_complete": owner_complete, "unknown_owner_pids_by_alias": unknown_owners_by_alias,
        "zero_util_alerts": alerts,
    }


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
_PROCESS_NAME_ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b[PX^_]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c)"
    r"|\x1b[ -/]*[0-~]"
)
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


def sanitize_process_name(name: str, max_len: int = 64) -> str:
    """去掉终端转义、不可打印字符和目录，只保留可执行文件名。"""
    printable = "".join(char for char in _PROCESS_NAME_ANSI.sub("", name) if char.isprintable())
    filename = re.split(r"[/\\]", printable.strip().rstrip("/\\"))[-1].strip()
    return filename[:max(0, max_len)]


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
