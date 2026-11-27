"""执行者进程的启动、事件转发、取消和持久化收尾。"""
from __future__ import annotations

import json
import os
import secrets
import signal
import stat
import subprocess
import sys
import threading
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from core.records import _enum, _string
from executors.codex import codex_command
from executors.events import CodexStream, ExecEvent, stop_reason
from router.records import EXECUTOR_AGENTS, ExecutorRun, check_policy, now_ts
from router.state import connect_router_state, finish_run, get_run, insert_run, open_router_state, revoke_token, set_run_pid

ENV_ALLOWLIST = ("PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "SYSTEMDRIVE",
                 "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "CODEX_HOME",
                 "PYTHONNOUSERSITE")


@dataclass
class _RunningProcess:
    """仅保存本进程拥有的子进程；取消标记由锁保护。"""

    process: subprocess.Popen
    token: str | None = None
    cancelled: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


def _snapshot(workdir: Path, runs_dir: Path) -> dict:
    """只记普通文件的修改时间、变更时间和大小；不跟随符号链接。"""
    files = {}
    if workdir == runs_dir:
        return files
    for directory, subdirs, names in os.walk(workdir):
        current = Path(directory)
        subdirs[:] = [name for name in subdirs if current / name != runs_dir]
        if current == runs_dir:
            continue
        for name in names:
            path = current / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                files[path.relative_to(workdir).as_posix()] = (info.st_mtime_ns, info.st_ctime_ns, info.st_size)
    return files


def _diagnose(path: Path, message: str) -> None:
    """诊断文件不可写时退回执行器的 stderr，不影响结束通知。"""
    try:
        with path.open("ab") as destination:
            destination.write((message + "\n").encode("utf-8"))
    except OSError:
        print(message, file=sys.stderr)


def _scrub_stderr(path: Path, token: str | None) -> None:
    """运行期间 stderr 可能短暂含 token 原文，结束时清掉；token 在运行结束时作废。"""
    if token is not None:
        content = path.read_bytes()
        path.write_bytes(content.replace(token.encode("utf-8"), b"<RA_MCP_TOKEN>"))


def _notify(event: ExecEvent, callback, diagnostic: Path) -> None:
    if callback is not None:
        try:
            callback(event)
        except Exception:
            _diagnose(diagnostic, "事件回调失败：请检查 on_event；运行将继续并记录结果")


def _emit(event: ExecEvent, destination, callback, diagnostic) -> None:
    destination.write(json.dumps(event.to_dict(), ensure_ascii=False) + "\n")
    destination.flush()
    _notify(event, callback, diagnostic)


