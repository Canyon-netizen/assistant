"""来源只读、稳定标识及结束判定；远端命令只用本机 sh 模拟。"""
import os
import shutil
import subprocess
from contextlib import closing
from dataclasses import replace
from hashlib import sha256

import pytest

from router import state
from router.engine import intake
from router.sources import manual_trigger, read_log, scan_server_log, scan_task_dir, scan_task_dirs


@pytest.fixture
def conn(tmp_path):
    state.connect_router_state(tmp_path / "state.db").close()
    with closing(state.open_router_state(tmp_path / "state.db")) as connection:
        yield connection


def log_spec(path, ssh=None):
    return {"node": "test-node", "path": str(path), "ssh": ssh}


def test_log_matching_offsets_and_duplicate(conn, tmp_path):
    path = tmp_path / "log"
    prefix = "中文\nnope\n TEST_EXIT=0\ntest_EXIT=0\nTEST_EXIT=0 extra\n".encode("utf-8")
    path.write_bytes(prefix + b"TEST_EXIT=-12\r\nRUN2_EXIT=0\n")
    events = scan_server_log(conn, log_spec(path))
    assert [event.text for event in events] == ["TEST_EXIT=-12", "RUN2_EXIT=0"]
    assert events[0].meta == {"node": "test-node", "path": str(path), "offset": len(prefix),
                              "name": "TEST", "exit_code": -12}
    assert events[0].source == "server_log" and not events[0].human
    assert events[0].actor == "server:test-node"
    assert intake(conn, events[0]) == "stored"
    again = scan_server_log(conn, log_spec(path))
    assert [event.trigger_id for event in events] == [event.trigger_id for event in again]
    assert intake(conn, again[0]) == "duplicate"


def test_rewritten_log_same_offset_and_line_is_new(conn, tmp_path):
    path = tmp_path / "log"
    path.write_bytes(b"old\nTEST_EXIT=0\n")
    first = scan_server_log(conn, log_spec(path))[0]
    path.write_bytes(b"new\nTEST_EXIT=0\n")
    second = scan_server_log(conn, log_spec(path))[0]
    assert first.meta["offset"] == second.meta["offset"]
    assert first.text == second.text and first.trigger_id != second.trigger_id


def test_identical_log_rewrite_remains_duplicate(conn, tmp_path):
    path = tmp_path / "log"
    content = b"TEST_EXIT=0\n"
    path.write_bytes(content)
    first = scan_server_log(conn, log_spec(path))[0]
    assert first.meta["offset"] == 0
    assert intake(conn, first) == "stored"
    path.write_bytes(content)
    repeated = scan_server_log(conn, log_spec(path))[0]
    assert repeated.trigger_id == first.trigger_id
    assert intake(conn, repeated) == "duplicate"


def test_task_reverting_to_old_content_is_a_new_event(conn, tmp_path):
    status = tmp_path / "STATUS.md"
    ids = []
    for index, content in enumerate(("A", "B", "A")):
        status.write_text(content, encoding="utf-8")
        trigger = replace(scan_task_dir(conn, tmp_path)[0], at=f"2026-11-23T00:00:0{index}.000+00:00")
        ids.append(trigger.trigger_id)
        assert intake(conn, trigger) == "stored"
        assert scan_task_dir(conn, tmp_path) == []
    assert len(set(ids)) == 3


def test_missing_log(conn, tmp_path, capsys):
    assert scan_server_log(conn, log_spec(tmp_path / "missing")) == []
    assert "下次会重试" in capsys.readouterr().err


def test_read_log_bytes_empty_and_missing(tmp_path):
    path = tmp_path / "log"
    path.write_bytes(b"\xff\x00TEST_EXIT=0\n")
    assert read_log(log_spec(path)) == path.read_bytes()
    path.write_bytes(b"")
    assert read_log(log_spec(path)) == b""
    path.unlink()
    assert read_log(log_spec(path)) is None


