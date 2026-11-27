"""读取规则路由器配置；相对路径以当前工作目录为基准。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from core.paths import data_path


def _object(value, allowed, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name} 必须是对象，请修改配置")
    extra = value.keys() - set(allowed)
    if extra:
        raise ValueError(f"{name} 有多余的键：{', '.join(sorted(extra))}，请删除")


def _positive(value, name):
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} 必须是正整数（秒），请修改配置")
    return value


def _path(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空路径字符串，请修改配置")
    return str(Path(value).expanduser().resolve())


def _paths(value, name):
    if not isinstance(value, list):
        raise ValueError(f"{name} 必须是路径列表，请修改配置")
    return list(dict.fromkeys(_path(item, name) for item in value))


def _discover_tasks(roots):
    found = []
    for root in roots:
        for directory, subdirs, files in os.walk(root, followlinks=False):
            depth = len(Path(directory).relative_to(root).parts)
            subdirs[:] = sorted(name for name in subdirs
                                if depth < 3 and not name.startswith(".")
                                and name != "node_modules")
            if {"TASK.md", "STATUS.md"} <= set(files):
                found.append(str(Path(directory).resolve()))
    return found


def load_config(path) -> dict:
    """配置文件不存在时使用默认值；不创建文件或扫描目录中的内容。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f"配置文件读不到或不是有效 JSON，请检查 {path}：{exc}") from exc
    _object(raw, ("state_dir", "db", "tick_seconds", "server_log", "task_status", "executor"), "配置")
    executor = {"agent": "codex", "codex_bin": "codex", "effort": "medium",
                "mcp_url": None, "fake_scripts": {}}
    supplied = raw.get("executor", {})
    _object(supplied, executor, "executor")
    executor.update(supplied)
    if executor["agent"] not in ("codex", "fake"):
        raise ValueError("executor.agent 必须是 codex 或 fake，请修改配置")
    for name in ("codex_bin", "effort"):
        if not isinstance(executor[name], str) or not executor[name].strip():
            raise ValueError(f"executor.{name} 必须是非空字符串，请修改配置")
    if executor["mcp_url"] is not None and (
            not isinstance(executor["mcp_url"], str) or not executor["mcp_url"].strip()):
        raise ValueError("executor.mcp_url 必须是 null 或非空字符串，请修改配置")
    if not isinstance(executor["fake_scripts"], dict):
        raise ValueError("executor.fake_scripts 必须是步骤名到脚本的对象，请修改配置")
    server = raw.get("server_log", {})
    tasks = raw.get("task_status", {})
    _object(server, ("interval_seconds", "files"), "server_log")
    _object(tasks, ("interval_seconds", "task_dirs", "task_roots"), "task_status")
    specs = server.get("files", [])
    if not isinstance(specs, list):
        raise ValueError("server_log.files 必须是列表，请修改配置")
    files = []
    for index, spec in enumerate(specs, 1):
        name = f"server_log.files 第 {index} 项"
        _object(spec, ("node", "path", "ssh", "task_dir"), name)
        if not isinstance(spec.get("node"), str) or not spec["node"].strip():
            raise ValueError(f"{name}.node 必须是非空字符串")
        ssh = spec.get("ssh")
        if ssh is not None and (not isinstance(ssh, list) or not ssh
                                or any(not isinstance(arg, str) or not arg for arg in ssh)):
            raise ValueError(f"{name}.ssh 必须是 null 或非空字符串列表")
        log_path = spec.get("path")
        if not isinstance(log_path, str) or not log_path.strip():
            raise ValueError(f"{name}.path 必须是非空路径字符串")
        # 远端路径属于远端文件系统，不能用本机 Windows Path.resolve 改写。
        if ssh is not None:
            if not log_path.startswith("/"):
                raise ValueError(f"{name}.path 经 ssh 读取时必须是远端绝对路径")
        else:
            log_path = _path(log_path, f"{name}.path")
        files.append({"node": spec["node"], "path": log_path, "ssh": ssh})
        if "task_dir" in spec:
            files[-1]["task_dir"] = _path(spec["task_dir"], f"{name}.task_dir")
    roots = _paths(tasks.get("task_roots", []), "task_status.task_roots")
    directories = _paths(tasks.get("task_dirs", []), "task_status.task_dirs")
    return {
        "executor": executor,
        "state_dir": _path(raw.get("state_dir", str(data_path("router"))), "state_dir"),
        "db": _path(raw.get("db", str(data_path("assistant_state.db"))), "db"),
        "tick_seconds": _positive(raw.get("tick_seconds", 5), "tick_seconds"),
        "server_log": {"interval_seconds": _positive(server.get("interval_seconds", 300),
                                                      "server_log.interval_seconds"), "files": files},
        "task_status": {"interval_seconds": _positive(tasks.get("interval_seconds", 300),
                                                       "task_status.interval_seconds"),
                        "task_dirs": list(dict.fromkeys([*directories, *_discover_tasks(roots)])),
                        "task_roots": roots},
    }
