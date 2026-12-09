"""本机自定义定时任务、执行记录与白名单动作。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime, time, timedelta, timezone
from time import perf_counter
from typing import Literal
from uuid import uuid4

from core import quota_command_center as center
from core.file_io import atomic_json_write
from core.quota.schedule import (
    DEFAULT_NIGHTLY_WINDOW,
    format_nightly_window,
    is_in_hour_window,
    validate_nightly_window,
)
from core.quota_command_center import _data_dir, _file_lock, _now, _timestamp as _ts

SCHEDULE_KINDS = ("daily", "weekly", "interval", "minimax_window")
ACTION_KINDS = (
    "nightly_paper_ingest", "sync_knowledge_and_audit", "generate_report",
    "enqueue_quota_task", "scan_blogs", "broadcast_reminder", "daily_work_briefing",
    "harvest_provider_quota", "project_task_reminders",
)
WEEKDAY_NAMES = ("一", "二", "三", "四", "五", "六", "日")
ACTION_CATALOG = [
    dict(id="nightly_paper_ingest", label="拉取新论文入库",
         description="从 arXiv 按活跃课题检索并下载新论文全文入库",
         default_params=dict(max_new_papers=24, force=True)),
    dict(id="sync_knowledge_and_audit", label="同步知识库并聚合代码审计",
         description="增量同步配额知识索引并重新生成可行动代码审计报告",
         default_params=dict(top=100)),
    dict(id="generate_report", label="生成科研日报 / 周报",
         description="自动汇总近期论文与研究活动并生成日报或周报",
         default_params=dict(report_kind="daily")),
    dict(id="enqueue_quota_task", label="自动入队配额任务",
         description="到点向配额指挥中心队列新增一条任务（支持防重复入队）",
         default_params=dict(task_title="", task_description="", tier="main",
                             assigned_pool="auto", priority="P1", project_id="",
                             budget_tokens=None, skip_if_open_duplicate=True)),
    dict(id="scan_blogs", label="刷新订阅技术博客",
         description="扫描已启用的技术博客源并更新新文章",
         default_params=dict(min_interval_hours=6)),
    dict(id="daily_work_briefing", label="AI 每日工作简报与今日待办",
         description="由当前模型汇总课题进展、待办提醒、近期对话与必读文献，生成今日重点任务并推送至飞书",
         default_params=dict(focus_prompt="", push_im=True, channels=[], max_tasks=3)),
    dict(id="broadcast_reminder", label="发送定时研究提醒",
         description="记录并通过本机通知通道推送一条定时研究提醒",
         default_params=dict(title="", message="")),
    dict(id="project_task_reminders", label="发送课题到期提醒",
         description="通过已配置的 IM 通道发送活跃课题的到期任务，同一提醒阶段只提交一次",
         default_params=dict(max_reminders=20)),
    dict(id="harvest_provider_quota", label="高缓存配额自治推进",
         description="按项目优先推进、无项目自动发散探索的策略高缓存消耗指定 API 提供商额度",
         default_params=dict(profile_id="minimax_code", work_mode="auto", max_units=16, allow_explore=True)),
]
_ACTION_DEFAULTS = {action["id"]: action["default_params"] for action in ACTION_CATALOG}
_ACTION_LABELS = {action["id"]: action["label"] for action in ACTION_CATALOG}


def _preset(preset_id, label, name, schedule_kind, time_of_day, action_kind, action_params, *, weekdays=None):
    return dict(id=preset_id, label=label, name=name, schedule_kind=schedule_kind,
                time_of_day=time_of_day, weekdays=weekdays or [], interval_minutes=300,
                window_hours=DEFAULT_NIGHTLY_WINDOW, action_kind=action_kind, action_params=action_params, notes="")


SCHEDULE_PRESETS = [
    _preset("morning_briefing", "每日 09:00 推送 AI 工作简报与今日待办", "每日工作简报", "daily", "09:00",
            "daily_work_briefing", dict(focus_prompt="", push_im=True, channels=[], max_tasks=3)),
    _preset("daily_report", "每日 08:30 生成科研日报", "每日科研日报", "daily", "08:30",
            "generate_report", dict(report_kind="daily")),
    _preset("nightly_papers", "每晚 20:00 拉取新论文", "每晚拉取新论文", "daily", "20:00",
            "nightly_paper_ingest", dict(max_new_papers=24, force=True)),
    _preset("weekly_audit_sync", "每周五 21:00 同步知识库与审计报告", "每周同步知识库与审计报告", "weekly", "21:00",
            "sync_knowledge_and_audit", dict(top=100), weekdays=[4]),
    _preset("weekly_report", "每周日 20:00 生成科研周报", "每周科研周报", "weekly", "20:00",
            "generate_report", dict(report_kind="weekly"), weekdays=[6]),
    _preset("quota_harvest_rolling", "每 5 小时高缓存推进课题 / 发散探索（MiniMax）",
            "MiniMax 5h 高缓存自治推进", "interval", "00:00", "harvest_provider_quota",
            dict(profile_id="minimax_code", work_mode="auto", max_units=16, allow_explore=True)),
]
_STATE_FILE = "scheduled_tasks.json"
_SCHEDULE_FIELDS = ("schedule_kind", "time_of_day", "weekdays", "interval_minutes", "window_hours")
_JOB_FIELDS = (*_SCHEDULE_FIELDS, "name", "enabled", "action_kind", "action_params", "notes")
_RUNNING_LOCK = threading.Lock()
_RUNNING_JOBS: set[str] = set()


def validate_time_of_day(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValueError("time_of_day 须为有效的 HH:MM 时间")
    return value.zfill(5)


def validate_weekdays(values: list[int]) -> list[int]:
    if not isinstance(values, list) or not values or any(type(day) is not int or not 0 <= day <= 6
                                                       for day in values):
        raise ValueError("weekdays 须为非空的 0 至 6 整数列表")
    return sorted(set(values))


def _integer(value, field, minimum, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f"{field} 须为符合范围的整数")
    return value


def validate_interval_minutes(value: int) -> int:
    return _integer(value, "interval_minutes", 15, 10080)


def validate_window_hours(value: str) -> str:
    return validate_nightly_window(value)


def _boolean(value, field):
    if type(value) is not bool:
        raise ValueError(f"{field} 须为布尔值")
    return value


def _string(value, field, maximum=None, *, required=False):
    if (not isinstance(value, str) or (maximum is not None and len(value) > maximum)
            or (required and not value.strip())):
        raise ValueError(f"{field} 须为符合要求的文本")
    return value


def _choice(value, field, options):
    if not isinstance(value, str) or value not in options:
        raise ValueError(f"{field} 不在允许的选项中")
    return value


def validate_action_params(action_kind: str, params: dict | None) -> dict:
    _choice(action_kind, "action_kind", ACTION_KINDS)
    defaults = _ACTION_DEFAULTS[action_kind]
    if params is not None and (not isinstance(params, dict) or params.keys() - defaults.keys()):
        raise ValueError("action_params 含有未知参数或格式无效")
    values = {**defaults, **(params or {})}
    if action_kind == "nightly_paper_ingest":
        _integer(values["max_new_papers"], "max_new_papers", 1, 60)
        _boolean(values["force"], "force")
    elif action_kind == "sync_knowledge_and_audit":
        _integer(values["top"], "top", 1, 500)
    elif action_kind == "generate_report":
        _choice(values["report_kind"], "report_kind", ("daily", "weekly"))
    elif action_kind == "enqueue_quota_task":
        _string(values["task_title"], "task_title", 200, required=True)
        _string(values["task_description"], "task_description", 4000)
        _choice(values["tier"], "tier", ("main", "explore"))
        _choice(values["assigned_pool"], "assigned_pool", ("auto", *center.POOL_IDS))
        _choice(values["priority"], "priority", ("P0", "P1", "P2"))
        _string(values["project_id"], "project_id")
        if values["budget_tokens"] is not None:
            _integer(values["budget_tokens"], "budget_tokens", 1)
        _boolean(values["skip_if_open_duplicate"], "skip_if_open_duplicate")
    elif action_kind == "scan_blogs":
        hours = values["min_interval_hours"]
        if type(hours) not in (int, float) or not 0.5 <= hours <= 168:
            raise ValueError("min_interval_hours 须为 0.5 至 168 之间的数字")
        values["min_interval_hours"] = float(hours)
    elif action_kind == "broadcast_reminder":
        _string(values["title"], "title", 200)
        _string(values["message"], "message", 1000, required=True)
    elif action_kind == "daily_work_briefing":
        _string(values["focus_prompt"], "focus_prompt", 500)
        _boolean(values["push_im"], "push_im")
        _integer(values["max_tasks"], "max_tasks", 1, 5)
        channels = values["channels"]
        if not isinstance(channels, list) or len(channels) > 4:
            raise ValueError("channels 须为最多 4 项的频道列表")
        for channel in channels:
            _choice(channel, "channels", ("feishu", "telegram"))
        values["channels"] = list(dict.fromkeys(channels))
    elif action_kind == "project_task_reminders":
        _integer(values["max_reminders"], "max_reminders", 1, 50)
    elif action_kind == "harvest_provider_quota":
        _string(values["profile_id"], "profile_id", 48, required=True)
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", values["profile_id"]):
            raise ValueError("非法 profile_id")
        _choice(values["work_mode"], "work_mode", ("auto", "project_only", "explore_only", "new_problem_first"))
        _integer(values["max_units"], "max_units", 1, 200)
        _boolean(values["allow_explore"], "allow_explore")
    return values


def compute_next_run(job: dict, *, now: datetime | None = None) -> datetime | None:
    kind = job.get("schedule_kind")
    if not job.get("enabled") or kind == "minimax_window":
        return None
    anchors = (_ts(job.get(field)) for field in ("last_run_at", "schedule_anchor_at", "created_at"))
    anchor = max((stamp for stamp in anchors if stamp is not None), default=None)
    if anchor is None:
        return None
    if kind == "interval":
        return anchor + timedelta(minutes=job["interval_minutes"])
    if kind not in ("daily", "weekly"):
        return None

    local_date = anchor.astimezone().date()
    clock = time.fromisoformat(job["time_of_day"])
    for offset in range(8 if kind == "weekly" else 2):
        day = local_date + timedelta(days=offset)
        if kind == "weekly" and day.weekday() not in job["weekdays"]:
            continue
        wall_time = datetime.combine(day, clock)
        candidate = datetime.fromtimestamp(wall_time.timestamp(), timezone.utc).astimezone()
        if candidate > anchor:
            return candidate
    return None


def is_job_due(job: dict, *, now: datetime | None = None, minimax_live: dict | None = None) -> bool:
    if not job.get("enabled"):
        return False
    if job["schedule_kind"] != "minimax_window":
        nxt = compute_next_run(job, now=now)
        return nxt is not None and (now or _now()).astimezone() >= nxt

    live = minimax_live if minimax_live is not None else center.probe_minimax_live()
    window_id = live.get("window_id")
    if type(window_id) is not int or window_id == job.get("last_window_id"):
        return False
    started = _ts(live.get("window_started_at"))
    if started is None:
        return False
    return is_in_hour_window(job["window_hours"], now=started)


def format_schedule_summary(job: dict) -> str:
    kind = job["schedule_kind"]
    if kind == "daily":
        return f"每天 {job['time_of_day']}"
    if kind == "weekly":
        days = "、".join(WEEKDAY_NAMES[day] for day in job["weekdays"])
        return f"每周{days} {job['time_of_day']}"
    if kind == "interval":
        minutes = job["interval_minutes"]
        return f"每 {minutes} 分钟" if minutes % 60 else f"每 {minutes // 60} 小时"
    window = format_nightly_window(job["window_hours"], True)
    return f"MiniMax 5h 窗口（{window}）"


def job_view(job: dict, *, now: datetime | None = None) -> dict:
    nxt = compute_next_run(job, now=now)
    return dict(job, next_run_at=nxt.isoformat() if nxt is not None else None,
                schedule_summary=format_schedule_summary(job), action_label=_ACTION_LABELS[job["action_kind"]])


def _read_state(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return dict(jobs=[], runs=[])


@contextmanager
def _edit_state(data_dir):
    path = _data_dir(data_dir) / _STATE_FILE
    with _file_lock(path.with_suffix(".lock")):
        state = _read_state(path)
        yield state
        atomic_json_write(path, state)


def _find_job(state, job_id):
    for job in state["jobs"]:
        if job["id"] == job_id:
            return job
    raise KeyError(job_id)


def _normalize_job(fields):
    _string(fields["name"], "name", required=True)
    _string(fields["notes"], "notes")
    _boolean(fields["enabled"], "enabled")
    kind = _choice(fields["schedule_kind"], "schedule_kind", SCHEDULE_KINDS)
    fields["time_of_day"] = validate_time_of_day(fields["time_of_day"])
    days = fields["weekdays"]
    fields["weekdays"] = [] if kind != "weekly" and (days is None or days == []) else validate_weekdays(days)
    fields["interval_minutes"] = validate_interval_minutes(fields["interval_minutes"])
    fields["window_hours"] = validate_window_hours(fields["window_hours"])
    fields["action_params"] = validate_action_params(fields["action_kind"], fields["action_params"])
    return fields


def list_state(data_dir=None, *, now=None) -> dict:
    state = _read_state(_data_dir(data_dir) / _STATE_FILE)
    return dict(jobs=[job_view(job, now=now) for job in state["jobs"]],
                runs=state["runs"][:50], action_catalog=deepcopy(ACTION_CATALOG),
                presets=deepcopy(SCHEDULE_PRESETS))


def create_job(data_dir=None, *, name, schedule_kind, action_kind, enabled=True, time_of_day="20:00",
               weekdays=None, interval_minutes=300, window_hours=DEFAULT_NIGHTLY_WINDOW, action_params=None, notes="") -> dict:
    job = _normalize_job(dict(name=name, schedule_kind=schedule_kind, action_kind=action_kind,
                              enabled=enabled, time_of_day=time_of_day, weekdays=weekdays,
                              interval_minutes=interval_minutes, window_hours=window_hours,
                              action_params=action_params, notes=notes))
    with _edit_state(data_dir) as state:
        stamp = _now().isoformat()
        job.update(id="sj_" + uuid4().hex, created_at=stamp, updated_at=stamp,
                   schedule_anchor_at=stamp, last_run_at=None, last_status=None,
                   last_summary="", last_window_id=None, run_count=0)
        state["jobs"].append(job)
    return job_view(job)


def update_job(data_dir=None, job_id: str = "", **fields) -> dict:
    with _edit_state(data_dir) as state:
        job = _find_job(state, job_id)
        if fields.keys() - set(_JOB_FIELDS):
            raise ValueError("含有未知的定时任务字段")
        if fields.get("action_kind", job["action_kind"]) != job["action_kind"]:
            fields.setdefault("action_params", None)
        updated = _normalize_job({**job, **fields})
        stamp = _now().isoformat()
        if (any(updated[key] != job[key] for key in _SCHEDULE_FIELDS)
                or (updated["enabled"] and not job["enabled"])):
            updated["schedule_anchor_at"] = stamp
        job.update(updated, updated_at=stamp)
    return job_view(job)


def delete_job(data_dir=None, job_id: str = "") -> str:
    with _edit_state(data_dir) as state:
        state["jobs"].remove(_find_job(state, job_id))
    return job_id


def _sync_knowledge_and_audit(top, data_dir):
    from core import quota_knowledge
    from scripts.quota import aggregate_quota_audit

    root = _data_dir(data_dir)
    db = root / "quota_knowledge.db"
    local_quota = root / "minimax_quota_daemon"
    quota_dir = None
    if data_dir is not None and not os.environ.get("RA_QUOTA_WORK_DIR") and local_quota.is_dir():
        quota_dir = local_quota
    synced = quota_knowledge.sync_knowledge_index(quota_dir=quota_dir, db_path=db)
    if synced["status"] == "unavailable":
        return "unavailable", "配额知识库暂不可用"
    if synced["status"] != "ok":
        return "error", "配额知识索引同步失败"
    args = ["--skip-sync", "--top", str(top), "--quota-dir", synced["work_dir"], "--db-path", str(db)]
    if data_dir is not None:
        args.extend(["--out-dir", str(root)])
    try:
        exit_code = aggregate_quota_audit.main(args)
    except SystemExit as exc:
        # CLI 的参数和 I/O 错误使用 SystemExit 退出。
        exit_code = exc.code
    if exit_code != 0:
        return "error", "代码审计报告生成失败"
    return "ok", "知识库已同步，代码审计报告已生成"


def _enqueue_quota_task(params, data_dir):
    title, project_id = params["task_title"], params["project_id"]
    with center.edit_state(data_dir) as state:
        if params["skip_if_open_duplicate"] and any(
            task["status"] in ("queued", "running", "review")
            and (task["title"], task["project_id"]) == (title, project_id)
            for task in state["tasks"]
        ):
            return "skipped", "已有同名未完成任务，跳过重复入队"
        center.add_task(state, title=title, description=params["task_description"],
                        tier=params["tier"], assigned_pool=params["assigned_pool"],
                        priority=params["priority"], project_id=project_id,
                        budget_tokens=params["budget_tokens"], source="manual")
    return "ok", "配额任务已入队"


_IM_PUSH_LOCK = threading.Lock()
_IM_PUSH_HANDLER = None


def set_im_push_handler(handler) -> None:
    with _IM_PUSH_LOCK:
        global _IM_PUSH_HANDLER
        _IM_PUSH_HANDLER = handler


def get_im_push_handler():
    with _IM_PUSH_LOCK:
        return _IM_PUSH_HANDLER


def im_push_readiness(data_dir=None) -> dict:
    try:
        from app.backend.im_bot_gateway import IMBotGateway, IMConnectorManager
        gateway = IMBotGateway()
        if data_dir is not None:
            gateway.config_path = _data_dir(data_dir) / "im_bot_config.json"
        channels = IMConnectorManager(gateway).ready_push_channels(require_gpu_flag=False)
        return dict(ready=bool(channels), channels=channels,
                    detail="IM 推送已就绪" if channels else "尚无已启用且配置接收人的 IM 频道")
    except Exception:
        return dict(ready=False, channels=[], detail="IM 推送状态暂不可读")


def _push_to_im(title: str, body: str, *, channels=None, severity="info",
                research_markdown=False, max_chars=750, feishu_extra_elements=None, data_dir=None) -> dict:
    try:
        from core.async_stream import supported_kwargs
        handler = get_im_push_handler()
        root = _data_dir(data_dir)
        if data_dir is not None and handler is not None:
            gw = getattr(getattr(handler, "__self__", None), "gateway", None)
            cfg_path = getattr(gw, "config_path", None)
            if cfg_path is not None and cfg_path.resolve() != (root / "im_bot_config.json").resolve():
                handler = None
        if handler is None:
            cfg = root / "im_bot_config.json"
            if data_dir is not None and not cfg.exists():
                return dict(status="failed", sent=0, failed=0, detail="当前数据目录尚未配置 IM 频道")
            from app.backend.im_bot_gateway import IMBotGateway, IMConnectorManager
            gw = IMBotGateway()
            if data_dir is not None:
                gw.config_path = cfg
            handler = IMConnectorManager(gw).push_alert
        options = dict(channels=channels or None, severity=severity, require_gpu_flag=False,
                       research_markdown=research_markdown, max_chars=max_chars)
        if feishu_extra_elements is not None:
            options["feishu_extra_elements"] = feishu_extra_elements
        return handler(title, body, **supported_kwargs(handler, options))
    except Exception:
        return dict(status="failed", sent=0, failed=1, detail="IM 推送失败")


def _collect_briefing_context(data_dir) -> dict:
    root = _data_dir(data_dir)
    ctx = dict(projects=[], tasks={key: [] for key in ("overdue", "upcoming", "in_progress", "pending")},
               sessions=[], papers=[], memory=[])
    try:
        if (root / "research_projects.db").exists():
            from app.backend.research_projects import ProjectStore
            # ProjectStore 默认连接会迁移结构；采集只读连接复用其列表过滤。
            store = ProjectStore(root / "research_projects.db")
            @contextmanager
            def read_connection():
                conn = sqlite3.connect(store.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
                conn.row_factory = sqlite3.Row
                try:
                    yield conn
                finally:
                    conn.close()
            store.connection = read_connection
            ctx["projects"] = [dict(title=p["title"], stage=p["stage"],
                                    objective=p["objective"][:180], updated_at=p["updated_at"])
                               for p in store.list(include_archived=False)[:6]]
    except Exception:
        pass
    try:
        if (root / "tasks.db").exists():
            from app.backend.tasks import TaskStore
            tasks = TaskStore(root / "tasks.db", read_only=True).list()
            for task in tasks:
                if task.get("task_status", task["status"]) == "completed":
                    continue
                group = task.get("notification_stage") or task["status"]
                if group in ctx["tasks"]:
                    ctx["tasks"][group].append(dict(title=task["title"], status=task["status"],
                        due_at=datetime.fromtimestamp(task["due_at"]).astimezone().strftime("%Y-%m-%d %H:%M")))
            remaining = 12
            for group in ctx["tasks"]:
                ctx["tasks"][group] = ctx["tasks"][group][:min(4, remaining)]
                remaining -= len(ctx["tasks"][group])
    except Exception:
        pass
    try:
        paths = sorted((root / "sessions").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]
        for path in paths:
            try:
                session = json.loads(path.read_text(encoding="utf-8"))
                snippets = [dict(role=m["role"], content=" ".join(str(m.get("content", "")).split())[:180])
                            for m in session.get("messages", []) if m.get("role") in ("user", "assistant")][-4:]
                ctx["sessions"].append(dict(title=session.get("title", ""), messages=snippets))
            except Exception:
                pass
    except Exception:
        pass
    try:
        papers = json.loads((root / "daily_papers.json").read_text(encoding="utf-8")).get("papers", [])
        for paper in papers:
            analysis = paper.get("analysis") or {}
            if (paper.get("tier") == "deep"
                    or paper.get("reading_depth", paper.get("depth")) == "deep"
                    or analysis.get("relevance") in ("high", "高", "高相关", "高度相关", "deep")
                    or paper.get("relevance") in ("high", "高", "高相关", "高度相关")):
                ctx["papers"].append(dict(title=paper["title"], note=analysis.get("why") or analysis.get("note", "")))
            if len(ctx["papers"]) == 3:
                break
    except Exception:
        pass
    try:
        facts = json.loads((root / "personal_memory.json").read_text(encoding="utf-8")).get("facts", {})
        ctx["memory"] = [f"{key}: {str(value)[:120]}" for key, value in list(facts.items())[:8]]
    except Exception:
        pass
    return ctx


def _format_local_briefing_fallback(ctx: dict, *, max_tasks: int, focus_prompt: str, today_str: str, fallback_reason: str = "", data_dir=None) -> str:
    from core.briefing_format import format_fixed_local_briefing
    return format_fixed_local_briefing(ctx, max_tasks=max_tasks, focus_prompt=focus_prompt,
                                       today_str=today_str, default_due_time=ctx.get("default_due_time", "18:00"), fallback_reason=fallback_reason, data_dir=data_dir)


class _BriefingResult(tuple):
    """保持 `(text, mode, fallback_reason)` 三元组解包，同时携带实际执行模型元信息。"""

    def __new__(cls, text: str, mode: str, *, fallback_reason: str = "", meta: dict | None = None):
        reason = str(fallback_reason or "")
        obj = super().__new__(cls, (text, mode, reason))
        obj.fallback_reason = reason
        obj.meta = dict(meta or {})
        return obj


_PROVIDER_LABELS = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "ollama": "Ollama",
    "llama_cpp": "llama.cpp",
}


def _provider_display_label(provider: str) -> str:
    key = str(provider or "").strip().lower()
    if not key:
        return ""
    try:
        from core.cli_agents import CLI_AGENT_SPECS
        spec = CLI_AGENT_SPECS.get(key)
        if spec and spec.get("label"):
            return str(spec["label"])
    except Exception:
        pass
    return _PROVIDER_LABELS.get(key, provider.strip())


def _extract_briefing_meta(trace) -> dict:
    attempts = (trace.snapshot().get("attempts") or []) if trace is not None else []
    if not attempts:
        return {}
    chosen = next((a for a in reversed(attempts) if a.get("status") == "complete" and a.get("provider")), None)
    if chosen is None:
        chosen = next((a for a in reversed(attempts) if a.get("provider")), None)
    if not chosen:
        return {}
    provider = str(chosen.get("provider") or "").strip()
    reported = chosen.get("reported_models") or []
    model = str((reported[0] if reported else "") or chosen.get("requested_model") or "").strip()
    primary_provider = str(attempts[0].get("provider") or "").strip()
    relayed = bool(len(attempts) > 1 and provider and primary_provider and provider != primary_provider)
    return {
        "provider": provider,
        "provider_label": _provider_display_label(provider),
        "model": model,
        "relayed": relayed,
        "primary_provider": primary_provider if relayed else "",
        "primary_provider_label": _provider_display_label(primary_provider) if relayed else "",
    }


def _briefing_error_reason(error):
    # 只输出固定分类，不将异常原文（可能含凭证或路径）写入日志或简报。
    message = str(error).casefold()
    if isinstance(error, TimeoutError) or any(word in message for word in ('timeout', 'timed out', '超时')):
        return "模型响应超时"
    if '熔断' in message or 'circuit' in message:
        return "当前模型通道熔断保护中"
    if any(word in message for word in ('未配置', 'not configured', 'unconfigured', 'no model')):
        return "尚未配置可用模型"
    if any(word in message for word in ('额度已用尽', '额度不足', '配额已用尽', 'quota_exhausted', 'quota_exceeded', 'insufficient_quota')):
        return "可用模型额度已用尽"
    if any(word in message for word in ('限流', 'rate_limit', 'too many requests')):
        return "模型服务触发限流"
    if any(word in message for word in ('连接失败', 'connection', 'ssl', 'tls', 'certificate')):
        return "模型网络连接失败"
    return "模型暂不可用"


def _generate_briefing_with_llm(ctx: dict, *, max_tasks: int, focus_prompt: str,
                                today_str: str, timeout_s: float = 75.0, data_dir=None) -> tuple[str, str, str]:
    from core.async_stream import StreamControl, supported_kwargs
    from core.generation_provenance import GenerationTrace
    control = StreamControl()
    trace = GenerationTrace()
    done = threading.Event()
    result = []
    error_reason = "模型暂不可用"
    from core.briefing_format import build_briefing_system_prompt
    system_prompt = build_briefing_system_prompt(max_tasks=max_tasks,
        default_due_time=ctx.get("default_due_time", "18:00"), for_im_chat=False, data_dir=data_dir)
    user_prompt = f"日期：{today_str}\n用户自定义关注重点：{focus_prompt}\n本地上下文：\n" + json.dumps(ctx, ensure_ascii=False)
    def generate():
        nonlocal error_reason
        try:
            from app.backend.chat import iter_reply_deltas
            chunks = []
            call_kwargs = supported_kwargs(iter_reply_deltas, dict(
                system_prompt=system_prompt, enable_tools=False, thinking="fast",
                stream_control=control, provenance=trace,
            ))
            with closing(iter_reply_deltas([dict(role="user", content=user_prompt)], **call_kwargs)) as stream:
                for event in stream:
                    control.check()
                    chunks.append(event.get("text") or "")
            result.append("".join(chunks).strip())
            if not result[0]:
                logging.getLogger(__name__).warning("简报生成降级：%s", error_reason)
        except Exception as exc:
            error_reason = _briefing_error_reason(exc)
            logging.getLogger(__name__).warning("简报生成降级：%s", error_reason)
        finally:
            done.set()
    try:
        threading.Thread(target=generate, name="daily-briefing-llm", daemon=True).start()
        finished = done.wait(timeout_s)
        if finished and result and result[0]:
            return _BriefingResult(result[0], "llm", meta=_extract_briefing_meta(trace))
        if not finished:
            error_reason = "模型响应超时"
            logging.getLogger(__name__).warning("简报生成降级：%s", error_reason)
    finally:
        control.stop()
    return _BriefingResult(
        _format_local_briefing_fallback(ctx, max_tasks=max_tasks, focus_prompt=focus_prompt, today_str=today_str, fallback_reason=error_reason, data_dir=data_dir),
        "fallback",
        fallback_reason=error_reason,
    )


def _execute_daily_work_briefing(job, params, data_dir) -> dict:
    root = _data_dir(data_dir)
    today_str = _now().astimezone().date().isoformat()
    from app.backend.paper_tasks import TaskSourceError
    from core import daily_todos
    from core.briefing_format import build_feishu_briefing_action_elements
    settings = daily_todos.get_settings(data_dir)
    params = dict(params, focus_prompt=params["focus_prompt"] or settings["custom_focus"])
    ctx = _collect_briefing_context(data_dir)
    ctx["default_due_time"] = settings["default_due_time"]
    options = dict(data_dir=data_dir, max_tasks=params["max_tasks"], focus_prompt=params["focus_prompt"], today_str=today_str)
    fallback_reason = ""
    gen_meta = {}
    try:
        generated = _generate_briefing_with_llm(ctx, **options)
        content, mode = generated[:2]
        if len(generated) >= 3:
            fallback_reason = str(generated[2] or "")
        else:
            fallback_reason = str(getattr(generated, "fallback_reason", "") or "")
        raw_meta = getattr(generated, "meta", None)
        if isinstance(raw_meta, dict):
            gen_meta = raw_meta
    except Exception as exc:
        fallback_reason = _briefing_error_reason(exc)
        logging.getLogger(__name__).warning("简报生成降级：%s", fallback_reason)
        content, mode = _format_local_briefing_fallback(ctx, **options, fallback_reason=fallback_reason), "fallback"
    try:
        project_section = daily_todos.project_task_briefing(data_dir)
    except (OSError, ValueError, sqlite3.Error, TaskSourceError):
        project_section = "## 课题待办\n\n课题任务暂不可用。"
    if project_section:
        content = "\n\n".join((content.rstrip(), project_section)) + "\n"
    path = root / "briefings" / f"{today_str}_{uuid4().hex[:8]}.md"
    temporary = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        pass
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    pending_recs = []
    try:
        recorded = daily_todos.record_briefing_recommendations(
            today_str, content, mode=mode, file_path=str(path), fallback_reason=fallback_reason,
            source="daily_work_briefing", max_tasks=params["max_tasks"], data_dir=data_dir,
            provider=gen_meta.get("provider", ""), provider_label=gen_meta.get("provider_label", ""),
            model=gen_meta.get("model", ""), relayed=bool(gen_meta.get("relayed", False)),
            primary_provider=gen_meta.get("primary_provider", ""),
            primary_provider_label=gen_meta.get("primary_provider_label", ""),
        )
        pending_recs = recorded["pending_recommendations"]
    except Exception:
        pass
    result = None
    relayed = bool(mode == "llm" and gen_meta.get("relayed") and gen_meta.get("provider_label"))
    mode_label = (f"模型总结 · 已由 {gen_meta['provider_label']} 接力" if relayed
                  else ("模型总结" if mode == "llm" else "本地结构化汇总"))
    summary = f"已生成工作简报并归档（{mode_label}）"
    if mode == "fallback" and fallback_reason:
        summary = f"已生成工作简报并归档（本地汇总：{fallback_reason}）"
    if params["push_im"]:
        extra = build_feishu_briefing_action_elements(pending_recs,
            ask_calendar=settings["ask_feishu_calendar"], calendar_authorized=settings["feishu_calendar_authorized"])
        options = dict(channels=params["channels"] or None, severity="info", research_markdown=True,
                       max_chars=3400, data_dir=data_dir)
        if pending_recs or settings["ask_feishu_calendar"] or settings["feishu_calendar_authorized"]:
            options["feishu_extra_elements"] = extra
        from core.async_stream import supported_kwargs
        result = _push_to_im(f"{job['name']} · {today_str}", content,
                             **supported_kwargs(_push_to_im, options))
        sent = result.get("sent", 0)
        summary = (f"已生成工作简报（{mode_label}）并推送至 IM（{sent} 处）" if sent else
                   f"已生成工作简报（{mode_label}），但 IM 未送达：{str(result.get('detail') or '未配置接收频道或发送失败')[:120]}")
    return dict(status="ok", summary=summary, mode=mode, fallback_reason=fallback_reason,
                provider=gen_meta.get("provider", ""), provider_label=gen_meta.get("provider_label", ""),
                model=gen_meta.get("model", ""), relayed=relayed,
                primary_provider=gen_meta.get("primary_provider", ""),
                date=today_str, markdown=content, file_path=str(path),
                recommendations=pending_recs, push_result=result)


def _run_daily_work_briefing(job, params, data_dir) -> tuple[str, str]:
    result = _execute_daily_work_briefing(job, params, data_dir)
    return result["status"], result["summary"]


def run_briefing_once(*, focus_prompt="", max_tasks=None, push_im=False, channels=None, data_dir=None):
    from core.daily_todos import get_settings, validate_settings_patch
    limit = get_settings(data_dir)["max_recommended_tasks"] if max_tasks is None else max_tasks
    validate_settings_patch(dict(max_recommended_tasks=limit, custom_focus=focus_prompt))
    return _execute_daily_work_briefing(dict(name="每日科研简报"),
        dict(focus_prompt=focus_prompt, max_tasks=limit, push_im=push_im, channels=channels), data_dir)


async def _notify_reminder(title, message):
    try:
        from agents.bridge.channels import BridgeMessage, MessageType
        from app.backend.proactive_scheduler import _get_bridge_hub

        hub = _get_bridge_hub()
        if hub is not None:
            await hub.broadcast(BridgeMessage(id=uuid4().hex, source="scheduled_tasks", target="user",
                                              type=MessageType.NOTIFICATION,
                                              content=message, metadata={"title": title}))
    except Exception:
        # 通知通道不可用时，执行记录仍会保留提醒。
        pass


def _broadcast_reminder(title, message, data_dir=None):
    def push():
        try:
            if get_im_push_handler() is not None:
                _push_to_im(title, message, channels=None, severity="info", data_dir=data_dir)
            elif data_dir is None and im_push_readiness()["ready"]:
                _push_to_im(title, message, channels=None, severity="info")
        except Exception:
            pass

    def notify():
        asyncio.run(_notify_reminder(title, message))

    try:
        threading.Thread(target=notify, name="scheduled-reminder", daemon=True).start()
        threading.Thread(target=push, name="scheduled-reminder-im", daemon=True).start()
    except RuntimeError:
        pass
    return "ok", f"提醒已触发：{message[:120]}"


def _send_project_task_reminders(*, max_reminders, data_dir=None):
    from app.backend.tasks import TaskStore
    from core import daily_todos

    db = _data_dir(data_dir) / "tasks.db"
    if not db.exists():
        return "skipped", "本机暂无课题待办"
    candidates = [task for task in TaskStore(db, read_only=True).list() if task["notification_stage"]]
    refs = daily_todos.project_task_references(candidates, data_dir)
    if refs is None:
        return "skipped", "课题关联暂不可用，待办仍可在桌面查看"
    if not refs:
        return "skipped", "暂无到达提醒窗口的课题任务"

    readiness = im_push_readiness(data_dir)
    if not readiness["ready"]:
        return "skipped", readiness["detail"]

    store = TaskStore(db)
    sent, unconfirmed = 0, 0
    for task in candidates:
        if sent + unconfirmed >= max_reminders:
            break
        projects = refs.get(task["id"])
        if not projects:
            continue
        stage = task["notification_stage"]
        found = store.claim_mobile_reminder(task["id"], task["revision"], stage)
        if found is None:
            continue
        due = datetime.fromtimestamp(found["due_at"]).astimezone().strftime("%Y-%m-%d %H:%M")
        project_names = " / ".join(" ".join(project["title"].split()) for project in projects)
        title = " ".join(found["title"].split())
        label = "已逾期" if stage == "overdue" else "即将到期"
        command = f"/project-task {projects[0]['id']} {found['id']}"
        buttons = [dict(tag="button", text=dict(tag="plain_text", content=f"查看任务 · {entry['title'][:24]}"),
                        behaviors=[dict(type="callback", value=dict(
                            command=f"/project-task {entry['id']} {found['id']}"))]) for entry in projects[:3]]
        result = _push_to_im(f"课题待办 · {label}", f"{project_names} · {title}\n截止 {due}\n{command}",
                             channels=readiness["channels"], feishu_extra_elements=buttons, data_dir=data_dir)
        count = result.get("sent", 0)
        count = count if type(count) is int and count > 0 else 0
        store.finish_mobile_reminder(found["id"], found["revision"], stage, count)
        if count:
            sent += 1
        else:
            unconfirmed += 1
    if not sent and not unconfirmed:
        return "skipped", "当前课题提醒已处理"
    return "ok" if sent else "error", f"已确认发送 {sent} 条，发送结果未确认 {unconfirmed} 条"


def _run_action(job, data_dir):
    kind, params = job["action_kind"], job["action_params"]
    if kind == "harvest_provider_quota":
        from core.quota_harvester import trigger_scheduled_harvest

        try:
            result = trigger_scheduled_harvest(data_dir=data_dir, **params)
        except KeyError:
            return "error", f"未找到提供商档案：{params['profile_id']}"
        if result.get("started") is False and result.get("reason") == "already_running":
            return "skipped", f"自治推进已在运行中（{params['profile_id']}）"
        return "ok", (f"已启动 {params['profile_id']} 高缓存自治推进（模式：{params['work_mode']}，"
                      f"上限 {params['max_units']} 单元）")
    if kind == "nightly_paper_ingest":
        result = center.trigger_nightly_ingest(data_dir=data_dir, **params)
        if result.get("status") == "unavailable":
            return "unavailable", "论文入库暂不可用"
        if result.get("already_running") or result.get("status") == "already_running":
            return "skipped", "论文入库已在执行"
        return "ok", "论文入库请求已受理"
    if kind == "sync_knowledge_and_audit":
        return _sync_knowledge_and_audit(params["top"], data_dir)
    if kind == "generate_report":
        from app.backend.research_reports import ReportStore

        store = ReportStore() if data_dir is None else ReportStore(root=_data_dir(data_dir))
        store.generate(params["report_kind"])
        return "ok", "科研报告已生成"
    if kind == "enqueue_quota_task":
        return _enqueue_quota_task(params, data_dir)
    if kind == "scan_blogs":
        from app.backend.blog_api import scan_blogs_if_stale

        result = scan_blogs_if_stale(**params)
        if result.get("status") == "skipped":
            return "skipped", "博客源无需刷新"
        return "ok", "博客扫描已完成"
    if kind == "daily_work_briefing":
        return _run_daily_work_briefing(job, params, data_dir)
    if kind == "project_task_reminders":
        return _send_project_task_reminders(max_reminders=params["max_reminders"], data_dir=data_dir)
    if kind == "broadcast_reminder":
        return _broadcast_reminder(params["title"] or job["name"], params["message"], data_dir=data_dir)
    raise ValueError("未知定时任务动作")


def _run_record(job, trigger, started_at, duration, status, summary):
    finished_at = started_at + timedelta(seconds=duration)
    return dict(id="sr_" + uuid4().hex, job_id=job["id"], job_name=job["name"],
                action_kind=job["action_kind"], trigger=trigger, started_at=started_at.isoformat(),
                finished_at=finished_at.isoformat(), duration_ms=round(duration * 1000),
                status=status, summary=summary)


def _record_run(state, run):
    state["runs"].insert(0, run)
    del state["runs"][100:]


def _execute_job(job_id, data_dir, *, trigger, now, minimax_live, require_due=False):
    now = (now or _now()).astimezone(timezone.utc)
    path = _data_dir(data_dir) / _STATE_FILE
    with _RUNNING_LOCK:
        # 从当前快照重新检查，防止并行 tick 消费同一个到期时点。
        job = _find_job(_read_state(path), job_id)
        if require_due:
            if job_id in _RUNNING_JOBS or not job["enabled"]:
                return None
            if job["schedule_kind"] == "minimax_window" and minimax_live is None:
                minimax_live = center.probe_minimax_live(data_dir=data_dir)
            if not is_job_due(job, now=now, minimax_live=minimax_live):
                return None
        if job_id in _RUNNING_JOBS:
            run = _run_record(job, trigger, now, 0, "skipped", "任务已在执行")
            with _edit_state(data_dir) as state:
                _record_run(state, run)
            return job_view(job), run
        _RUNNING_JOBS.add(job_id)

    try:
        started = perf_counter()
        live = minimax_live
        try:
            if job["schedule_kind"] == "minimax_window" and live is None:
                live = center.probe_minimax_live(data_dir=data_dir)
            status, summary = _run_action(job, data_dir)
        except Exception:
            status, summary = "error", "定时任务动作执行失败"
        run = _run_record(job, trigger, now, perf_counter() - started, status, summary)
        updates = dict(last_run_at=run["started_at"], last_status=status, last_summary=summary,
                       run_count=job["run_count"] + 1)
        window_id = (live or {}).get("window_id")
        if job["schedule_kind"] == "minimax_window" and type(window_id) is int:
            updates["last_window_id"] = window_id
        with _edit_state(data_dir) as state:
            current = next((item for item in state["jobs"] if item["id"] == job_id), None)
            if current is None:
                # 执行期间删除任务时只保留历史。
                job.update(updates)
            else:
                current.update(updates)
                job = current
            _record_run(state, run)
        return job_view(job), run
    finally:
        with _RUNNING_LOCK:
            _RUNNING_JOBS.remove(job_id)


def execute_job(job_id: str, data_dir=None, *, trigger: Literal["manual", "scheduled"] = "manual",
                now=None, minimax_live=None) -> tuple[dict, dict]:
    return _execute_job(job_id, data_dir, trigger=trigger, now=now, minimax_live=minimax_live)


def run_due_jobs(data_dir=None, *, now=None, minimax_live=None) -> list[dict]:
    path = _data_dir(data_dir) / _STATE_FILE
    if not path.exists():
        return []
    checked_at = now or _now()
    executed = []
    for job in _read_state(path)["jobs"]:
        if not job["enabled"]:
            continue
        if job["schedule_kind"] == "minimax_window" and minimax_live is None:
            minimax_live = center.probe_minimax_live(data_dir=data_dir)
        if not is_job_due(job, now=checked_at, minimax_live=minimax_live):
            continue
        try:
            result = _execute_job(job["id"], data_dir, trigger="scheduled", now=now,
                                  minimax_live=minimax_live, require_due=True)
        except KeyError:
            # 到期快照读取后，任务可能已被删除。
            continue
        if result is not None:
            executed.append(result[1])
    return executed