@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="需要本机 POSIX sh，不使用真 ssh")
def test_remote_command_quoting_and_failure(conn, tmp_path, capsys):
    path = tmp_path / "a space's log"
    path.write_bytes(b"TEST_EXIT=0\n")
    assert scan_server_log(conn, log_spec(path, ["sh", "-c"]))[0].meta["exit_code"] == 0
    assert scan_server_log(conn, log_spec(path, ["sh", "-c", "exit 7", "secret"])) == []
    assert "secret" not in capsys.readouterr().err


def test_remote_timeout_hides_exception(conn, tmp_path, monkeypatch, capsys):
    from unittest.mock import Mock
    mocked = Mock(side_effect=subprocess.TimeoutExpired("secret", 60, stderr=b"private"))
    monkeypatch.setattr("router.sources.subprocess.run", mocked)
    assert scan_server_log(conn, log_spec(tmp_path / "log", ["ssh", "secret"])) == []
    assert "secret" not in capsys.readouterr().err
    assert mocked.call_args.kwargs == {"capture_output": True, "timeout": 60}


def test_task_changes_counts_and_read_only(conn, tmp_path):
    directory = tmp_path / "task"
    directory.mkdir()
    (directory / "TASK.md").write_text("# 任务", encoding="utf-8")
    (directory / "STATUS.md").write_text("## 1. 进度\n进行中\n", encoding="utf-8")
    first = scan_task_dir(conn, directory)[0]
    assert first.meta["change"] == "first_seen" and first.meta["decisions_count"] == 0
    assert first.meta["files"]["DECISIONS.md"] is None
    assert first.meta["files"]["TASK.md"] == sha256((directory / "TASK.md").read_bytes()).hexdigest()
    intake(conn, replace(first, at="2026-11-23T00:00:00.000+00:00"))
    assert scan_task_dir(conn, directory) == []
    (directory / "STATUS.md").write_text("## 1. 进度\n更新了\n", encoding="utf-8")
    (directory / "DECISIONS.md").write_text("1. 决定\n2. 第二条\n- 不算\n", encoding="utf-8")
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in directory.iterdir()}
    second = scan_task_dir(conn, directory)[0]
    assert second.meta["change"] == "changed"
    assert second.meta["changed_files"] == ["STATUS.md", "DECISIONS.md"]
    assert second.meta["decisions_count"] == 2 and "新增 2 条" in second.text
    assert scan_task_dirs(conn, {"task_status": {"task_dirs": [str(directory)]}})[0].trigger_id == second.trigger_id
    after = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in directory.iterdir()}
    assert before == after
    intake(conn, second)
    assert scan_task_dir(conn, directory) == []


@pytest.mark.parametrize("status, done", [
    ("## 1. 当前状态\n**阶段 0+1 已收尾**\n", True),
    ("## 1. 当前状态\n**任务已完成**\n", True),
    ("## 1. 当前状态\n第 1 步已完成\n", False),
    ("## 1. 当前状态\n进行中\n## 4. 记录\n任务已完成\n", False),
    ("## 4. 记录\n任务已完成\n", False),
    ("## 10. 汇报\n任务已完成\n", False),
])
def test_status_done_only_first_section(conn, tmp_path, status, done):
    (tmp_path / "STATUS.md").write_text(status, encoding="utf-8")
    assert scan_task_dir(conn, tmp_path)[0].meta["status_done"] is done


def test_manual_threads_and_meta(tmp_path):
    first, second = manual_trigger("你好"), manual_trigger("你好")
    assert first.thread != second.thread and first.trigger_id != second.trigger_id
    assert first.actor == "user" and first.human and first.meta == {}
    assert manual_trigger("进度", thread="one").thread == "manual:one"
    assert manual_trigger("计划", new_task="任务").meta == {"new_task": True, "title": "任务"}
    assert manual_trigger("停", stop="abcd").meta == {"stop": "abcd"}
    attached = manual_trigger("进度", ticket="full-ticket-id")
    assert attached.meta == {"ticket": "full-ticket-id"}
    assert attached.thread not in (first.thread, second.thread)
