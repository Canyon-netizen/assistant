"""后端公共 I/O 微工具单一真源（仅依赖 Python 标准库，零外部模块耦合）。

提供原子文件写入（bytes / text / JSON）、容错 JSON 读取与跨平台文件锁。
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import threading
from typing import Any, Callable
import uuid

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]


def atomic_write_bytes(
    path: str | Path,
    data: bytes,
    *,
    mode: int | None = 0o600,
    fsync: bool = True,
) -> None:
    """将字节内容原子写入目标路径，失败时保留旧文件并清理临时文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    open_mode = 0o666 if mode is None else mode
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, open_mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass  # 不用清理失败掩盖原始写入错误。


def atomic_text_write(
    path: str | Path,
    text: str,
    *,
    mode: int | None = 0o600,
    encoding: str = "utf-8",
    newline: str | None = None,
    fsync: bool = True,
) -> None:
    """将文本原子写入目标路径，失败时保留旧文件并清理临时文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    open_mode = 0o666 if mode is None else mode
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, open_mode)
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as handle:
            handle.write(text)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass  # 不用清理失败掩盖原始写入错误。


def atomic_json_write(
    path: str | Path,
    value: Any,
    *,
    indent: int = 2,
    ensure_ascii: bool = False,
    trailing_newline: bool = False,
    mode: int | None = 0o600,
) -> None:
    """将 JSON 序列化后原子替换写入目标路径。"""
    text = json.dumps(value, ensure_ascii=ensure_ascii, indent=indent)
    if trailing_newline:
        text += "\n"
    atomic_text_write(
        path,
        text,
        mode=mode,
        newline="\n" if trailing_newline else None,
    )


def read_json(path: str | Path, default: Any = None) -> Any:
    """安全读取并解析 JSON 文件；读取或解析失败时返回 default。"""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return default


def read_json_object(
    path: str | Path,
    *,
    default: dict[str, Any] | None = None,
    on_error: Callable[[Exception], None] | None = None,
) -> dict[str, Any]:
    """安全读取 JSON 字典对象；不存在、损坏或非 dict 时返回 fallback。"""
    fallback: dict[str, Any] = {} if default is None else default
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fallback
    except (OSError, ValueError, RecursionError) as exc:
        if on_error is not None:
            on_error(exc)
        return fallback
    return value if isinstance(value, dict) else fallback


@contextmanager
def lock_file_handle(lock):
    """对已打开的锁文件句柄加排他锁（POSIX flock / Windows msvcrt）。"""
    if fcntl is not None:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield
        return
    if msvcrt is not None:
        if lock.seek(0, 2) == 0:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        return
    yield


@contextmanager
def file_lock(lock_path: str | Path, *, thread_lock: threading.Lock | None = None):
    """结合可选线程锁与跨进程文件锁的上下文管理器。"""
    target = Path(lock_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    guard = thread_lock if thread_lock is not None else nullcontext()
    with guard, target.open("a+b") as lock, lock_file_handle(lock):
        yield
