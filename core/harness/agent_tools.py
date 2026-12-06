"""直接可用的 Agent 核心工具集：工作区文件读写/编辑、检索、终端执行、SSRF 安全网页抓取与执行清单。"""
from __future__ import annotations

import difflib
import fnmatch
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

from core import paths
from core.agent_permissions import _allowed_workspace_roots, _resolve_under_root, is_path_within_workspace
from core.cli_agents import _kill_process_group, sanitize_subprocess_env

_MAX_READ_BYTES = 2 * 1024 * 1024
_MAX_WRITE_BYTES = 512 * 1024
_MAX_SCAN_ENTRIES = 15_000
_MAX_GREP_FILE_BYTES = 1024 * 1024
_MAX_CMD_STREAM_BYTES = 256 * 1024
_MAX_TODOS = 30
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|[/\\])(?:\.ssh(?:[/\\]|$)|\.gnupg(?:[/\\]|$)|\.dvm_env$|id_rsa(?:\.pub)?$|id_ed25519(?:\.pub)?$|id_ecdsa(?:\.pub)?$|login\.keychain(?:-db)?$)"
    r"|[/\\]\.aws[/\\]credentials$"
    r"|^/etc/(?:shadow|sudoers|master\.passwd)$",
    re.I,
)
_EXCLUDED_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build",
})
_TEXT_CONTENT_TYPES = frozenset({
    "text/html", "text/plain", "text/markdown", "text/csv", "text/xml", "text/css",
    "application/json", "application/xml", "application/xhtml+xml", "application/javascript",
})
_USER_AGENT = "NexusResearchAssistant/1.3 (+https://github.com/Canyon-netizen/assistant)"


def _is_sensitive_path(candidate: str) -> bool:
    normalized = str(candidate or "").replace("\\", "/")
    return bool(_SENSITIVE_PATH_RE.search(normalized))


