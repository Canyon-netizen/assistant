"""本机同源请求校验与危险工作目录防护。"""
from __future__ import annotations

import os
import tempfile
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


def _expand_user_str(raw: str) -> str:
    """纯字符串路径展开（不触发未校验的路径文件系统访问）。"""
    cleaned = str(raw or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError("路径无效")
    if cleaned == "~":
        return os.path.normpath(str(Path.home().resolve()))
    if cleaned.startswith("~/") or cleaned.startswith("~\\"):
        return os.path.normpath(os.path.join(str(Path.home().resolve()), cleaned[2:]))
    if os.path.isabs(cleaned):
        return os.path.normpath(cleaned)
    return os.path.normpath(os.path.join(str(Path.cwd().resolve()), cleaned))


def _allowed_workdir_roots() -> tuple[str, ...]:
    """返回允许作为本地工作目录根前缀的系统常量与用户目录（不接受外部输入）。"""
    roots: list[str] = []
    for getter in (Path.home, Path.cwd, lambda: Path(tempfile.gettempdir())):
        try:
            base = getter()
            roots.append(os.path.normpath(str(base)))
            roots.append(os.path.normpath(str(base.resolve())))
        except (OSError, RuntimeError):
            continue
    try:
        from core.paths import data_root
        data_dir = data_root()
        roots.append(os.path.normpath(str(data_dir)))
        roots.append(os.path.normpath(str(data_dir.resolve())))
    except (OSError, RuntimeError):
        pass
    if os.name == "nt":
        for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            roots.append(f"{ch}:\\")
    else:
        roots.extend((
            "/Users",
            "/home",
            "/tmp",
            "/private/tmp",
            "/var/folders",
            "/private/var/folders",
            "/var/tmp",
            "/private/var/tmp",
            "/Volumes",
            "/mnt",
            "/media",
            "/workspace",
            "/data",
            "/opt",
        ))
    seen: set[str] = set()
    ordered: list[str] = []
    for item in roots:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return tuple(ordered)


def _resolve_under_root(candidate_raw: str, root: str) -> Optional[Path]:
    """规范化 + 根前缀校验后再做 realpath 解析，满足静态路径边界守卫。"""
    root_norm = os.path.normpath(root)
    prefix = root_norm if root_norm.endswith(os.sep) else root_norm + os.sep
    candidate = os.path.normpath(candidate_raw)
    if not candidate.startswith(prefix):
        return None
    resolved_str = os.path.realpath(candidate)
    real_root = os.path.realpath(root_norm)
    real_prefix = real_root if real_root.endswith(os.sep) else real_root + os.sep
    if not resolved_str.startswith(real_prefix):
        return None
    return Path(resolved_str)


def resolve_approved_file(
    value: str | Path,
    *,
    allow_missing_parent: bool = False,
    reject_symlink: bool = False,
) -> Path:
    """将用户输入文件路径约束在经 validate_agent_workdir 放行的目录内，防路径穿越与符号链接逃逸。"""
    raw = str(value or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("路径无效")
    if ".." in raw.replace("\\", "/").split("/"):
        raise ValueError("路径不允许包含路径穿越（..）")
    norm = _expand_user_str(raw)
    parent_str = os.path.dirname(norm)
    rel_parts: list[str] = [os.path.basename(norm)]
    base: Optional[Path] = None
    if allow_missing_parent:
        while parent_str and parent_str != os.path.dirname(parent_str):
            try:
                base = validate_agent_workdir(parent_str)
                if base is not None:
                    break
            except Exception:
                base = None
            rel_parts.append(os.path.basename(parent_str))
            parent_str = os.path.dirname(parent_str)
    else:
        try:
            base = validate_agent_workdir(parent_str)
        except Exception as exc:
            raise ValueError("路径不在允许的工作目录范围内") from exc
    if base is None:
        raise ValueError("路径不在允许的工作目录范围内")
    rel_parts.reverse()
    if any(not part or part in (".", "..") for part in rel_parts):
        raise ValueError("路径包含非法分段")
    root = os.path.realpath(str(base))
    candidate = os.path.normpath(os.path.join(root, *rel_parts))
    if not candidate.startswith(root + os.sep):
        raise ValueError("路径越界")
    if reject_symlink and os.path.islink(candidate):
        raise ValueError("文件不能是符号链接")
    resolved = os.path.realpath(candidate)
    if not resolved.startswith(root + os.sep):
        raise ValueError("路径越界")
    return Path(resolved)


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

    if raw == "~":
        raise HTTPException(status_code=422, detail="不允许将用户主目录作为 Agent 工作目录")

    try:
        expanded = _expand_user_str(raw)
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="工作目录路径无效") from exc

    if expanded in ("/", "\\") or (len(expanded) <= 3 and expanded.endswith(":\\")):
        raise HTTPException(status_code=422, detail="不允许将文件系统根目录作为 Agent 工作目录")

    if os.name == "nt":
        _check_windows_forbidden_dir(expanded)

    resolved: Optional[Path] = None
    for root in _allowed_workdir_roots():
        try:
            resolved = _resolve_under_root(expanded, root)
        except (OSError, RuntimeError, ValueError):
            resolved = None
        if resolved is not None:
            break
    if resolved is None:
        raise HTTPException(status_code=422, detail="工作目录不在允许的本地根目录范围内")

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
