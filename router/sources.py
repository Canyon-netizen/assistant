"""只读来源：日志结束行、任务目录快照及手工事件。"""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from router.records import Trigger, new_trigger
from router.state import latest_trigger_on_thread

TASK_FILES = ("TASK.md", "STATUS.md", "DECISIONS.md")


def read_log(spec) -> bytes | None:
    """只读本地或配置指定的远端日志；读不到返回 None，诊断不泄露连接内容。"""
    path = spec["path"]
    try:
        if spec.get("ssh") is None:
            content = Path(path).read_bytes()
        else:
            result = subprocess.run([*spec["ssh"], f"cat -- {shlex.quote(path)}"],
                                    capture_output=True, timeout=60)
            if result.returncode:
                raise OSError("远端命令失败")
            content = result.stdout
    except (OSError, subprocess.SubprocessError):
        # 不打印异常、命令、stdout 或 stderr，避免泄露连接配置和远端内容。
        print(f"日志 {path} 这次读不到，请检查文件和连接；下次会重试", file=sys.stderr)
        return None
    return content


def scan_server_log(conn, spec) -> list[Trigger]:
    """每遍读全文件，用字节偏移及前文指纹区分重写后的结束行。

    位置、文本和前面 4 KB 完全相同的重写仍会被当成重复；文件开头
    的结束行前文总为空。日志开头带每轮不同的时间戳就不会碰到这个限制，
    前提是时间戳仍在该结束行之前的 4 KB 内。
    """
    path, node = spec["path"], spec["node"]
    content = read_log(spec)
    if content is None:
        return []
    events = []
    offset = 0
    for raw in content.splitlines(keepends=True):
        line = raw.rstrip(b"\r\n")
        match = re.fullmatch(rb"([A-Z][A-Z0-9_]*)_EXIT=(-?\d+)", line)
        if match:
            text = line.decode("ascii")
            fingerprint = sha256(content[max(0, offset - 4096):offset]).hexdigest()
            native_id = json.dumps([node, path, offset, text, fingerprint])
            events.append(new_trigger("server_log", native_id, f"server_log:{node}:{path}",
                                      f"server:{node}", False, text,
                                      {"node": node, "path": path, "offset": offset,
                                       "name": match[1].decode("ascii"), "exit_code": int(match[2])}))
        offset += len(raw)
    return events


def _status_done(text):
    section = re.search(r"^## 1(?:[. \t][^\n]*)?\r?\n(.*?)(?=^## |\Z)",
                        text, re.MULTILINE | re.DOTALL)
    return bool(section and re.search(r"(任务|阶段\s*\S{0,8})\s*已(完成|收尾)", section[1]))


def scan_task_dir(conn, task_dir) -> list[Trigger]:
    """用最后一次已入库快照比较；扫描本身不推进游标，也不修改任务目录。"""
    task_dir = str(Path(task_dir).resolve())
    thread = f"task_status:{task_dir}"
    contents = {}
    try:
        for name in TASK_FILES:
            try:
                contents[name] = (Path(task_dir) / name).read_bytes()
            except FileNotFoundError:
                contents[name] = None
    except OSError:
        print(f"任务目录 {task_dir} 这次读不到，请检查权限；下次会重试", file=sys.stderr)
        return []
    files = {name: None if raw is None else sha256(raw).hexdigest() for name, raw in contents.items()}
    previous = latest_trigger_on_thread(conn, thread)
    old = previous.meta if previous else None
    if old is not None and old["files"] == files:
        return []
    changed = [name for name in TASK_FILES if old is None or old["files"].get(name) != files[name]]
    decisions = (contents["DECISIONS.md"] or b"").decode("utf-8", errors="ignore")
    count = len(re.findall(r"^\d+\. ", decisions, re.MULTILINE))
    status = (contents["STATUS.md"] or b"").decode("utf-8", errors="ignore")
    change = "changed" if old else "first_seen"
    text = "第一次看到这个任务目录" if old is None else "；".join(f"{name} 变了" for name in changed)
    if old is not None and count > old.get("decisions_count", 0):
        text += f"；DECISIONS.md 新增 {count - old.get('decisions_count', 0)} 条"
    meta = {"task_dir": task_dir, "task_name": Path(task_dir).name, "change": change,
            "files": files, "changed_files": changed, "decisions_count": count,
            "status_done": _status_done(status)}
    native_id = json.dumps([task_dir, [files[name] for name in TASK_FILES],
                            previous.trigger_id if previous else None])
    return [new_trigger("task_status", native_id,
                        thread, f"file:{task_dir}", False, text, meta)]


def scan_task_dirs(conn, config) -> list[Trigger]:
    events = []
    for task_dir in config["task_status"]["task_dirs"]:
        events.extend(scan_task_dir(conn, task_dir))
    return events


def manual_trigger(text, *, thread=None, new_task=None, stop=None, ticket=None) -> Trigger:
    native_id = uuid4().hex
    meta = {}
    if new_task:
        meta = {"new_task": True, "title": new_task}
    if stop:
        meta = {"stop": stop}
    if ticket:
        meta = {"ticket": ticket}
    return new_trigger("manual", native_id, f"manual:{native_id if thread is None else thread}",
                       "user", True, text, meta)