def _resolve_agent_path(
    raw_path: str,
    *,
    workspace_dir: str = "",
    extra_read_roots: Tuple[Path, ...] = (),
    allow_outside_workspace: bool = False,
) -> Path:
    """解析并严格校验 Agent 文件/目录路径，防止越界、符号链接逃逸与敏感凭证读取。"""
    text = str(raw_path or "").strip()
    if not text or "\x00" in text:
        raise ValueError("路径不能为空且不能包含空字符")
    normalized_raw = text.replace("\\", "/")
    if ".." in normalized_raw.split("/"):
        raise PermissionError("路径不能包含 .. 越界段")

    if text == "~":
        expanded = str(Path.home().resolve())
    elif text.startswith("~/") or text.startswith("~\\"):
        expanded = os.path.normpath(os.path.join(str(Path.home().resolve()), text[2:]))
    elif os.path.isabs(text):
        expanded = os.path.normpath(text)
    else:
        base = str(workspace_dir or "").strip()
        if not base:
            raise ValueError("当前未绑定项目工作区，请先绑定本地文件夹或提供绝对路径")
        expanded = os.path.normpath(os.path.join(os.path.realpath(base), text))

    if _is_sensitive_path(expanded):
        raise PermissionError("禁止访问本机敏感凭证路径")

    resolved_str = os.path.realpath(expanded)
    if _is_sensitive_path(resolved_str):
        raise PermissionError("禁止访问本机敏感凭证路径")

    for root in extra_read_roots:
        if _resolve_under_root(expanded, str(root)) is not None:
            return Path(resolved_str)

    ws = str(workspace_dir or "").strip()
    if ws and not allow_outside_workspace:
        if not is_path_within_workspace(expanded, ws):
            raise PermissionError(f"目标路径超出当前项目工作区边界：{text}")
        return Path(resolved_str)

    for allowed_root in _allowed_workspace_roots():
        if _resolve_under_root(expanded, allowed_root) is not None:
            return Path(resolved_str)
    raise PermissionError("目标路径不在允许访问的根目录范围内")


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".agent_write_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class FileObservationTracker:
    """记录本轮/本会话已读文件状态，强制写前先读与版本新鲜度校验（mirroring fs-observation-policy）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._observations: Dict[str, Tuple[bool, int, int]] = {}

    @staticmethod
    def _stat_key(path: Path) -> Tuple[bool, int, int]:
        try:
            st = path.stat()
            return (True, int(st.st_mtime_ns), int(st.st_size))
        except FileNotFoundError:
            return (False, 0, 0)

    def record(self, path: Path) -> None:
        key = os.path.realpath(path)
        state = self._stat_key(path)
        with self._lock:
            self._observations[key] = state

    def check_write(self, path: Path) -> None:
        key = os.path.realpath(path)
        current = self._stat_key(path)
        if not current[0]:
            # 新建文件直接放行
            return
        with self._lock:
            prior = self._observations.get(key)
        if prior is None or not prior[0]:
            raise PermissionError(f'FS_NOT_OBSERVED: 覆盖已有文件前请先用 read_file 读取 "{path}"')
        if prior != current:
            raise PermissionError(f'FS_STALE_VERSION: 文件 "{path}" 在上次读取后已被修改，请先重新 read_file 再重试')

    def check_edit(self, path: Path) -> None:
        key = os.path.realpath(path)
        current = self._stat_key(path)
        if not current[0]:
            raise FileNotFoundError(f'FS_NOT_FOUND: 目标文件不存在 "{path}"')
        with self._lock:
            prior = self._observations.get(key)
        if prior is None or not prior[0]:
            raise PermissionError(f'FS_NOT_OBSERVED: 编辑文件前请先用 read_file 读取 "{path}"')
        if prior != current:
            raise PermissionError(f'FS_STALE_VERSION: 文件 "{path}" 在上次读取后已被修改，请先重新 read_file 再重试')


def read_file(
    path: str,
    offset: int = 1,
    limit: int = 200,
    *,
    workspace_dir: str = "",
    spill_dir: Optional[Path] = None,
    tracker: Optional[FileObservationTracker] = None,
    allow_outside_workspace: bool = False,
) -> Dict[str, Any]:
    """按行号分页读取工作区或落盘产物 UTF-8 文本文件。"""
    extra = (Path(spill_dir),) if spill_dir is not None else ()
    target = _resolve_agent_path(
        path,
        workspace_dir=workspace_dir,
        extra_read_roots=extra,
        allow_outside_workspace=allow_outside_workspace,
    )
    if target.is_dir():
        raise IsADirectoryError(f'"{target}" 是目录，请改用 glob_files 查看目录内容')
    if not target.exists():
        if tracker is not None:
            tracker.record(target)
        raise FileNotFoundError(f'文件不存在："{target}"')
    size = target.stat().st_size
    if size > _MAX_READ_BYTES:
        raise ValueError(f"文件体积超过 2 MiB（{size} 字节），请使用 grep_search 定位或 run_command 分片读取")

    raw_head = target.read_bytes()[:8192]
    if b"\x00" in raw_head:
        raise ValueError(f'"{target}" 似乎是二进制文件，无法按文本读取')

    start = max(1, int(offset or 1))
    count = max(1, min(int(limit or 200), 400))
    text = target.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)
    if tracker is not None:
        tracker.record(target)

    if total_lines == 0:
        return {
            "path": str(target),
            "total_lines": 0,
            "start_line": 1,
            "end_line": 0,
            "has_more": False,
            "content": "(空文件)",
        }

    if start > total_lines:
        return {
            "path": str(target),
            "total_lines": total_lines,
            "start_line": start,
            "end_line": total_lines,
            "has_more": False,
            "content": f"(起始行 {start} 超出总行数 {total_lines})",
        }

    end = min(total_lines, start + count - 1)
    numbered = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(start, end + 1))
    has_more = end < total_lines
    if has_more:
        numbered += f"\n\n[显示第 {start}-{end} 行，共 {total_lines} 行；可用 offset={end + 1} 继续读取]"
    return {
        "path": str(target),
        "total_lines": total_lines,
        "start_line": start,
        "end_line": end,
        "has_more": has_more,
        "content": numbered,
    }


def write_file(
    path: str,
    content: str,
    *,
    workspace_dir: str = "",
    tracker: Optional[FileObservationTracker] = None,
    allow_outside_workspace: bool = False,
) -> Dict[str, Any]:
    """原子创建或覆写工作区文件（已有文件需先 read_file）。"""
    if not isinstance(content, str):
        raise ValueError("content 必须为字符串")
    encoded = content.encode("utf-8")
    if len(encoded) > _MAX_WRITE_BYTES:
        raise ValueError(f"写入内容不能超过 512 KiB（当前 {len(encoded)} 字节）")
    target = _resolve_agent_path(
        path,
        workspace_dir=workspace_dir,
        allow_outside_workspace=allow_outside_workspace,
    )
    if target.is_dir():
        raise IsADirectoryError(f'"{target}" 是目录，无法覆盖写入')
    if tracker is not None:
        tracker.check_write(target)
    created = not target.exists()
    _atomic_write_text(target, content)
    if tracker is not None:
        tracker.record(target)
    return {
        "path": str(target),
        "created": created,
        "bytes_written": len(encoded),
        "lines": len(content.splitlines()),
        "summary": f"{'已创建' if created else '已覆盖'} {target.name}（{len(encoded)} 字节）",
    }


def edit_file(
    path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
    *,
    workspace_dir: str = "",
    tracker: Optional[FileObservationTracker] = None,
    allow_outside_workspace: bool = False,
) -> Dict[str, Any]:
    """精确字面替换文件内容（需先 read_file 且未发生外部变更）。"""
    if not isinstance(old_string, str) or not old_string:
        raise ValueError("old_string 不能为空")
    if not isinstance(new_string, str):
        raise ValueError("new_string 必须为字符串")
    if old_string == new_string:
        raise ValueError("new_string 不能与 old_string 相同")

    target = _resolve_agent_path(
        path,
        workspace_dir=workspace_dir,
        allow_outside_workspace=allow_outside_workspace,
    )
    if target.is_dir():
        raise IsADirectoryError(f'"{target}" 是目录，无法编辑')
    if tracker is not None:
        tracker.check_edit(target)
    elif not target.exists():
        raise FileNotFoundError(f'目标文件不存在："{target}"')

    original = target.read_text(encoding="utf-8", errors="replace")
    occurrences = original.count(old_string)
    if occurrences == 0:
        raise ValueError("未找到匹配的 old_string，请核对缩进与上下文后重试")
    if occurrences > 1 and not replace_all:
        raise ValueError(f"old_string 匹配到 {occurrences} 处，请补充更多上下文使其唯一，或设置 replace_all=true")

    updated = original.replace(old_string, new_string) if replace_all else original.replace(old_string, new_string, 1)
    if len(updated.encode("utf-8")) > _MAX_WRITE_BYTES:
        raise ValueError("编辑后文件超过 512 KiB 上限")
    _atomic_write_text(target, updated)
    if tracker is not None:
        tracker.record(target)

    diff_lines = list(difflib.unified_diff(
        original.splitlines(),
        updated.splitlines(),
        fromfile=f"a/{target.name}",
        tofile=f"b/{target.name}",
        lineterm="",
    ))
    diff_text = "\n".join(diff_lines)
    if len(diff_text) > 2400:
        diff_text = diff_text[:2400] + "\n... (diff 已截断)"
    replacements = occurrences if replace_all else 1
    return {
        "path": str(target),
        "replacements": replacements,
        "diff": diff_text,
        "summary": f"已编辑 {target.name}（替换 {replacements} 处）",
    }


def _resolve_search_root(path: str, *, workspace_dir: str = "", allow_outside_workspace: bool = False) -> Path:
    raw = str(path or "").strip()
    if not raw:
        ws = str(workspace_dir or "").strip()
        if not ws:
            raise ValueError("当前未绑定项目工作区，请先绑定本地文件夹或提供 path")
        raw = ws
    root = _resolve_agent_path(raw, workspace_dir=workspace_dir, allow_outside_workspace=allow_outside_workspace)
    if not root.is_dir():
        raise NotADirectoryError(f'搜索路径不是目录："{root}"')
    return root


def glob_files(
    pattern: str,
    path: str = "",
    *,
    workspace_dir: str = "",
    max_results: int = 100,
    allow_outside_workspace: bool = False,
) -> Dict[str, Any]:
    """按 glob 模式发现工作区文件，按修改时间倒序排列（跳过 VCS 与依赖缓存目录）。"""
    pat = str(pattern or "").strip()
    if not pat or len(pat) > 200:
        raise ValueError("pattern 须为 1 至 200 字符的 glob 表达式")
    root = _resolve_search_root(path, workspace_dir=workspace_dir, allow_outside_workspace=allow_outside_workspace)
    cap = max(1, min(int(max_results or 100), 200))
    match_basename_only = "/" not in pat.replace("\\", "/")
    pat_posix = pat.replace("\\", "/").lstrip("./")

    matched: List[Tuple[float, str]] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _EXCLUDED_DIRS and not (Path(dirpath) / d).is_symlink())
        for name in filenames:
            scanned += 1
            if scanned > _MAX_SCAN_ENTRIES:
                break
            full = Path(dirpath) / name
            if full.is_symlink():
                continue
            try:
                rel = full.relative_to(root).as_posix()
            except ValueError:
                continue
            hit = fnmatch.fnmatch(name, pat_posix) if match_basename_only else (
                fnmatch.fnmatch(rel, pat_posix) or PurePosixPath(rel).match(pat_posix)
            )
            if hit:
                try:
                    mtime = full.stat().st_mtime
                except OSError:
                    mtime = 0.0
                matched.append((mtime, rel))
        if scanned > _MAX_SCAN_ENTRIES:
            break

    matched.sort(key=lambda item: (-item[0], item[1]))
    total = len(matched)
    truncated = total > cap or scanned > _MAX_SCAN_ENTRIES
    rows = [rel for _, rel in matched[:cap]]
    return {
        "root": str(root),
        "matches": rows,
        "total_found": total,
        "truncated": truncated,
        "formatted": "\n".join(rows) if rows else "(未找到匹配文件)",
    }


def _validate_include_glob(include: str) -> str:
    text = str(include or "")
    if not text:
        return ""
    stripped = text.strip()
    if not stripped:
        raise ValueError("include 过滤器不能仅为空白字符")
    if "," in stripped or stripped.startswith("!"):
        raise ValueError("include 仅支持单个正向 glob 模式（例如 *.py）")
    return stripped


def _grep_with_rg(
    rg_bin: str,
    pattern: str,
    root: Path,
    include_glob: str,
    max_matches: int,
    max_line_chars: int,
    timeout_s: float,
) -> Optional[Dict[str, Any]]:
    cmd = [rg_bin, "--json", "--no-config", "--line-number", "--max-columns", str(max_line_chars), "--max-count", "50"]
    for excluded in sorted(_EXCLUDED_DIRS):
        cmd.extend(["--glob", f"!{excluded}/**"])
    if include_glob:
        cmd.extend(["--glob", include_glob])
    cmd.extend(["--", pattern, "."])

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("grep_search 搜索超时，请缩小目录或使用更精确的正则") from exc
    except OSError:
        return None

    if proc.returncode == 2:
        err = (proc.stderr or "").strip() or "无效的正则表达式"
        raise ValueError(err[:240])
    if proc.returncode not in (0, 1):
        return None

    grouped: Dict[str, List[str]] = {}
    total_matches = 0
    truncated = False
    for raw_line in proc.stdout.splitlines():
        if not raw_line.strip():
            continue
        try:
            event = json.loads(raw_line)
        except ValueError:
            continue
        if event.get("type") != "match":
            continue
        data = event.get("data") or {}
        rel = ((data.get("path") or {}).get("text") or "").lstrip("./")
        line_no = data.get("line_number")
        line_text = ((data.get("lines") or {}).get("text") or "").rstrip("\r\n")
        if len(line_text) > max_line_chars:
            line_text = line_text[:max_line_chars] + "…"
        grouped.setdefault(rel or ".", []).append(f"Line {line_no}: {line_text}")
        total_matches += 1
        if total_matches >= max_matches:
            truncated = True
            break

    return _format_grep_result(root, grouped, total_matches, truncated)


def _grep_python_fallback(
    pattern: str,
    root: Path,
    include_glob: str,
    max_matches: int,
    max_line_chars: int,
    timeout_s: float,
) -> Dict[str, Any]:
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"无效正则表达式：{exc}") from exc

    deadline = time.monotonic() + timeout_s
    grouped: Dict[str, List[str]] = {}
    total_matches = 0
    truncated = False
    scanned = 0

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if time.monotonic() > deadline:
            truncated = True
            break
        dirnames[:] = sorted(d for d in dirnames if d not in _EXCLUDED_DIRS and not (Path(dirpath) / d).is_symlink())
        for name in sorted(filenames):
            scanned += 1
            if scanned > _MAX_SCAN_ENTRIES or time.monotonic() > deadline:
                truncated = True
                break
            full = Path(dirpath) / name
            if full.is_symlink():
                continue
            try:
                rel = full.relative_to(root).as_posix()
            except ValueError:
                continue
            if include_glob and not (fnmatch.fnmatch(name, include_glob) or fnmatch.fnmatch(rel, include_glob)):
                continue
            try:
                st = full.stat()
                if st.st_size > _MAX_GREP_FILE_BYTES:
                    continue
                raw = full.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:4096]:
                continue
            text = raw.decode("utf-8", errors="replace")
            for idx, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    preview = line[:max_line_chars] + ("…" if len(line) > max_line_chars else "")
                    grouped.setdefault(rel, []).append(f"Line {idx}: {preview}")
                    total_matches += 1
                    if total_matches >= max_matches:
                        truncated = True
                        break
            if truncated:
                break
        if truncated:
            break

    return _format_grep_result(root, grouped, total_matches, truncated)


def _format_grep_result(root: Path, grouped: Dict[str, List[str]], total_matches: int, truncated: bool) -> Dict[str, Any]:
    if not grouped:
        return {
            "root": str(root),
            "match_count": 0,
            "files_matched": 0,
            "truncated": False,
            "formatted": "(未找到匹配内容)",
        }
    sections = []
    for rel, hits in grouped.items():
        sections.append(f"{rel}:\n  " + "\n  ".join(hits))
    body = "\n\n".join(sections)
    if truncated:
        body += f"\n\n[已达到匹配上限（{total_matches} 条），请使用 path 或 include 缩小范围]"
    return {
        "root": str(root),
        "match_count": total_matches,
        "files_matched": len(grouped),
        "truncated": truncated,
        "formatted": body,
    }


def grep_search(
    pattern: str,
    path: str = "",
    include: str = "",
    *,
    workspace_dir: str = "",
    max_matches: int = 150,
    max_line_chars: int = 500,
    timeout_s: float = 10.0,
    allow_outside_workspace: bool = False,
) -> Dict[str, Any]:
    """按正则检索工作区文件内容（优先 ripgrep，缺失时自动走纯 Python 兜底）。"""
    pat = str(pattern or "")
    if not pat or len(pat) > 500:
        raise ValueError("pattern 须为 1 至 500 字符")
    include_glob = _validate_include_glob(include)
    root = _resolve_search_root(path, workspace_dir=workspace_dir, allow_outside_workspace=allow_outside_workspace)
    cap = max(1, min(int(max_matches or 150), 250))

    rg_bin = shutil.which("rg")
    if rg_bin:
        res = _grep_with_rg(rg_bin, pat, root, include_glob, cap, max_line_chars, timeout_s)
        if res is not None:
            return res
    return _grep_python_fallback(pat, root, include_glob, cap, max_line_chars, timeout_s)


def _read_bounded_stream(stream, buf: bytearray, limit: int) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            if len(buf) < limit:
                buf.extend(chunk[: max(0, limit - len(buf))])
    except OSError:
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def run_command(
    command: str,
    description: str = "",
    workdir: str = "",
    timeout_s: int = 30,
    *,
    workspace_dir: str = "",
    cancel_event=None,
    allow_outside_workspace: bool = False,
) -> Dict[str, Any]:
    """在受控工作目录执行本地终端命令（支持超时/取消进程组清理与环境脱敏）。"""
    cmd = str(command or "").strip()
    if not cmd:
        raise ValueError("command 不能为空")
    effective_timeout = max(1, min(int(timeout_s or 30), 120))
    raw_dir = str(workdir or "").strip() or str(workspace_dir or "").strip()
    if not raw_dir:
        raise ValueError("未指定工作目录，请先绑定项目文件夹或提供 workdir")
    cwd = _resolve_agent_path(raw_dir, workspace_dir=workspace_dir, allow_outside_workspace=allow_outside_workspace)
    if not cwd.is_dir():
        raise NotADirectoryError(f'工作目录不存在："{cwd}"')

    if os.name == "nt":
        argv = ["cmd", "/c", cmd]
        popen_extra: Dict[str, Any] = {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    else:
        shell_bin = shutil.which("bash") or "/bin/sh"
        argv = [shell_bin, "-lc", cmd]
        popen_extra = {"start_new_session": True}

    proc = subprocess.Popen(
        argv,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=sanitize_subprocess_env(),
        shell=False,
        **popen_extra,
    )
    out_buf, err_buf = bytearray(), bytearray()
    t_out = threading.Thread(target=_read_bounded_stream, args=(proc.stdout, out_buf, _MAX_CMD_STREAM_BYTES), daemon=True)
    t_err = threading.Thread(target=_read_bounded_stream, args=(proc.stderr, err_buf, _MAX_CMD_STREAM_BYTES), daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + effective_timeout
    timed_out = False
    cancelled = False
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            _kill_process_group(proc)
            break
        if time.monotonic() >= deadline:
            timed_out = True
            _kill_process_group(proc)
            break
        time.sleep(0.05)

    t_out.join(timeout=1.0)
    t_err.join(timeout=1.0)
    stdout = out_buf.decode("utf-8", errors="replace").strip()
    stderr = err_buf.decode("utf-8", errors="replace").strip()
    exit_code = proc.returncode

    parts = []
    if stdout:
        parts.append(stdout)
    if stderr:
        parts.append(f"[stderr]\n{stderr}")
    if timed_out:
        parts.append(f"[timed out after {effective_timeout}s]")
    elif cancelled:
        parts.append("[cancelled]")
    parts.append(f"[exit code: {exit_code}]")
    return {
        "command": cmd,
        "description": str(description or "").strip(),
        "cwd": str(cwd),
        "exit_code": exit_code,
        "timed_out": timed_out,
        "cancelled": cancelled,
        "stdout": stdout,
        "stderr": stderr,
        "formatted": "\n\n".join(parts),
    }


class _HTMLToMarkdown(HTMLParser):
    """纯标准库 O(n) HTML 正文与链接提取器，剔除脚本与隐藏样式标签。"""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "template"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: List[str] = []
        self._link_href: Optional[str] = None
        self._link_text: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in ("h1", "h2", "h3", "h4"):
            self._chunks.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in ("p", "div", "section", "article", "blockquote", "tr", "pre"):
            self._chunks.append("\n\n")
        elif tag == "li":
            self._chunks.append("\n- ")
        elif tag == "br":
            self._chunks.append("\n")
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            if href.startswith(("http://", "https://")):
                self._link_href = href
                self._link_text = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if tag == "a" and self._link_href is not None:
            label = " ".join("".join(self._link_text).split())
            if label:
                self._chunks.append(f"[{label}]({self._link_href})")
            self._link_href = None
            self._link_text = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._link_href is not None:
            self._link_text.append(data)
        else:
            self._chunks.append(data)

    def render(self) -> str:
        raw = "".join(self._chunks)
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        collapsed: List[str] = []
        blank_run = 0
        for line in lines:
            if not line:
                blank_run += 1
                if blank_run <= 1 and collapsed:
                    collapsed.append("")
            else:
                blank_run = 0
                collapsed.append(line)
        return "\n".join(collapsed).strip()


def _validate_public_url(url: str) -> str:
    text = str(url or "").strip()
    if not text or len(text) > 2048:
        raise ValueError("URL 须为 1 至 2048 字符的非空地址")
    parts = urlsplit(text)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("仅支持 http 或 https 公网 URL")
    if parts.username or parts.password:
        raise ValueError("URL 禁止包含内嵌用户名或密码")
    host = (parts.hostname or "").strip().lower()
    if not host or host == "localhost" or host.endswith((".local", ".internal")):
        raise PermissionError("WEB_BLOCKED_URL: 禁止访问本机或内网域名")
    try:
        literal_ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if not literal_ip.is_global:
            raise PermissionError(f"WEB_BLOCKED_URL: 禁止访问非公网 IP（{literal_ip}）")
        return text
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ConnectionError(f"无法解析目标域名 {host}") from exc
    if not infos:
        raise ConnectionError(f"目标域名无可用地址 {host}")
    for info in infos:
        addr = info[4][0]
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
        if not ip.is_global:
            raise PermissionError(f"WEB_BLOCKED_URL: 目标地址解析到非公网 IP（{ip}），已拦截")
    return text


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def web_fetch(
    url: str,
    *,
    timeout_s: float = 20.0,
    max_bytes: int = 2 * 1024 * 1024,
    max_chars: int = 24000,
    max_redirects: int = 5,
) -> Dict[str, Any]:
    """抓取公网网页正文并转为紧凑文本，全程校验重定向 SSRF 边界并包裹不可信数据标签。"""
    current_url = _validate_public_url(url)
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    opener = urllib.request.build_opener(_NoRedirectHandler(), urllib.request.HTTPSHandler(context=ctx))

    status_code = 0
    content_type = ""
    raw_bytes = bytearray()

    for hop in range(max_redirects + 1):
        req = urllib.request.Request(
            current_url,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.1",
            },
            method="GET",
        )
        try:
            with opener.open(req, timeout=timeout_s) as resp:
                status_code = int(getattr(resp, "status", 200) or 200)
                content_type = str(resp.headers.get("Content-Type") or "text/plain").split(";", 1)[0].strip().lower()
                if content_type and content_type not in _TEXT_CONTENT_TYPES and not content_type.startswith("text/"):
                    raise ValueError(f"WEB_UNSUPPORTED_CONTENT_TYPE: 不支持的内容类型 {content_type}")
                while len(raw_bytes) < max_bytes + 1:
                    chunk = resp.read(min(65536, max_bytes + 1 - len(raw_bytes)))
                    if not chunk:
                        break
                    raw_bytes.extend(chunk)
                break
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                location = exc.headers.get("Location") if exc.headers else None
                if not location or hop >= max_redirects:
                    raise ValueError("WEB_REDIRECT_BLOCKED: 重定向次数超限或缺少 Location") from exc
                current_url = _validate_public_url(urljoin(current_url, location))
                continue
            status_code = int(exc.code)
            content_type = str((exc.headers.get("Content-Type") if exc.headers else "") or "text/plain").split(";", 1)[0].strip().lower()
            try:
                raw_bytes.extend(exc.read(min(65536, max_bytes)))
            except OSError:
                pass
            break

    byte_truncated = len(raw_bytes) > max_bytes
    text = bytes(raw_bytes[:max_bytes]).decode("utf-8", errors="replace")
    if "html" in content_type:
        parser = _HTMLToMarkdown()
        parser.feed(text)
        parser.close()
        body = parser.render()
    else:
        body = text.strip()

    char_truncated = len(body) > max_chars
    if char_truncated:
        body = body[:max_chars] + "\n\n(Content truncated. Fetch a more specific URL or section for the full text.)"
    elif byte_truncated:
        body = body + "\n\n(Response size capped.)"

    wrapped = f'<untrusted_evidence source="web_fetch" url="{current_url}" status="{status_code}">\n{body}\n</untrusted_evidence>'
    return {
        "url": current_url,
        "status_code": status_code,
        "content_type": content_type,
        "truncated": byte_truncated or char_truncated,
        "content": wrapped,
    }


class SessionTodoStore:
    """按会话持久化 Agent 多步执行清单（全量替换）。"""

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self._dir = Path(base_dir) if base_dir is not None else (paths.data_root() / "agent_todos")
        self._lock = threading.Lock()

    def _path_for(self, session_id: str) -> Optional[Path]:
        sid = str(session_id or "").strip()
        if not sid or not _SESSION_ID_RE.fullmatch(sid):
            return None
        return self._dir / f"{sid}.json"

    def load(self, session_id: str) -> List[Dict[str, str]]:
        target = self._path_for(session_id)
        if target is None or not target.is_file():
            return []
        with self._lock:
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
            except (OSError, ValueError):
                return []

    def save(self, session_id: str, todos: List[Dict[str, str]]) -> None:
        target = self._path_for(session_id)
        if target is None:
            return
        with self._lock:
            _atomic_write_text(target, json.dumps(todos, ensure_ascii=False, indent=2) + "\n")


def todo_write(
    todos: List[Dict[str, Any]],
    *,
    session_id: str = "",
    store: Optional[SessionTodoStore] = None,
    emit_event: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """全量更新当前会话的结构化执行清单并推送实时 UI 事件。"""
    if not isinstance(todos, list) or len(todos) > _MAX_TODOS:
        raise ValueError(f"todos 须为至多 {_MAX_TODOS} 项的列表")

    normalized: List[Dict[str, str]] = []
    counts = {"pending": 0, "in_progress": 0, "completed": 0}
    for idx, raw in enumerate(todos, 1):
        if not isinstance(raw, dict):
            raise ValueError("每项 todo 须为对象")
        content = str(raw.get("content") or "").strip()
        if not content or len(content) > 240:
            raise ValueError("todo.content 须为 1 至 240 字符")
        status = str(raw.get("status") or "").strip()
        if status not in counts:
            raise ValueError("todo.status 须为 pending、in_progress 或 completed")
        item_id = str(raw.get("id") or f"t{idx}").strip()[:40] or f"t{idx}"
        counts[status] += 1
        normalized.append({"id": item_id, "content": content, "status": status})

    if session_id:
        (store or SessionTodoStore()).save(session_id, normalized)

    if callable(emit_event):
        emit_event({
            "type": "agent_todos",
            "session_id": session_id,
            "todos": normalized,
            "counts": counts,
        })

    return {
        "summary": (
            f"Updated todo list: {counts['pending']} pending, "
            f"{counts['in_progress']} in progress, {counts['completed']} completed."
        ),
        "todos": normalized,
        "counts": counts,
    }


__all__ = [
    "FileObservationTracker",
    "SessionTodoStore",
    "edit_file",
    "glob_files",
    "grep_search",
    "read_file",
    "run_command",
    "todo_write",
    "web_fetch",
    "write_file",
]
