"""配置默认值、严格类型和三层任务目录发现。"""
import json
from pathlib import Path

import pytest

from router.config import load_config


def config_file(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path


def test_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    result = load_config(tmp_path / "missing.json")
    assert result == {"state_dir": str(tmp_path / "router"), "db": str(tmp_path / "assistant_state.db"),
                      "executor": {"agent": "codex", "codex_bin": "codex", "effort": "medium",
                                   "mcp_url": None, "fake_scripts": {}},
                      "tick_seconds": 5, "server_log": {"interval_seconds": 300, "files": []},
                      "task_status": {"interval_seconds": 300, "task_dirs": [], "task_roots": []}}
    assert not (tmp_path / "missing.json").exists()


def test_discovery_depth_exclusions_and_deduplication(tmp_path):
    root = tmp_path / "root"
    valid = (root, root / "one", root / "one/two/three")
    invalid = (root / "one/two/three/four", root / ".git/task", root / "node_modules/task",
               root / ".hidden/task")
    for directory in (*valid, *invalid):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "TASK.md").write_text("任务", encoding="utf-8")
        (directory / "STATUS.md").write_text("进度", encoding="utf-8")
    incomplete = root / "incomplete"
    incomplete.mkdir()
    (incomplete / "TASK.md").touch()
    explicit = tmp_path / "explicit"
    result = load_config(config_file(tmp_path, {"task_status": {
        "task_roots": [str(root)], "task_dirs": [str(valid[1]), str(valid[1] / ".." / "one"), str(explicit)]}}))
    assert set(result["task_status"]["task_dirs"]) == {str(path.resolve()) for path in (*valid, explicit)}
    assert len(result["task_status"]["task_dirs"]) == 4


@pytest.mark.parametrize("content", [
    [], {"extra": True}, {"state_dir": None}, {"db": 2}, {"tick_seconds": True},
    {"tick_seconds": 0}, {"tick_seconds": 1.5}, {"server_log": []}, {"task_status": None},
    {"server_log": {"other": 1}}, {"task_status": {"interval_seconds": -1}},
    {"server_log": {"files": {}}}, {"server_log": {"files": [1]}},
    {"server_log": {"files": [{"node": "n"}]}},
    {"server_log": {"files": [{"path": "x", "node": ""}]}},
    {"server_log": {"files": [{"path": "x", "node": "n", "ssh": "ssh"}]}},
    {"server_log": {"files": [{"path": "x", "node": "n", "ssh": []}]}},
    {"server_log": {"files": [{"path": "/x", "node": "n", "ssh": [1]}]}},
    {"task_status": {"task_dirs": "x"}}, {"task_status": {"task_roots": [None]}},
])
def test_bad_config(tmp_path, content):
    with pytest.raises(ValueError):
        load_config(config_file(tmp_path, content))


def test_paths_and_remote_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = load_config(config_file(tmp_path, {"state_dir": "state", "db": "state.db", "server_log": {
        "files": [{"node": "local", "path": "a.log"},
                  {"node": "remote", "path": "/home/user/a.log", "ssh": ["ssh", "host"]}]}}))
    assert Path(result["state_dir"]) == tmp_path / "state"
    assert Path(result["db"]) == tmp_path / "state.db"
    assert result["server_log"]["files"][0]["path"] == str(tmp_path / "a.log")
    assert result["server_log"]["files"][1]["path"] == "/home/user/a.log"


def test_invalid_json(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON"):
        load_config(path)


def test_executor_and_log_task_directory(tmp_path):
    script = {"steps": [{"message": "三句摘要"}]}
    result = load_config(config_file(tmp_path, {
        "executor": {"agent": "fake", "fake_scripts": {"summarize": script}},
        "server_log": {"files": [{"node": "n", "path": "local.log", "task_dir": str(tmp_path / "task")}]}}))
    assert result["executor"] == {"agent": "fake", "codex_bin": "codex", "effort": "medium",
                                  "mcp_url": None, "fake_scripts": {"summarize": script}}
    assert result["server_log"]["files"][0]["task_dir"] == str(tmp_path / "task")


@pytest.mark.parametrize("content", [
    {"executor": None}, {"executor": {"agent": "other"}}, {"executor": {"agent": []}},
    {"executor": {"codex_bin": ""}}, {"executor": {"effort": 1}},
    {"executor": {"mcp_url": False}}, {"executor": {"fake_scripts": []}},
    {"executor": {"extra": True}},
    {"server_log": {"files": [{"node": "n", "path": "log", "task_dir": None}]}},
])
def test_invalid_executor_and_task_directory(tmp_path, content):
    with pytest.raises(ValueError):
        load_config(config_file(tmp_path, content))
