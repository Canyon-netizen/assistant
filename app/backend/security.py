"""本机同源请求校验与危险工作目录防护。"""
from __future__ import annotations

import os
from ipaddress import ip_address
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, Request

LOCAL_ORIGIN_REGEX = r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$"

_NO_STORE_HEADERS = {"Cache-Control": "no-store"}
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_TESTCLIENT_HOSTS = frozenset({"testserver", "localhost", "127.0.0.1", "::1"})
_ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})

_FORBIDDEN_EXACT_DIRS = frozenset({
    "/tmp",
    "/private/tmp",
    "/var",
    "/private/var",
    "/private",
    "/Users",
    "/home",
    "/Volumes",
    "/opt",
})
_FORBIDDEN_SYSTEM_SUBTREES = (
    "/etc",
    "/private/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/System",
    "/Library",
    "/proc",
    "/sys",
    "/dev",
    "/boot",
    "/root",
)
_FORBIDDEN_HOME_SUBDIRS = (".ssh", ".gnupg", ".aws", ".kube")
_WINDOWS_FORBIDDEN_EXACT_TOPLEVEL = frozenset({"users"})
_WINDOWS_FORBIDDEN_SUBTREES = frozenset({
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
})


def _windows_norm_parts(path_str: str) -> tuple[str, tuple[str, ...]]:
    """规范化 Windows 路径，返回 (drive_lower, 相对分量小写元组)。"""
    cleaned = str(path_str or "").strip().replace("/", "\\")
    drive = ""
    rest = cleaned
    if len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha():
        drive = cleaned[:2].casefold()
        rest = cleaned[2:]
    parts = tuple(seg.casefold() for seg in rest.split("\\") if seg and seg != ".")
    return drive, parts


def _check_windows_forbidden_dir(resolved: Path | str) -> None:
    """在 Windows 下拒绝系统目录（Windows/System32/Program Files/ProgramData）及顶层 Users 目录。"""
    raw_str = str(resolved)
    drive, parts = _windows_norm_parts(raw_str)
    if not parts:
        raise HTTPException(status_code=422, detail="不允许将文件系统根目录作为 Agent 工作目录")
    if len(parts) == 1 and parts[0] in _WINDOWS_FORBIDDEN_EXACT_TOPLEVEL:
        raise HTTPException(status_code=422, detail="不允许将根级目录 Users 作为 Agent 工作目录")
    if parts[0] in _WINDOWS_FORBIDDEN_SUBTREES:
        raise HTTPException(status_code=422, detail="不允许将系统目录作为 Agent 工作目录")
    for env_key in ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        env_val = (os.environ.get(env_key) or "").strip()
        if not env_val:
            continue
        e_drive, e_parts = _windows_norm_parts(env_val)
        if not e_parts:
            continue
        if (not drive or not e_drive or drive == e_drive) and parts[:len(e_parts)] == e_parts:
            raise HTTPException(status_code=422, detail="不允许将系统目录作为 Agent 工作目录")


def _is_loopback_peer(peer: str) -> bool:
    if not peer:
        return False
    try:
        ip = ip_address(peer)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool(mapped is not None and mapped.is_loopback)


def is_local_origin(request: Request) -> bool:
    """校验请求是否来自本机回环且满足同源边界，拒绝代理转发头与跨站请求。"""
    peer = request.client.host if request.client else ""
    try:
        host = (request.url.hostname or "").strip().lower()
        scheme = (request.url.scheme or "").strip().lower()
        netloc = (request.url.netloc or "").strip().lower()
    except ValueError:
        return False

    if peer == "testclient":
        local = host in _TESTCLIENT_HOSTS
    else:
        local = _is_loopback_peer(peer) and host in _LOCAL_HOSTS
    if not local:
        return False

    for header_name in request.headers.keys():
        lowered = header_name.lower()
        if lowered == "forwarded" or lowered.startswith("x-forwarded-"):
            return False

    expected_origin = f"{scheme}://{netloc}"
    for origin in request.headers.getlist("origin"):
        if origin.strip().lower() != expected_origin:
            return False

    for fetch_site in request.headers.getlist("sec-fetch-site"):
        if fetch_site.strip().lower() not in _ALLOWED_FETCH_SITES:
            return False

    return True


def require_local_origin(request: Request) -> None:
    """FastAPI 依赖 / 直调守卫：非本机同源请求直接返回 403。"""
    if not is_local_origin(request):
        raise HTTPException(
            status_code=403,
            detail="此接口仅供本机同源页面使用",
            headers=dict(_NO_STORE_HEADERS),
        )


def _resolved_if_exists(raw: str) -> Optional[Path]:
    try:
        return Path(os.path.normpath(str(raw))).resolve()
    except OSError:
        return None


def validate_agent_workdir(workdir: Optional[str]) -> Optional[Path]:
    """校验 CLI Agent 工作目录，拒绝根目录、用户主目录、路径穿越与系统敏感目录。"""
    if workdir is None:
        return None
    raw = str(workdir).strip()
    if not raw:
        return None
    if "\x00" in raw:
        raise HTTPException(status_code=422, detail="工作目录包含非法字符")

    raw_parts = raw.replace("\\", "/").split("/")
    if ".." in raw_parts:
        raise HTTPException(status_code=422, detail="工作目录不允许包含路径穿越（..）")

    try:
        resolved = Path(os.path.normpath(str(raw))).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="工作目录路径无效") from exc

    if not resolved.exists() or not resolved.is_dir():
        raise HTTPException(status_code=422, detail=f"工作目录不存在或不是目录：{resolved}")

    # 拒绝文件系统根目录（如 / 或 C:\）
    if resolved == resolved.parent:
        raise HTTPException(status_code=422, detail="不允许将文件系统根目录作为 Agent 工作目录")

    # 拒绝用户主目录本身（如 $HOME）及其高敏凭据子目录
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        home = None
    if home is not None:
        if resolved == home:
            raise HTTPException(status_code=422, detail="不允许将用户主目录作为 Agent 工作目录")
        for subdir in _FORBIDDEN_HOME_SUBDIRS:
            sensitive = home / subdir
            if resolved == sensitive or resolved.is_relative_to(sensitive):
                raise HTTPException(status_code=422, detail="不允许将敏感凭证目录作为 Agent 工作目录")

    # 拒绝顶层共享目录（如 /tmp、/var、/Users 等根目录本身；允许其下的具体子目录如 pytest tmp_path）
    if os.name != "nt":
        for exact_dir in _FORBIDDEN_EXACT_DIRS:
            candidate = _resolved_if_exists(exact_dir)
            if resolved == Path(exact_dir) or (candidate is not None and resolved == candidate):
                raise HTTPException(status_code=422, detail=f"不允许将根级目录 {exact_dir} 作为 Agent 工作目录")

        # 拒绝系统敏感目录及其子目录
        for prefix in _FORBIDDEN_SYSTEM_SUBTREES:
            raw_prefix = Path(prefix)
            candidate = _resolved_if_exists(prefix)
            if resolved == raw_prefix or resolved.is_relative_to(raw_prefix):
                raise HTTPException(status_code=422, detail=f"不允许将系统目录 {prefix} 作为 Agent 工作目录")
            if candidate is not None and (resolved == candidate or resolved.is_relative_to(candidate)):
                raise HTTPException(status_code=422, detail=f"不允许将系统目录 {prefix} 作为 Agent 工作目录")
    else:
        _check_windows_forbidden_dir(resolved)

    return resolved
