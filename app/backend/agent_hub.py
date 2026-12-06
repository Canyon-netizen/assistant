"""本地 CLI Agent 后台任务、工作区交接和用量接口。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
import subprocess
from collections import deque
from contextlib import closing, contextmanager, suppress
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import unified_diff
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import Event, RLock, Thread
from time import monotonic
from typing import AsyncIterator, Collection, Iterator, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from app.backend.cli_agents_api import RunAgentTaskRequest
from app.backend.security import require_local_origin
from core import paths, usage_analytics
from core.budget_governor import BudgetGovernor, StorageCorruptError
from core.cli_agents import (
    CLI_AGENT_SPECS,
    _kill_process_group,
    extract_cli_usage,
    find_agent_binary,
    is_cli_agent_provider,
    run_agent_task,
)
from core.file_io import atomic_json_write
from core.model_relay import build_handoff_packet, classify_relay_error
from core.runtime_relay_client import redact_relay_secrets as _redact_secrets

_LOG = logging.getLogger(__name__)
_JOBS = "/api/cli-agents/jobs"
_MAX_HISTORY = 50
_OUTPUT_LIMIT = 16 * 1024
_GIT_RECEIPT_TIMEOUT = 4.0
_DIFF_LIMIT = 256 * 1024
_TRACKED_INPUT_LIMIT = 1024 * 1024
_UNTRACKED_LIMIT = 32 * 1024
_LOG_LIMIT = 128 * 1024
_LOG_CHUNKS = 400
_HEARTBEAT_S = 15.0
_TERMINAL = {"done", "failed", "cancelled"}
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build"}
_RAW_DIFF = ("--raw", "-z", "--no-renames", "--no-ext-diff", "--no-textconv", "--relative")
_SAFE_DIR_FD = hasattr(os, "fwalk") and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd
MAX_ACTIVE_JOBS = 2


class _JobRequest(RunAgentTaskRequest):
    project_id: str = ""
    auto_relay: bool = False
    role: Literal["orchestrator", "sut"] = "orchestrator"
    relay_depth: int = Field(default=0, ge=0, le=3)


class _HandoffRequest(BaseModel):
    target_agent: str
    extra_instruction: str = ""
    allow_write: bool | None = None
    model: str = ""
    timeout: int | None = Field(default=None, ge=10, le=900)


class _RevertRequest(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=50)


class _AgentHubRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                details = [
                    {"loc": _redact_payload(list(error["loc"])), "msg": _redact_secrets(error["msg"]),
                     "type": error["type"]}
                    for error in exc.errors()
                ]
                raise HTTPException(422, details) from exc

        return handle


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _excerpt(value: str, max_bytes: int = _OUTPUT_LIMIT) -> str:
    return value.encode("utf-8", errors="replace")[:max_bytes].decode("utf-8", errors="ignore")


def _valid_utf8(path: str) -> bool:
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


@dataclass(frozen=True)
class _GitChange:
    old_mode: str
    new_mode: str
    status: str
    staged: bool


class _WorkspaceGit:
    """复用回执的 Git 隔离参数，每次工作区操作共用一个超时预算。"""

    def __init__(self, workdir: str):
        self.deadline = monotonic() + _GIT_RECEIPT_TIMEOUT
        self.env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
        self.env.update(
            GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
            GIT_TERMINAL_PROMPT="0", GIT_ATTR_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
        )
        self.command = [
            "git", "-C", workdir, "--no-pager", "-c", f"core.hooksPath={os.devnull}",
            "-c", "core.fsmonitor=false", "-c", "diff.external=", "-c", "core.quotepath=false",
        ]

    def __call__(self, *args: str, max_output: int | None = None) -> subprocess.CompletedProcess[bytes]:
        cmd = [*self.command, *args]
        if monotonic() >= self.deadline:
            raise subprocess.TimeoutExpired(cmd, _GIT_RECEIPT_TIMEOUT)
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=self.env, start_new_session=(os.name != "nt"),
        )
        reader = None
        try:
            if max_output is None:
                output, _ = proc.communicate(timeout=max(0, self.deadline - monotonic()))
            else:
                # 多读一个字节用于识别截断，避免把超大补丁读入内存。
                blocks: list[bytes] = []

                def read_output() -> None:
                    with proc.stdout, suppress(OSError):
                        blocks.append(proc.stdout.read(max_output + 1))

                reader = Thread(target=read_output, daemon=True)
                reader.start()
                reader.join(timeout=max(0, self.deadline - monotonic()))
                if reader.is_alive():
                    raise subprocess.TimeoutExpired(cmd, _GIT_RECEIPT_TIMEOUT)
                if not blocks:
                    raise OSError("无法读取 Git 输出")
                output = blocks[0]
                if len(output) > max_output:
                    if proc.poll() is None:
                        with suppress(PermissionError):
                            _kill_process_group(proc, grace_period=0)
                    proc.wait(timeout=0.2)
                    return subprocess.CompletedProcess(cmd, 0, output)
                proc.wait(timeout=max(0, self.deadline - monotonic()))
            return subprocess.CompletedProcess(cmd, proc.returncode, output)
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            try:
                with suppress(PermissionError):
                    _kill_process_group(proc, grace_period=0)
            finally:
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.2)
            raise
        finally:
            if proc.stdout is not None and (reader is None or not reader.is_alive()):
                proc.stdout.close()

    def disable_filters(self) -> None:
        # 即使只输出路径，Git 也可能为时间戳相同的文件读取内容。
        filters = self("config", "--includes", "--null", "--name-only", "--get-regexp",
                       r"^filter\..*\.(clean|smudge|process|required)$")
        if filters.returncode not in (0, 1):
            filters.check_returncode()
        keys = list(dict.fromkeys(filter(None, os.fsdecode(filters.stdout).split("\0"))))
        if keys:
            self.env["GIT_CONFIG_COUNT"] = str(len(keys))
            for index, key in enumerate(keys):
                self.env[f"GIT_CONFIG_KEY_{index}"] = key
                self.env[f"GIT_CONFIG_VALUE_{index}"] = "false" if key.endswith(".required") else ""

    def tracked(self, pathspec: tuple[str, ...]) -> dict[str, list[_GitChange]]:
        unstaged = self("diff-files", *_RAW_DIFF, "--ignore-submodules=all", "--", *pathspec)
        staged = self("diff", "--cached", "--ita-invisible-in-index", *_RAW_DIFF,
                      "--ignore-submodules=dirty", "--", *pathspec)
        changes: dict[str, list[_GitChange]] = {}
        for result, in_index in ((staged, True), (unstaged, False)):
            result.check_returncode()
            fields = iter(os.fsdecode(result.stdout).split("\0"))
            for header, path in zip(fields, fields):
                old_mode, new_mode, _, _, status = header.removeprefix(":").split()
                changes.setdefault(path, []).append(_GitChange(old_mode, new_mode, status, in_index))
        return changes

    def untracked(self, *options: str, pathspec: tuple[str, ...]) -> list[str]:
        result = self("ls-files", "-z", "--others", *options, "--", *pathspec)
        result.check_returncode()
        return list(filter(None, os.fsdecode(result.stdout).split("\0")))


class _GitReceipt(dict):
    # 公开回执保持原有 JSON 结构，任务快照另存有结构的还原范围。
    def __init__(self, receipt: dict, tracked_paths: list[str]):
        super().__init__(receipt)
        self.tracked_paths = tracked_paths


def _collect_git_receipt(workdir: str) -> dict:
    empty = {"is_git_repo": False, "branch": "", "changed_files": [], "diff_stat": ""}
    git = _WorkspaceGit(workdir)
    try:
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD")
        if branch.returncode not in (0, 1):
            return empty
        git.disable_filters()
        changes = git.tracked(())
        untracked = git.untracked("--exclude-standard", "--directory", "--no-empty-directory", pathspec=())
    except (OSError, subprocess.SubprocessError):
        return empty

    filenames = dict.fromkeys(changes)
    filenames.update(dict.fromkeys(untracked))
    changed_files = []
    bytes_left = _OUTPUT_LIMIT
    for filename in filenames:
        if not _valid_utf8(filename):
            continue
        bytes_left -= len(filename.encode("utf-8")) + 1
        if bytes_left < 0:
            break
        changed_files.append(filename)
    untracked_paths = set(untracked)
    return _GitReceipt({
        "is_git_repo": True,
        "branch": branch.stdout.decode("utf-8", errors="replace").rstrip("\n") if branch.returncode == 0 else "HEAD",
        "changed_files": changed_files,
        "diff_stat": _excerpt("\n".join(
            f"{changes[path][-1].status}\t{path}" for path in changed_files if path in changes
        )),
    }, [path for path in changed_files if path not in untracked_paths and _can_restore(changes.get(path, []))])


def _workspace_root(workdir: str) -> Path:
    root = Path(workdir)
    try:
        if root != root.resolve(strict=True) or not root.is_dir():
            raise ValueError
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(422, "工作目录不可用") from exc
    return root


def _workspace_path(root: Path, relative: str) -> Path:
    parts = relative.split("/")
    if (
        "\0" in relative or "\\" in relative or PureWindowsPath(relative).drive or not _valid_utf8(relative)
        or any(part.casefold() in {"", ".", "..", ".git"} for part in parts)
        or (os.name == "nt" and any(":" in part or part.endswith((".", " ")) for part in parts))
    ):
        raise HTTPException(422, "路径必须是工作区内的相对文件路径")
    root_str = str(root.resolve())
    candidate = os.path.normpath(os.path.join(root_str, relative))
    if not candidate.startswith(root_str + os.sep):
        raise HTTPException(422, "路径越界")
    path = Path(candidate)
    try:
        parent = root_str
        for part in parts[:-1]:
            parent = os.path.normpath(os.path.join(parent, part))
            if not parent.startswith(root_str + os.sep):
                raise ValueError
            step = Path(parent)
            if step.is_symlink() or (step.exists() and not step.is_dir()):
                raise ValueError
        if not str(path.resolve()).startswith(root_str + os.sep):
            raise ValueError
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(422, "路径超出工作区或包含无效的目录") from exc
    return path


def _open_workspace_git(root: Path) -> _WorkspaceGit | None:
    git = _WorkspaceGit(str(root))
    git.command.extend((
        "--literal-pathspecs", "-c", "submodule.recurse=false", "-c", f"core.attributesFile={os.devnull}",
    ))
    probe = git("rev-parse", "--is-inside-work-tree", "--show-toplevel")
    inside, _, toplevel = os.fsdecode(probe.stdout).removesuffix("\n").partition("\n")
    if probe.returncode or inside != "true" or not root.is_relative_to(Path(toplevel).resolve()):
        return None
    return git


def _head_commit(git: _WorkspaceGit) -> str:
    head = git("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if head.returncode == 1:
        return ""
    head.check_returncode()
    return head.stdout.decode("ascii").strip()


def _revert_scope(job: dict) -> set[str]:
    receipt = job.get("git_receipt") or {}
    paths = set(receipt.get("changed_files", ()))
    if "revert_scope" in job:
        return paths.intersection(job["revert_scope"])
    # 旧版只在 diff_stat 标注跟踪状态。如果文件名可以伪造一行，无法可靠恢复旧回执。
    if any("\n" in path for path in paths):
        return set()
    return paths.intersection(
        line.partition("\t")[2] for line in receipt.get("diff_stat", "").split("\n")
        if line[:2] in {"A\t", "D\t", "M\t", "T\t"}
    )


def _can_restore(changes: list[_GitChange]) -> bool:
    # 未暂存的 A 是 git add -N 占位。有暂存删除的路径可能已变成未跟踪文件。
    return bool(changes) and all(
        change.status in {"A", "D", "M", "T"}
        and {change.old_mode, change.new_mode}.isdisjoint({"120000", "160000"})
        and (change.status != "A" or change.staged)
        and (change.status != "D" or not change.staged)
        for change in changes
    )


def _restore_conflicts(tracked: Collection[str]) -> set[str]:
    conflicts = set()
    for name in tracked:
        for parent in PurePosixPath(name).parents:
            prefix = parent.as_posix()
            if prefix in tracked:
                conflicts.update((prefix, name))
    return conflicts


@contextmanager
def _workspace_dir(root: Path, parts: tuple[str, ...]) -> Iterator[int]:
    # 使用目录描述符逐级打开，避免路径在读取期间被换成符号链接。
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(root, flags)
    try:
        for part in parts:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


@dataclass(frozen=True)
class _GitBlob:
    mode: str
    oid: str


@dataclass(frozen=True)
class _WorktreeFile:
    mode: str
    data: bytes | None
    oid: str | None = None


def _blob_digest(size: int, oid: str):
    digest = hashlib.new("sha256" if len(oid) == 64 else "sha1", usedforsecurity=False)
    digest.update(f"blob {size}\0".encode("ascii"))
    return digest


def _read_worktree_file(
    root: Path, path: Path, limit: int, *, read_symlinks: bool = False,
    base: _GitBlob | None = None, deadline: float = 0,
) -> _WorktreeFile | None:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with _workspace_dir(root, path.parent.relative_to(root).parts) as directory:
            info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                if not read_symlinks:
                    return _WorktreeFile("120000", None)
                target = os.readlink(path.name, dir_fd=directory)
                return _WorktreeFile("120000", os.fsencode(target))
            if not stat.S_ISREG(info.st_mode):
                return _WorktreeFile("", None)
            with os.fdopen(os.open(path.name, flags, dir_fd=directory), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return _WorktreeFile("", None)
                mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
                if info.st_size <= limit:
                    data = stream.read(limit + 1)
                    return _WorktreeFile(mode, data if len(data) <= limit else None)
                # 大文件只在预算内校验哈希，避免把未修改的大文件误报为有改动。
                if base is not None and base.mode == mode:
                    digest = _blob_digest(info.st_size, base.oid)
                    scanned = 0
                    while scanned <= info.st_size and monotonic() < deadline:
                        chunk = stream.read(256 * 1024)
                        if not chunk:
                            if scanned == info.st_size:
                                return _WorktreeFile(mode, None, digest.hexdigest())
                            break
                        scanned += len(chunk)
                        digest.update(chunk)
                return _WorktreeFile(mode, None)
    except FileNotFoundError:
        return None


def _patch_name(prefix: str, relative: str) -> str:
    name = f"{prefix}/{_redact_secrets(relative)}"
    return json.dumps(name, ensure_ascii=False) if any(ord(char) < 32 or char == '"' for char in name) else name


def _untracked_patch(root: Path, path: Path, relative: str) -> tuple[int, str, bool]:
    if not _SAFE_DIR_FD:
        return 0, "", True
    try:
        file = _read_worktree_file(root, path, _UNTRACKED_LIMIT)
        if file is None or not file.mode.startswith("100"):
            return 0, "", False
        if file.data is None:
            return 0, "", True
        if b"\0" in file.data:
            return 0, "", False
        content = file.data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return 0, "", False
    lines = content.removesuffix("\n").split("\n") if content else []
    patch = f"--- /dev/null\n+++ {_patch_name('b', relative)}\n"
    if lines:
        patch += f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines)
        if not content.endswith("\n"):
            patch += "\\ No newline at end of file\n"
    return len(lines), patch, False


def _git_preview_entries(git: _WorkspaceGit, head: str, pathspec: tuple[str, ...]):
    """只读对象树和索引，不让 Git 把工作区文件交给仓库配置里的转换器。"""
    base: dict[str, _GitBlob] = {}
    if head:
        tree = git("ls-tree", "-r", "-z", head, "--", *pathspec)
        tree.check_returncode()
        for record in os.fsdecode(tree.stdout).split("\0"):
            if record:
                header, name = record.split("\t", 1)
                mode, _, oid = header.split()
                base[name] = _GitBlob(mode, oid)
    entries = git("ls-files", "--stage", "-z", "--", *pathspec)
    entries.check_returncode()
    index: dict[str, _GitBlob] = {}
    unmerged = set()
    for record in os.fsdecode(entries.stdout).split("\0"):
        if record:
            header, name = record.split("\t", 1)
            mode, oid, stage = header.split()
            if stage == "0":
                index[name] = _GitBlob(mode, oid)
            else:
                unmerged.add(name)
    return base, index, unmerged


def _workspace_matches_blob(file: _WorktreeFile | None, blob: _GitBlob | None) -> bool:
    if file is None or blob is None:
        return file is None and blob is None
    if file.mode != blob.mode:
        return False
    if file.oid is not None:
        return file.oid == blob.oid
    if file.data is None:
        return False
    digest = _blob_digest(len(file.data), blob.oid)
    digest.update(file.data)
    return digest.hexdigest() == blob.oid


def _blob_data(git: _WorkspaceGit, blob: _GitBlob | None) -> bytes | None:
    if blob is None:
        return b""
    if blob.mode == "160000":
        return f"Subproject commit {blob.oid}\n".encode("ascii")
    result = git("cat-file", "blob", blob.oid, max_output=_TRACKED_INPUT_LIMIT)
    result.check_returncode()
    return result.stdout if len(result.stdout) <= _TRACKED_INPUT_LIMIT else None


def _lf_lines(data: bytes) -> list[str]:
    parts = data.decode("utf-8").split("\n")
    return [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _tracked_patch(
    name: str, old_mode: str, new_mode: str, old: bytes | None, new: bytes | None, deadline: float,
) -> tuple[int, int, str, bool]:
    if old is None or new is None:
        return 0, 0, "", True
    old_name = _patch_name("a", name) if old_mode else "/dev/null"
    new_name = _patch_name("b", name) if new_mode else "/dev/null"
    if b"\0" in old or b"\0" in new:
        return 0, 0, f"Binary files {old_name} and {new_name} differ\n", False
    try:
        old_lines, new_lines = _lf_lines(old), _lf_lines(new)
    except UnicodeDecodeError:
        return 0, 0, f"Binary files {old_name} and {new_name} differ\n", False
    # 序列匹配的最坏耗时与行数有关，限制预览输入规模。
    if len(old_lines) + len(new_lines) > 16000 or monotonic() >= deadline:
        return 0, 0, "", True
    if old == new:
        if old_mode and new_mode:
            return 0, 0, f"old mode {old_mode}\nnew mode {new_mode}\n", False
        return 0, 0, f"--- {old_name}\n+++ {new_name}\n", False
    additions = deletions = 0
    lines = []
    for index, line in enumerate(unified_diff(old_lines, new_lines, fromfile=old_name, tofile=new_name)):
        if index >= 2:
            additions += line.startswith("+")
            deletions += line.startswith("-")
        lines.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return additions, deletions, "".join(lines), False


def _tracked_preview(git: _WorkspaceGit, root: Path, path: Path, base: _GitBlob | None, index: _GitBlob | None,
                     unmerged: bool) -> tuple[str, int, int, str, bool, bool] | None:
    file = None
    regular_path = True
    can_read = _SAFE_DIR_FD
    use_index = not can_read or (index is not None and index.mode == "160000")
    if can_read and not use_index and (index is not None or unmerged):
        try:
            file = _read_worktree_file(
                root, path, _TRACKED_INPUT_LIMIT, read_symlinks=True, base=base, deadline=git.deadline,
            )
        except OSError:
            use_index, can_read = True, False
        if file is not None and not file.mode:
            regular_path = False
            file = None
    # 工作区内容恰好抵消暂存改动时，仍展示已暂存的补丁。
    if not use_index and _workspace_matches_blob(file, base):
        use_index = True
    if use_index and index == base:
        return None

    old_mode = base.mode if base else ""
    target = index if use_index else file
    new_mode = target.mode if target else ""
    change_type = "added" if not old_mode else "deleted" if not new_mode else "modified"
    new_data = _blob_data(git, index) if use_index else file.data if file is not None else b""
    old_data = _blob_data(git, base) if new_data is not None else None
    added, deleted, patch, truncated = _tracked_patch(
        path.relative_to(root).as_posix(), old_mode, new_mode, old_data, new_data, git.deadline,
    )
    regular = all(mode.startswith("100") for mode in (
        candidate.mode for candidate in (base, index, file) if candidate is not None
    ))
    revertible = regular_path and regular and index is not None and not unmerged
    return change_type, added, deleted, patch, truncated or not can_read, revertible


def _json_size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _workspace_diff(job: dict, relative: str) -> dict:
    response = {
        "status": "ok", "job_id": job["job_id"], "is_git_repo": False, "branch": "",
        "truncated": False, "files": [],
    }
    try:
        root = _workspace_root(job["workdir"])
    except HTTPException:
        if relative:
            raise
        return response
    if relative:
        _workspace_path(root, relative)
    pathspec = (relative,) if relative else ()
    try:
        git = _open_workspace_git(root)
        if git is None:
            return response
        response["is_git_repo"] = True
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD")
        response["branch"] = _redact_secrets(branch.stdout.decode("utf-8", errors="replace").strip()) or "HEAD"
        head = _head_commit(git)
        base, index, unmerged = _git_preview_entries(git, head, pathspec)
        tracked = dict.fromkeys((*base, *index, *sorted(unmerged)))
        untracked = dict.fromkeys(git.untracked("--exclude-standard", pathspec=pathspec))
        eligible = _revert_scope(job) if head and job["allow_write"] and job["status"] in _TERMINAL else set()
        conflicts = _restore_conflicts(tracked)
        remaining = _DIFF_LIMIT - _json_size(response)
        for name in dict.fromkeys((*tracked, *untracked)):
            if monotonic() >= git.deadline:
                response["truncated"] = True
                break
            if relative and name != relative:
                continue
            try:
                path = _workspace_path(root, name)
            except HTTPException:
                continue
            if name in tracked:
                preview = _tracked_preview(git, root, path, base.get(name), index.get(name), name in unmerged)
                if preview is None:
                    continue
                change_type, added, removed, patch, truncated, restore_candidate = preview
                revertible = (
                    restore_candidate and name in eligible and name not in untracked and name not in conflicts
                )
            else:
                added, patch, truncated = _untracked_patch(root, path, name)
                removed, change_type, revertible = 0, "untracked", False
            safe_name = _redact_secrets(name)
            item = {
                "path": safe_name, "change_type": change_type,
                "additions": added, "deletions": removed, "diff_text": "",
                "truncated": truncated, "revertible": revertible and safe_name == name,
            }
            remaining -= _json_size(item) + bool(response["files"])
            if remaining < 0:
                response["truncated"] = True
                break
            patch = _redact_secrets(patch)
            patch_size = _json_size(patch) - 2
            if patch_size > remaining:
                lines = []
                for line in patch.splitlines(keepends=True):
                    size = _json_size(line) - 2
                    if size > remaining:
                        break
                    lines.append(line)
                    remaining -= size
                item.update(diff_text="".join(lines), truncated=True)
            else:
                item["diff_text"] = patch
                remaining -= patch_size
            response["truncated"] |= item["truncated"]
            response["files"].append(item)
    except (OSError, subprocess.SubprocessError):
        response["truncated"] = response["is_git_repo"]
    return response


def _file_size(path: str | Path, *, directory: int | None = None) -> int | None:
    try:
        info = os.stat(path, dir_fd=directory, follow_symlinks=False)
    except OSError:
        return None
    return info.st_size if stat.S_ISREG(info.st_mode) else None


def _walk_workspace(root: Path, start: Path) -> Iterator[tuple[Path, int]]:
    if _SAFE_DIR_FD:
        with suppress(OSError), _workspace_dir(root, start.relative_to(root).parts) as directory:
            with closing(os.fwalk(".", dir_fd=directory, follow_symlinks=False)) as walk:
                for parent, directories, names, fd in walk:
                    directories[:] = sorted(name for name in directories if name.casefold() not in _SKIP_DIRS)
                    for name in sorted(names):
                        if (size := _file_size(name, directory=fd)) is not None:
                            yield start / parent / name, size
        return
    for parent, directories, names in os.walk(start, followlinks=False):
        if not Path(parent).resolve().is_relative_to(root):
            directories.clear()
            continue
        directories[:] = sorted(name for name in directories if name.casefold() not in _SKIP_DIRS)
        for name in sorted(names):
            path = Path(parent) / name
            if (size := _file_size(path)) is not None:
                yield path, size


def _workspace_files(job: dict, limit: int) -> dict:
    response = {"status": "ok", "workdir": job["workdir"], "truncated": False, "files": []}
    try:
        root = _workspace_root(job["workdir"])
    except HTTPException:
        return response
    entries = (job.get("git_receipt") or {}).get("changed_files", ())
    changed = set(entries)
    changed_dirs = {entry.rstrip("/") for entry in entries if entry.endswith("/")}
    seen = set()

    def candidates() -> Iterator[tuple[Path, int]]:
        for entry in entries:
            try:
                path = _workspace_path(root, entry.rstrip("/"))
            except HTTPException:
                continue
            if entry.endswith("/"):
                if not path.is_symlink() and not any(
                    part.casefold() in _SKIP_DIRS for part in path.relative_to(root).parts
                ):
                    yield from _walk_workspace(root, path)
                continue
            size = None
            if _SAFE_DIR_FD:
                with suppress(OSError), _workspace_dir(root, path.parent.relative_to(root).parts) as directory:
                    size = _file_size(path.name, directory=directory)
            else:
                size = _file_size(path)
            if size is not None:
                yield path, size
        yield from _walk_workspace(root, root)

    with closing(candidates()) as paths_to_list:
        for path, size in paths_to_list:
            relative = path.relative_to(root)
            name = relative.as_posix()
            if name in seen or not _valid_utf8(name) or any(
                part.casefold() in _SKIP_DIRS for part in relative.parts[:-1]
            ) or relative.name.casefold() == ".git":
                continue
            if len(response["files"]) == limit:
                response["truncated"] = True
                break
            seen.add(name)
            response["files"].append({
                "path": name, "size": size,
                "changed": name in changed or any(parent.as_posix() in changed_dirs for parent in relative.parents),
            })
    return response


def _redact_payload(value):
    if isinstance(value, str):
        return _redact_secrets(value)
    if isinstance(value, dict):
        return {key: _redact_payload(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_payload(item) for item in value]
    return value


def _sse(event: str, data: dict, seq: int | None = None) -> str:
    prefix = f"id: {seq}\n" if seq is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(data)}\n\n"


class _LiveLog:
    def __init__(self, job: dict, seq: int = 0):
        self.lock = RLock()
        self.snapshot = deepcopy(job)
        self.seq = seq
        self.bytes = 0
        self.chunks: deque[tuple[dict, int]] = deque()
        self.subscribers: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self.pending: set[asyncio.Queue] = set()
        self.closed = False

    def _notify(self) -> None:
        # 队列只存一个唤醒信号。日志仍由有界环形缓冲区提供。
        for queue, loop in self.subscribers.items():
            if queue not in self.pending:
                with suppress(RuntimeError):
                    loop.call_soon_threadsafe(queue.put_nowait, None)
                    self.pending.add(queue)

    def publish(self, job: dict) -> None:
        with self.lock:
            self.snapshot = deepcopy(job)
            self.closed = job["status"] in _TERMINAL
            self._notify()

    def append(self, stream: str, text: str) -> None:
        text = _excerpt(_redact_secrets(text), _LOG_LIMIT)
        if not text:
            return
        size = len(text.encode("utf-8"))
        with self.lock:
            if self.closed:
                return
            self.seq += 1
            self.chunks.append(({"seq": self.seq, "stream": stream, "text": text, "at": _now()}, size))
            self.bytes += size
            while len(self.chunks) > _LOG_CHUNKS or self.bytes > _LOG_LIMIT:
                self.bytes -= self.chunks.popleft()[1]
            self._notify()

    def replay_summary(self, job: dict) -> None:
        for stream, field in (("stdout", "output"), ("stderr", "stderr")):
            self.append(stream, job.get(field) or "")


class _AgentJobManager:
    """管理任务快照。后台线程退出后才释放并发席位。"""

    MAX_ACTIVE_JOBS = MAX_ACTIVE_JOBS

    def __init__(self):
        self._path = paths.data_root() / "agent_hub_jobs.json"
        self._lock = RLock()
        self._cancel_events: dict[str, Event] = {}
        self._jobs: dict[str, dict] = {}
        self._live_logs: dict[str, _LiveLog] = {}
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError, RecursionError):
            _LOG.warning("无法读取本机 Agent 任务历史")
            return
        if not isinstance(saved, list):
            return
        required = {"job_id", "status", "agent", "task", "workdir", "project_id", "allow_write", "timeout"}
        for job in saved[-_MAX_HISTORY:]:
            if not isinstance(job, dict) or not required <= job.keys() or not isinstance(job["job_id"], str):
                continue
            if job["status"] == "running" or job["status"] == "cancelling":
                job.update(status="failed", finished_at=_now(), error="后端已重启，任务结果未知")
            for field in ("task", "output", "stderr", "error"):
                if isinstance(job.get(field), str):
                    job[field] = _redact_secrets(job[field])
            self._jobs[job["job_id"]] = job

    def _save(self) -> None:
        try:
            atomic_json_write(self._path, list(self._jobs.values()))
        except OSError:
            _LOG.exception("无法保存本机 Agent 任务历史")

    def start(
        self, body: _JobRequest, *, handoff_from_job_id: str = "", prompt: str | None = None,
        tried_agents: list[str] | None = None, relay_reason: str = "",
    ) -> dict:
        agent, task = body.agent.strip().lower(), body.task.strip()
        if not is_cli_agent_provider(agent):
            raise HTTPException(422, "不支持的本地 Agent")
        if not task:
            raise HTTPException(422, "任务内容不能为空")
        try:
            from app.backend.security import validate_agent_workdir
            path = validate_agent_workdir(body.workdir) if body.workdir is not None else Path.cwd()
            if not path.is_dir():
                raise ValueError
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(422, "工作目录必须是已存在的目录") from exc
        if not find_agent_binary(agent):
            raise HTTPException(400, f"本机未找到 {CLI_AGENT_SPECS[agent]['label']}")

        key = uuid4().hex
        cancel_event = Event()
        job = {
            "job_id": key, "agent": agent, "status": "running", "task": _redact_secrets(task),
            "workdir": str(path), "project_id": body.project_id, "allow_write": body.allow_write,
            "model": body.model.strip() or CLI_AGENT_SPECS[agent]["default_model"], "timeout": body.timeout,
            "handoff_from_job_id": handoff_from_job_id, "created_at": _now(), "finished_at": None,
            "output": "", "stderr": "", "error": "", "git_receipt": None, "usage": None,
        }
        if body.auto_relay or body.role != "orchestrator" or body.relay_depth:
            job.update(auto_relay=body.auto_relay, role=body.role, relay_depth=body.relay_depth,
                       tried_agents=[*(tried_agents or []), agent])
        live_log = _LiveLog(job)
        with self._lock:
            if len(self._cancel_events) >= self.MAX_ACTIVE_JOBS:
                raise HTTPException(429, "后台 Agent 任务已满，请等待现有任务结束")
            self._jobs[key] = job
            self._cancel_events[key] = cancel_event
            self._live_logs[key] = live_log
            try:
                Thread(target=self._run, args=(job, prompt or task, cancel_event, live_log), daemon=True).start()
            except RuntimeError as exc:
                del self._jobs[key]
                del self._cancel_events[key]
                del self._live_logs[key]
                raise HTTPException(503, "无法启动后台 Agent 任务") from exc
            if relay_reason:
                source = self._jobs[handoff_from_job_id]
                source.update(relay_status="relayed", relayed_to_job_id=key)
                source.setdefault("relay_events", []).append({
                    "from_provider": source["agent"], "to_provider": agent,
                    "reason": relay_reason, "error_kind": relay_reason, "job_id": key, "ts": _now(),
                })
            if len(self._jobs) > _MAX_HISTORY:
                oldest = next(job_id for job_id in self._jobs if job_id not in self._cancel_events
                              and (not relay_reason or job_id != handoff_from_job_id))
                del self._jobs[oldest]
                self._live_logs.pop(oldest, None)
            self._save()
            return deepcopy(job)

    def _get(self, key: str) -> dict:
        job = self._jobs.get(key)
        if job is None:
            raise HTTPException(404, "Agent 任务不存在")
        return job

    def get(self, key: str) -> dict:
        with self._lock:
            return deepcopy(self._get(key))

    def list(self, project_id: str, limit: int) -> dict:
        with self._lock:
            matches = [job for job in reversed(self._jobs.values()) if not project_id or job["project_id"] == project_id]
            return {"status": "ok", "active_count": len(self._cancel_events), "jobs": deepcopy(matches[:limit])}

    def cancel(self, key: str) -> dict:
        with self._lock:
            job = self._get(key)
            if job["status"] == "running":
                self._cancel_events[key].set()
                job["status"] = "cancelling"
                self._save()
                self._live_logs[key].publish(job)
            return deepcopy(job)

    def stream(self, key: str, after_seq: int) -> AsyncIterator[str]:
        with self._lock:
            job = self._get(key)
            live_log = self._live_logs.get(key)
            if live_log is None:
                seq = job.get("stream_seq", 0)
                live_log = _LiveLog(job, seq if type(seq) is int and seq > 0 else 0)
                live_log.replay_summary(job)
                live_log.publish(job)
                self._live_logs[key] = live_log
        return self._stream_events(live_log, after_seq)

    async def _stream_events(self, live_log: _LiveLog, after_seq: int) -> AsyncIterator[str]:
        previous_status = None
        started = monotonic()
        queue: asyncio.Queue[None] = asyncio.Queue(maxsize=1)
        with live_log.lock:
            live_log.subscribers[queue] = asyncio.get_running_loop()
            created_at = live_log.snapshot.get("created_at", "")
        with suppress(TypeError, ValueError):
            created = datetime.fromisoformat(created_at)
            if created.tzinfo is not None:
                started -= (datetime.now(timezone.utc) - created).total_seconds()
        try:
            while True:
                with live_log.lock:
                    job = live_log.snapshot
                    chunks = [chunk for chunk, _ in live_log.chunks if chunk["seq"] > after_seq]
                status = job["status"]
                status_changed = status != previous_status
                if status_changed:
                    previous_status = status
                    elapsed = job.get("elapsed_s", round(max(0, monotonic() - started), 2))
                    yield _sse("status", {"job_id": job["job_id"], "status": status, "elapsed_s": elapsed})
                for chunk in chunks:
                    after_seq = chunk["seq"]
                    yield _sse("chunk", chunk, after_seq)
                if status in _TERMINAL:
                    yield _sse("done", _redact_payload(job))
                    return
                if status_changed or chunks:
                    continue
                try:
                    await asyncio.wait_for(queue.get(), timeout=_HEARTBEAT_S)
                except TimeoutError:
                    yield ": ping\n\n"
                else:
                    with live_log.lock:
                        live_log.pending.discard(queue)
        finally:
            with live_log.lock:
                live_log.subscribers.pop(queue, None)
                live_log.pending.discard(queue)

    def revert(self, key: str, requested: list[str]) -> dict:
        selected = tuple(dict.fromkeys(requested))
        with self._lock:
            job = self._get(key)
            if job["status"] not in _TERMINAL:
                raise HTTPException(409, "任务仍在运行中")
            if not job["allow_write"]:
                raise HTTPException(422, "任务没有工作区写入权限")
            root = _workspace_root(job["workdir"])
            for active_key in self._cancel_events:
                other = Path(self._jobs[active_key]["workdir"])
                if root.is_relative_to(other) or other.is_relative_to(root):
                    raise HTTPException(409, "工作区有正在运行的 Agent 任务")
            scope = _revert_scope(job)
            for name in selected:
                path = _workspace_path(root, name)
                try:
                    mode = path.lstat().st_mode
                except FileNotFoundError:
                    mode = None
                except OSError as exc:
                    raise HTTPException(422, "无法检查选定文件") from exc
                if name not in scope or (mode is not None and not stat.S_ISREG(mode)):
                    raise HTTPException(422, "只能还原任务回执中的已跟踪改动文件")
            try:
                git = _open_workspace_git(root)
                head = _head_commit(git) if git else ""
                if not head:
                    raise HTTPException(422, "工作区必须是具有 HEAD 提交的 Git 仓库")
                git.disable_filters()
                tracked = git.tracked(())
                conflicts = _restore_conflicts(tracked)
                # 字面路径也能匹配同名目录。禁止还原时隐式移除索引里的父路径或子路径。
                if git.untracked(pathspec=selected) or any(
                    name in conflicts or not _can_restore(tracked.get(name, [])) for name in selected
                ):
                    raise HTTPException(422, "文件没有可还原的已跟踪改动，或会覆盖未跟踪文件")
                try:
                    result = git("restore", f"--source={head}", "--staged", "--worktree", "--", *selected)
                    result.check_returncode()
                    scope.difference_update(selected)
                finally:
                    # 即使 Git 中途失败，也要刷新回执，且把原始还原范围保留下来。
                    job["revert_scope"] = sorted(scope)
                    job["git_receipt"] = _collect_git_receipt(job["workdir"])
                    self._save()
                    if (live_log := self._live_logs.get(key)) is not None:
                        live_log.publish(job)
            except (OSError, subprocess.SubprocessError) as exc:
                raise HTTPException(422, "Git 无法安全还原选定文件") from exc
            return {"status": "ok", "reverted": list(selected), "job": deepcopy(job)}

    def _run(self, job: dict, prompt: str, cancel_event: Event, live_log: _LiveLog) -> None:
        started = monotonic()
        agent = job["agent"]
        status = "failed"
        receipt = usage = returncode = None
        output = stderr = error = ""
        elapsed_ms = 0.0
        try:
            result = {}
            try:
                result = run_agent_task(
                    agent, prompt, workdir=job["workdir"], allow_write=job["allow_write"],
                    timeout=job["timeout"], model=job["model"], cancel_event=cancel_event, track_usage=False,
                    on_chunk=live_log.append,
                )
            except Exception as exc:
                error = _redact_secrets(str(exc) or type(exc).__name__)
            elapsed_ms = (monotonic() - started) * 1000
            returncode = result.get("returncode")
            raw_output, raw_stderr = result.get("output") or "", result.get("stderr") or ""
            output = _excerpt(_redact_secrets(raw_output))
            stderr = _excerpt(_redact_secrets(raw_stderr), 2000)
            status = "cancelled" if result.get("cancelled") else "done" if result.get("ok") else "failed"
            if status == "failed" and not error:
                cli_error = _excerpt(output, 2000) if job.get("auto_relay") else ""
                error = stderr or cli_error or (
                    f"Agent 未返回成功结果（退出码 {returncode if returncode is not None else '未知'}）"
                )
            try:
                receipt = _collect_git_receipt(job["workdir"])
            except Exception:
                _LOG.warning("无法采集 Agent 任务 Git 回执")
            try:
                usage = result.get("usage") or extract_cli_usage(agent, "", prompt, raw_output, result.get("thinking") or "")
            except Exception:
                _LOG.warning("无法提取 Agent 任务用量")
        except Exception as exc:
            status = "failed"
            error = _redact_secrets(str(exc) or type(exc).__name__)
        finally:
            if isinstance(usage, dict) and type(usage.get("total_tokens")) is int and usage["total_tokens"] > 0:
                with suppress(Exception):
                    BudgetGovernor().record_provider_usage(agent, usage["total_tokens"])
            with self._lock:
                if cancel_event.is_set():
                    status, error = "cancelled", ""
                self._cancel_events.pop(job["job_id"], None)
                job.update(
                    status=status, finished_at=_now(), elapsed_s=round(elapsed_ms / 1000, 2),
                    output=output, stderr=stderr, error=_excerpt(error, 2000),
                    returncode=returncode, git_receipt=receipt, usage=usage,
                    revert_scope=getattr(receipt, "tracked_paths", []),
                )
                if not live_log.seq:
                    live_log.replay_summary(job)
                if live_log.seq:
                    job["stream_seq"] = live_log.seq
                # 当前进程已退出。释放席位后在同一把锁内交接，避免被其他请求抢占。
                if status == "failed" and job.get("auto_relay") and job.get("relay_depth", 0) < 2:
                    try:
                        self._auto_relay(job)
                    except Exception:
                        job["relay_status"] = "dispatch_failed"
                        _LOG.warning("自动 Agent 接力任务启动失败")
                if not job.get("relayed_to_job_id"):
                    self._save()
                live_log.publish(job)

        try:
            if usage is not None and os.environ.get("RA_DISABLE_USAGE_ANALYTICS") != "1":
                ledger_status = {"cancelled": "cancelled", "done": "ok", "failed": "error"}[status]
                usage_analytics.record_usage(
                    caller_agent=f"agent_hub:{agent}", software_runtime=agent, model_name=job["model"],
                    project_id=job["project_id"], task_type="handoff" if job["handoff_from_job_id"] else "cli_task",
                    input_tokens=usage.get("input_tokens", 0), output_tokens=usage.get("output_tokens", 0),
                    thinking_tokens=usage.get("thinking_tokens", 0), usage_source=usage.get("source", "estimated"),
                    latency_ms=elapsed_ms, status=ledger_status,
                )
        except Exception:
            _LOG.warning("无法记录 Agent 任务用量")

    def _auto_relay(self, job: dict) -> None:
        fault = classify_relay_error(f"{job['error']}\n{job['stderr']}")
        if not fault["failover"]:
            return
        if job.get("role") == "sut":
            job["relay_status"] = "sut_fail_closed"
            return
        try:
            chain, _ = BudgetGovernor().load_relay_settings()
        except StorageCorruptError:
            job["relay_status"] = "policy_unavailable"
            return

        tried = job.get("tried_agents", [job["agent"]])
        receipt = job["git_receipt"] or {}
        task = _redact_secrets(job["task"])
        paths = [_redact_secrets(path) for path in receipt.get("changed_files", [])]
        for entry in chain:
            agent = entry["provider"]
            if agent in tried or not is_cli_agent_provider(agent) or not find_agent_binary(agent):
                continue
            packet = build_handoff_packet(
                goal=task, source_provider=job["agent"], target_provider=agent,
                reason=fault["error_kind"],
                exact_next_action="检查现有工作区和已完成工作，从中断处继续原任务",
                frozen_redlines=["只读工作区，不得写入"] if not job["allow_write"] else [],
                completed_facts=[f"已改动文件：{', '.join(paths)}"] if paths else [],
            )
            try:
                self.start(
                    _JobRequest(
                        agent=agent, task=task, workdir=job["workdir"], project_id=job["project_id"],
                        allow_write=job["allow_write"], model=entry["model"], timeout=job["timeout"],
                        auto_relay=True, role=job["role"], relay_depth=job["relay_depth"] + 1,
                    ),
                    handoff_from_job_id=job["job_id"], tried_agents=tried, relay_reason=fault["error_kind"],
                    prompt=f"{packet['markdown']}\n\n原任务\n{task}",
                )
            except HTTPException as exc:
                if exc.status_code == 400:  # CLI 可能在探测和启动之间被卸载。
                    continue
                job["relay_status"] = "dispatch_failed"
            return
        job["relay_status"] = "no_candidate"

    def handoff(self, key: str, body: _HandoffRequest) -> dict:
        source = self.get(key)
        if source["status"] in {"running", "cancelling"}:
            raise HTTPException(409, "源任务仍在运行中，请等待结束或先取消后再发起跨 Agent 接力，避免并发修改同一工作区")
        role = source.get("role", "orchestrator")
        target, model = body.target_agent.strip().lower(), body.model.strip()
        if role == "sut":
            if target != source["agent"] or (model and model != source["model"]):
                raise HTTPException(409, "sut（科研被测模型）任务不能通过接力更换 Agent 或模型")
            model = source["model"]
        receipt = source.get("git_receipt") or {}
        parts = [
            "Continue seamlessly from the current workspace state without repeating completed work.",
            f"Original task:\n{source['task']}",
            f"Previous agent: {source['agent']}\nPrevious status: {source['status']}",
            f"Prior output:\n{source.get('output', '')[:3000]}",
            f"Git receipt:\nBranch: {receipt.get('branch', '')}\n"
            f"Changed files: {', '.join(receipt.get('changed_files', []))}\n"
            f"Diff stat: {receipt.get('diff_stat', '')}",
        ]
        for key_name in ("error", "stderr"):
            if source.get(key_name):
                parts.append(f"Previous {key_name}:\n{source[key_name][:1000]}")
        if body.extra_instruction.strip():
            parts.append(f"Additional user instruction:\n{body.extra_instruction.strip()}")
        return self.start(
            _JobRequest(
                agent=target, task=source["task"], workdir=source["workdir"], project_id=source["project_id"],
                allow_write=source["allow_write"] if body.allow_write is None else body.allow_write,
                model=model, role=role, timeout=source["timeout"] if body.timeout is None else body.timeout,
            ),
            handoff_from_job_id=key, prompt=_redact_secrets("\n\n".join(parts)),
        )


def register_agent_hub_routes(app: FastAPI) -> None:
    jobs = _AgentJobManager()
    router = APIRouter(route_class=_AgentHubRoute)
    local_only = [Depends(require_local_origin)]

    @router.post(_JOBS, dependencies=local_only)
    def create_job(body: _JobRequest) -> dict:
        return {"status": "ok", "job": jobs.start(body)}

    @router.get(_JOBS)
    def list_jobs(project_id: str = "", limit: int = Query(20, ge=1, le=_MAX_HISTORY)) -> dict:
        return jobs.list(project_id, limit)

    @router.get(_JOBS + "/{job_id}")
    def get_job(job_id: str) -> dict:
        return {"status": "ok", "job": jobs.get(job_id)}

    @router.get(_JOBS + "/{job_id}/stream")
    def stream_job(
        job_id: str, after_seq: int = Query(0, ge=0), last_event_id: str | None = Header(None),
    ) -> StreamingResponse:
        if last_event_id is not None:
            with suppress(ValueError):
                after_seq = max(after_seq, int(last_event_id))
        return StreamingResponse(
            jobs.stream(job_id, after_seq), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get(_JOBS + "/{job_id}/diff")
    def diff_job(job_id: str, path: str = "") -> dict:
        return _workspace_diff(jobs.get(job_id), path)

    @router.get(_JOBS + "/{job_id}/files")
    def list_job_files(job_id: str, limit: int = Query(120, ge=1, le=500)) -> dict:
        return _workspace_files(jobs.get(job_id), limit)

    @router.post(_JOBS + "/{job_id}/revert", dependencies=local_only)
    def revert_job(job_id: str, body: _RevertRequest) -> dict:
        return jobs.revert(job_id, body.paths)

    @router.post(_JOBS + "/{job_id}/cancel", dependencies=local_only)
    def cancel_job(job_id: str) -> dict:
        return {"status": "ok", "job": jobs.cancel(job_id)}

    @router.post(_JOBS + "/{job_id}/handoff", dependencies=local_only)
    def handoff_job(job_id: str, body: _HandoffRequest) -> dict:
        return {"status": "ok", "job": jobs.handoff(job_id, body)}

    @router.get("/api/analytics/usage")
    def get_usage(days: int = 30, project_id: str = "", recent_limit: int = 20) -> dict:
        return usage_analytics.query_usage_summary(days=days, project_id=project_id, recent_limit=recent_limit)

    @router.post("/api/analytics/usage/clear", dependencies=local_only)
    def clear_usage() -> dict:
        return usage_analytics.clear_usage()

    app.include_router(router)
