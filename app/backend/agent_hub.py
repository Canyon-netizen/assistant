"""本地 CLI Agent 后台任务、工作区交接和用量接口。"""
from __future__ import annotations

import json
import logging
import os
import subprocess
from contextlib import suppress
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, RLock, Thread
from time import monotonic
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from app.backend.cli_agents_api import RunAgentTaskRequest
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


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _excerpt(value: str, max_bytes: int = _OUTPUT_LIMIT) -> str:
    return value.encode("utf-8", errors="replace")[:max_bytes].decode("utf-8", errors="ignore")


def _collect_git_receipt(workdir: str) -> dict:
    empty = {"is_git_repo": False, "branch": "", "changed_files": [], "diff_stat": ""}
    deadline = monotonic() + _GIT_RECEIPT_TIMEOUT
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    env.update(
        GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0", GIT_ATTR_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
    )
    command = [
        "git", "-C", workdir, "--no-pager", "-c", f"core.hooksPath={os.devnull}",
        "-c", "core.fsmonitor=false", "-c", "diff.external=", "-c", "core.quotepath=false",
    ]

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        cmd = [*command, *args]
        if monotonic() >= deadline:
            raise subprocess.TimeoutExpired(cmd, _GIT_RECEIPT_TIMEOUT)
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, start_new_session=(os.name != "nt"),
        )
        try:
            output, _ = proc.communicate(timeout=max(0, deadline - monotonic()))
            return subprocess.CompletedProcess(cmd, proc.returncode, output.decode("utf-8", errors="replace"))
        except subprocess.TimeoutExpired:
            try:
                _kill_process_group(proc, grace_period=0)
            finally:
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.2)
            raise
        finally:
            if proc.stdout is not None:
                proc.stdout.close()

    # 即使只输出路径，Git 也可能为时间戳相同的文件读取内容。禁用仓库配置的转换器。
    raw_options = ("--raw", "-z", "--no-renames", "--no-ext-diff", "--no-textconv")
    try:
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD")
        if branch.returncode not in (0, 1):
            return empty
        filters = git("config", "--includes", "--null", "--name-only", "--get-regexp",
                      r"^filter\..*\.(clean|smudge|process|required)$")
        if filters.returncode not in (0, 1):
            return empty
        for key in dict.fromkeys(filters.stdout.split("\0")):
            if key:
                command.extend(("-c", key + ("=false" if key.endswith(".required") else "=")))
        unstaged = git("diff-files", *raw_options, "--ignore-submodules=all", "--")
        staged = git("diff", "--cached", *raw_options, "--ignore-submodules=none", "--")
        untracked = git("ls-files", "-z", "--others", "--exclude-standard", "--directory", "--no-empty-directory", "--")
    except (OSError, subprocess.SubprocessError):
        return empty
    if any(result.returncode for result in (unstaged, staged, untracked)):
        return empty

    changes = {}
    for result in (staged, unstaged):
        fields = iter(result.stdout.rstrip("\0").split("\0"))
        for header, path in zip(fields, fields):
            changes[path] = header.rsplit(" ", 1)[-1]
    filenames = dict.fromkeys(changes)
    filenames.update(dict.fromkeys(filter(None, untracked.stdout.split("\0"))))
    changed_files = []
    bytes_left = _OUTPUT_LIMIT
    for filename in filenames:
        bytes_left -= len(filename.encode("utf-8")) + 1
        if bytes_left < 0:
            break
        changed_files.append(filename)
    return {
        "is_git_repo": True,
        "branch": branch.stdout.rstrip("\n") if branch.returncode == 0 else "HEAD",
        "changed_files": changed_files,
        "diff_stat": _excerpt("\n".join(f"{changes[path]}\t{path}" for path in changed_files if path in changes)),
    }


class _AgentJobManager:
    """管理任务快照。后台线程退出后才释放并发席位。"""

    MAX_ACTIVE_JOBS = MAX_ACTIVE_JOBS

    def __init__(self):
        self._path = paths.data_root() / "agent_hub_jobs.json"
        self._lock = RLock()
        self._cancel_events: dict[str, Event] = {}
        self._jobs: dict[str, dict] = {}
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
            path = Path(body.workdir).expanduser().resolve() if body.workdir is not None else Path.cwd()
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
        with self._lock:
            if len(self._cancel_events) >= self.MAX_ACTIVE_JOBS:
                raise HTTPException(429, "后台 Agent 任务已满，请等待现有任务结束")
            self._jobs[key] = job
            self._cancel_events[key] = cancel_event
            try:
                Thread(target=self._run, args=(job, prompt or task, cancel_event), daemon=True).start()
            except RuntimeError as exc:
                del self._jobs[key]
                del self._cancel_events[key]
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
            return deepcopy(job)

    def _run(self, job: dict, prompt: str, cancel_event: Event) -> None:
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
                )
                # 当前进程已退出。释放席位后在同一把锁内交接，避免被其他请求抢占。
                if status == "failed" and job.get("auto_relay") and job.get("relay_depth", 0) < 2:
                    try:
                        self._auto_relay(job)
                    except Exception:
                        job["relay_status"] = "dispatch_failed"
                        _LOG.warning("自动 Agent 接力任务启动失败")
                if not job.get("relayed_to_job_id"):
                    self._save()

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

    @app.post(_JOBS)
    def create_job(body: _JobRequest) -> dict:
        return {"status": "ok", "job": jobs.start(body)}

    @app.get(_JOBS)
    def list_jobs(project_id: str = "", limit: int = Query(20, ge=1, le=_MAX_HISTORY)) -> dict:
        return jobs.list(project_id, limit)

    @app.get(_JOBS + "/{job_id}")
    def get_job(job_id: str) -> dict:
        return {"status": "ok", "job": jobs.get(job_id)}

    @app.post(_JOBS + "/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict:
        return {"status": "ok", "job": jobs.cancel(job_id)}

    @app.post(_JOBS + "/{job_id}/handoff")
    def handoff_job(job_id: str, body: _HandoffRequest) -> dict:
        return {"status": "ok", "job": jobs.handoff(job_id, body)}

    @app.get("/api/analytics/usage")
    def get_usage(days: int = 30, project_id: str = "", recent_limit: int = 20) -> dict:
        return usage_analytics.query_usage_summary(days=days, project_id=project_id, recent_limit=recent_limit)

    @app.post("/api/analytics/usage/clear")
    def clear_usage() -> dict:
        return usage_analytics.clear_usage()