def _kill_tree(process: subprocess.Popen) -> None:
    """新会话的组号就是 pid；组长退出后也用同一组号杀掉残留子进程。"""
    if os.name == "nt":
        subprocess.call(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class Executor:
    """启动和取消执行者运行；运行记录和结果落进状态库的 executor_runs。"""

    def __init__(self, state_db, runs_dir, *, mcp_url=None, codex_bin="codex", effort="medium"):
        self.state_db = Path(state_db).resolve()
        self.runs_dir = Path(runs_dir).resolve()
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        connect_router_state(self.state_db).close()
        self.mcp_url = mcp_url
        self.codex_bin = codex_bin
        self.effort = effort
        self._processes = {}
        self._lock = threading.Lock()
        self._version_checked = False
        self._agent_version = None

    def _environment(self, agent, token) -> dict:
        env = {name: os.environ[name] for name in ENV_ALLOWLIST if name in os.environ}
        if token is not None:
            env["RA_MCP_TOKEN"] = token
        if agent == "fake":
            env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
            if self.mcp_url is not None:
                env["RA_MCP_URL"] = self.mcp_url
        return env

    def _version(self) -> str | None:
        with self._lock:
            if not self._version_checked:
                self._version_checked = True
                try:
                    output = subprocess.check_output([self.codex_bin, "--version"],
                                                     stderr=subprocess.DEVNULL, timeout=5,
                                                     env=self._environment("codex", None))
                    parts = output.decode("utf-8").split()
                    self._agent_version = parts[-1] if parts else None
                except (OSError, subprocess.SubprocessError, UnicodeError):
                    pass
            return self._agent_version

    def start(self, agent, task, workdir, policy, *, ticket_id=None, step_id=None, on_event=None) -> str:
        check_policy(policy)
        _enum(agent, "agent", EXECUTOR_AGENTS)
        _string(task, "task")
        workdir = Path(workdir).resolve(strict=True)
        if not workdir.is_dir():
            raise ValueError("workdir 必须是已存在的目录：请先创建工作目录")
        before = _snapshot(workdir, self.runs_dir)
        run_id = uuid.uuid4().hex
        token = secrets.token_hex(32) if self.mcp_url is not None else None
        events_path = self.runs_dir / f"{run_id}.events.jsonl"
        record = ExecutorRun(run_id, agent, str(workdir), policy, now_ts(), ticket_id=ticket_id,
                             step_id=step_id, agent_version=self._version() if agent == "codex" else None,
                             token_hash=sha256(token.encode("utf-8")).hexdigest() if token else None,
                             events_path=str(events_path))
        command = codex_command(workdir, policy, mcp_url=self.mcp_url, effort=self.effort,
                                codex_bin=self.codex_bin) if agent == "codex" else [sys.executable, "-m", "executors.fake_agent"]
        with closing(open_router_state(self.state_db)) as conn:
            insert_run(conn, record)
        process = None
        diagnostic = None
        try:
            diagnostic = (self.runs_dir / f"{run_id}.stderr").open("ab", buffering=0)
            options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=diagnostic,
                                       cwd=workdir, env=self._environment(agent, token), **options)
            with closing(open_router_state(self.state_db)) as conn:
                set_run_pid(conn, run_id, process.pid)
            active = _RunningProcess(process, token)
            with self._lock:
                self._processes[run_id] = active
            threading.Thread(target=self._read_output,
                             args=(run_id, active, workdir, before, on_event, diagnostic), daemon=True).start()
        except Exception:
            if process is not None:
                _kill_tree(process)
                process.wait()
                process.stdin.close()
                process.stdout.close()
            if diagnostic is not None:
                diagnostic.close()
                try:
                    _scrub_stderr(self.runs_dir / f"{run_id}.stderr", token)
                except OSError:
                    _diagnose(self.runs_dir / f"{run_id}.stderr", "运行错误输出脱敏失败：请检查日志文件权限")
            with self._lock:
                self._processes.pop(run_id, None)
            with closing(open_router_state(self.state_db)) as conn:
                finish_run(conn, run_id, "infra_error")
            raise
        try:
            with process.stdin as standard_input:
                standard_input.write(task.encode("utf-8"))
        except BrokenPipeError:
            # 早退也由已经启动的读线程读取错误事件并按真实退出码收尾。
            pass
        return run_id

    def _read_output(self, run_id, active, workdir, before, callback, diagnostic) -> None:
        """结束总会通知；写库失败留下 running，由路由器重启时记为 interrupted。"""
        stream = CodexStream(run_id)
        process = active.process
        stderr_path = self.runs_dir / f"{run_id}.stderr"
        events_path = self.runs_dir / f"{run_id}.events.jsonl"
        exit_code = None
        output_failed = False
        artifacts = []
        persisted = False
        try:
            try:
                with diagnostic, process.stdout, (self.runs_dir / f"{run_id}.raw.jsonl").open("ab") as raw:
                    with events_path.open("a", encoding="utf-8", newline="\n") as events:
                        for line in process.stdout:
                            if active.token is not None:
                                line = line.replace(active.token.encode("utf-8"), b"<RA_MCP_TOKEN>")
                            raw.write(line)
                            raw.flush()
                            for event in stream.feed(line.decode("utf-8", errors="replace")):
                                _emit(event, events, callback, stderr_path)
                exit_code = process.wait()
                after = _snapshot(workdir, self.runs_dir)
                artifacts = sorted(path for path, stamp in after.items() if before.get(path) != stamp)
            except Exception:
                output_failed = True
                _diagnose(stderr_path, "执行者输出读取或产物检查失败：请检查运行日志和工作目录")
                try:
                    _kill_tree(process)
                    exit_code = process.wait()
                except Exception:
                    _diagnose(stderr_path, "执行者进程收尾失败：请检查进程状态")
            with active.lock:
                reason = stop_reason(stream, exit_code, active.cancelled)
                if output_failed and not active.cancelled:
                    reason = "infra_error"
            try:
                _scrub_stderr(stderr_path, active.token)
            except OSError:
                _diagnose(stderr_path, "运行错误输出脱敏失败：请检查日志文件权限")
            try:
                with closing(open_router_state(self.state_db)) as conn:
                    finish_run(conn, run_id, reason, exit_code=exit_code,
                               usage=None if reason == "cancelled" else stream.usage,
                               last_message=stream.last_message, artifacts=artifacts, session_id=stream.session_id)
                persisted = True
            except Exception:
                _diagnose(stderr_path, "运行结果写库失败：将发送未持久化的结束通知，重启后由路由器恢复记录")
                try:
                    with closing(open_router_state(self.state_db)) as conn:
                        revoke_token(conn, run_id)
                except Exception:
                    _diagnose(stderr_path, "运行凭证作废失败：请检查状态库，重启后由路由器恢复记录")
            end = stream.event("end", {"stop_reason": reason, "exit_code": exit_code, "persisted": persisted})
            try:
                with events_path.open("a", encoding="utf-8", newline="\n") as events:
                    _emit(end, events, callback, stderr_path)
            except Exception:
                _diagnose(stderr_path, "结束事件日志写入失败：仍向调用方发送结束通知")
                _notify(end, callback, stderr_path)
        finally:
            with self._lock:
                self._processes.pop(run_id, None)

    def cancel(self, run_id) -> bool:
        with self._lock:
            active = self._processes.get(run_id)
        if active is None:
            return False
        with active.lock:
            if active.process.poll() is not None or active.cancelled:
                return False
            active.cancelled = True
        _kill_tree(active.process)
        return True

    def result(self, run_id) -> ExecutorRun | None:
        with closing(open_router_state(self.state_db)) as conn:
            return get_run(conn, run_id)
