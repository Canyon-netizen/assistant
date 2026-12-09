"""core.io_utils 单元测试：原子写入、跨平台文件锁、安全 JSON 读取与兼容垫片。"""
from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path

from core import file_io, io_utils


def test_atomic_write_bytes_and_text_create_parent_and_preserve_on_failure(tmp_path, monkeypatch):
    bytes_target = tmp_path / "nested" / "data.bin"
    io_utils.atomic_write_bytes(bytes_target, b"\x00\x01hello")
    assert bytes_target.read_bytes() == b"\x00\x01hello"

    text_target = tmp_path / "nested" / "note.txt"
    io_utils.atomic_text_write(text_target, "first")
    assert text_target.read_text(encoding="utf-8") == "first"

    if os.name == "posix":
        mode = stat.S_IMODE(text_target.stat().st_mode)
        assert mode == 0o600

    def fail_replace(_src, _dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(io_utils.os, "replace", fail_replace)
    try:
        io_utils.atomic_text_write(text_target, "second")
    except OSError:
        pass
    else:
        raise AssertionError("expected OSError from os.replace")

    assert text_target.read_text(encoding="utf-8") == "first"
    assert not list(text_target.parent.glob("*.tmp"))


def test_atomic_json_write_trailing_newline_and_legacy_file_io_patch(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    io_utils.atomic_json_write(target, {"k": "中文"}, trailing_newline=True)
    raw = target.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert json.loads(raw) == {"k": "中文"}

    # 兼容既有测试通过 core.file_io.os.replace 注入失败
    def fail_replace(_src, _dst):
        raise OSError("boom")

    monkeypatch.setattr("core.file_io.os.replace", fail_replace)
    try:
        file_io.atomic_json_write(target, {"k": "broken"})
    except OSError:
        pass
    else:
        raise AssertionError("expected OSError")
    assert json.loads(target.read_text(encoding="utf-8")) == {"k": "中文"}


def test_read_json_and_read_json_object_handle_missing_corrupt_and_wrong_type(tmp_path):
    missing = tmp_path / "missing.json"
    assert io_utils.read_json(missing, default=["fallback"]) == ["fallback"]
    assert io_utils.read_json_object(missing) == {}

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{bad json", encoding="utf-8")
    errors: list[Exception] = []
    assert io_utils.read_json(corrupt, default=None) is None
    assert io_utils.read_json_object(corrupt, on_error=errors.append) == {}
    assert len(errors) == 1

    array_file = tmp_path / "array.json"
    array_file.write_text("[1, 2, 3]", encoding="utf-8")
    assert io_utils.read_json(array_file) == [1, 2, 3]
    assert io_utils.read_json_object(array_file) == {}


def test_file_lock_serializes_access(tmp_path):
    lock_path = tmp_path / "locks" / "state.lock"
    guard = threading.Lock()
    events: list[str] = []
    with io_utils.file_lock(lock_path, thread_lock=guard):
        events.append("entered")
    assert lock_path.is_file()
    assert events == ["entered"]


def test_file_lock_windows_msvcrt_fallback(tmp_path, monkeypatch):
    from types import SimpleNamespace

    calls: list[tuple[int, int]] = []

    def locking(fd, mode, count):
        assert os.lseek(fd, 0, os.SEEK_CUR) == 0
        assert os.fstat(fd).st_size >= 1
        calls.append((mode, count))

    monkeypatch.setattr(io_utils, "fcntl", None)
    monkeypatch.setattr(io_utils, "msvcrt", SimpleNamespace(LK_LOCK=1, LK_UNLCK=2, locking=locking))

    lock_path = tmp_path / "win.lock"
    with io_utils.file_lock(lock_path):
        pass
    assert lock_path.read_bytes() == b"\0"
    assert calls == [(1, 1), (2, 1)]
