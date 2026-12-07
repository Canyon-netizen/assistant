"""本机多配额状态、派发计划与 MiniMax 进程控制。"""
from __future__ import annotations

import ctypes
import json
import math
import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from core import paper_scoring, paths
from core.file_io import atomic_json_write

try:
    import fcntl
except ImportError:
    fcntl = None

POOL_IDS = ("minimax_5h", "codex_weekly", "antigravity_gemini", "antigravity_other")
POOL_PROVIDER_MAP: dict[str, str] = {
    "minimax_5h": "minimax_code",
    "codex_weekly": "codex_cli",
    "antigravity_gemini": "antigravity_cli",
}
_CODEX_RUNNER_ENV_KEYS = ("RA_CODEX_RUNNER", "CODEX_RUN_SCRIPT")
_DEFAULT_CODEX_RUNNER = "codex-run.sh"
_MINIMAX_MODEL = "minimax/MiniMax-M3.1-Flash"
_MINIMAX_DEFAULT_WORKERS = 3 if "m4" in _MINIMAX_MODEL.lower() else 12
MINIMAX_OFF_PEAK_DISCOUNT_WINDOW = "23-8"
MINIMAX_OFF_PEAK_WINDOW = "23-19"
_STATE_FILE = "quota_command_center.json"
_LOCK = threading.RLock()
_IN_PROCESS_NIGHTLY_LOCK = threading.RLock()
_IN_PROCESS_NIGHTLY_THREADS: dict[str, threading.Thread] = {}
_OPEN = {"queued", "running", "review"}
_POOL_DEFINITIONS = (
    ("MiniMax Code", _MINIMAX_MODEL, "5 小时滚动窗口", 18000, 0,
     "侦察兵 / 大缓存矿工", "高缓存大吞吐扫描：文献 4-part 入库、全仓源码缺陷初筛、课题超大上下文精研",
     10, 90, 45),
    ("Codex CLI", "gpt-6.2-sol", "7 天周窗口", 604800, 2,
     "工程师 / 验证官", "高价值工程落盘：主线代码功能、修复 Top P0/P1 缺陷、补单测、实验脚本与独立 Review",
     40, 30, 720),
    ("Antigravity · Gemini 独立池", "Gemini (独立配额)", "独立配额池", 18000, 1,
     "探索者 / 综合架构师", "长上下文综合探索、跨领域新假设树与 Kill Test、多模态读图/PDF、实验设计蓝图",
     40, 30, 60),
    ("Antigravity · 非 Gemini 独立池", "Claude 等（与 Gemini 分开计额）", "独立配额池", 18000, 1,
     "严苛审稿人 / 精修把关", "与 Gemini 池左右互搏：Reviewer #2 红队挑刺、证伪筛查、压出 1 页决策提案卡、复杂代码精雕",
     40, 30, 60),
)


def _timestamp(value):
    try:
        if type(value) in (int, float) and math.isfinite(value):
            return datetime.fromtimestamp(value, timezone.utc)
        if isinstance(value, str):
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc)
    except (ValueError, OSError, OverflowError):
        pass
    return None


def _now():
    return datetime.now(timezone.utc)


def _seconds(reset, now):
    return (reset - now).total_seconds() if reset is not None else None


def _pct(value):
    return float(value) if type(value) in (int, float) and 0 <= value <= 100 else None


def _count(value):
    return value if type(value) is int and value >= 0 else None


def default_state():
    fields = ("name", "model_hint", "cycle_label", "cycle_seconds", "priority_rank",
              "role_label", "role_description", "user_reserve_pct", "grant_budget_pct",
              "auto_flush_before_reset_min")
    pools = {
        pool_id: dict(zip(fields, definition), pool_id=pool_id, mode="reserve",
                      grant_tokens=None, manual_used_pct=None, manual_reset_at=None,
                      flush_authorized_at=None, flush_note="", notes="")
        for pool_id, definition in zip(POOL_IDS, _POOL_DEFINITIONS)
    }
    charter = {
        "allowed_project_ids": [],
        "allow_codebase_audit": True,
        "allow_four_part_backfill": True,
        "allow_frontier_exploration": True,
        "allow_ultra_dossiers": False,
        "exploration_ratio_pct": 30,
        "redlines": [
            "探索性代码改动仅限隔离 git worktree，不得直接修改 main 分支",
            "不得擅自占用或抢占实验室共享 GPU 节点",
            "主线任务（Tier-1）未清空前，不得启动自由探索（Tier-2）",
            "所有探索产出必须收束为高信噪比决策提案卡，等待人工采纳",
        ],
        "custom_focus": "",
        "nightly_ingest_enabled": True,
        "nightly_ingest_window": "19-23",
        "nightly_ingest_max_papers": 24,
        "minimax_off_peak_only": True,
        "minimax_active_hours": MINIMAX_OFF_PEAK_WINDOW,
        "updated_at": _now().isoformat(),
    }
    return dict(pools=pools, charter=charter, tasks=[], proposals=[])


def _data_dir(data_dir):
    return Path(data_dir).expanduser() if data_dir is not None else paths.data_root()


@contextmanager
def _file_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, path.open("a+b") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _read_state(path):
    state = default_state()
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return state
    for pool_id, pool in state["pools"].items():
        pool.update(saved["pools"].get(pool_id, {}))
    state["charter"].update(saved["charter"])
    state["tasks"] = saved["tasks"]
    state["proposals"] = saved["proposals"]
    return state


def load_state(data_dir=None):
    """首次读取时落盘默认值。之后的普通读取可直接读取原子快照。"""
    path = _data_dir(data_dir) / _STATE_FILE
    if path.exists():
        return _read_state(path)
    with edit_state(data_dir) as state:
        return state


@contextmanager
def edit_state(data_dir=None, *, minimax_live=None):
    """锁住读、改、写的完整事务。异常时保留之前的快照。"""
    path = _data_dir(data_dir) / _STATE_FILE
    with _file_lock(path.with_suffix(".lock")):
        state = _read_state(path)
        original = deepcopy(state)
        yield state
        live = minimax_live
        if live is None and state["pools"]["minimax_5h"]["mode"] == "flush":
            _, live = _minimax_state(data_dir=data_dir)
        now = _now()
        for pool_id, pool in state["pools"].items():
            if _restore_due(pool, (live or {}) if pool_id == "minimax_5h" else {}, now):
                restore_pool(pool)
        if not path.exists() or state != original:
            atomic_json_write(path, state)


def restore_pool(pool):
    pool.update(mode="reserve", flush_authorized_at=None, flush_note="")


def authorize_flush(pool, note="", **grant):
    pool.update(mode="flush", flush_authorized_at=_now().isoformat(), flush_note=note, **grant)


def _restore_due(pool, live, now):
    authorized = _timestamp(pool.get("flush_authorized_at"))
    if pool["mode"] != "flush" or authorized is None:
        return False
    return any(authorized < reset <= now for reset in (
        _timestamp(live.get("window_started_at")) or _timestamp(live.get("window_started_ts")),
        _timestamp(pool.get("manual_reset_at")),
    ) if reset is not None)


def _quota_locations(quota_dir=None, data_dir=None):
    if quota_dir is not None:
        locations = (quota_dir,)
    elif os.environ.get("RA_QUOTA_WORK_DIR"):
        locations = (os.environ["RA_QUOTA_WORK_DIR"],)
    else:
        locations = (paths.resource_root() / "docs" / "minimax_quota_work",
                     _data_dir(data_dir) / "minimax_quota_daemon")
    for location in locations:
        path = Path(location).expanduser()
        yield path.parent if path.name == "STATE.json" and not path.is_dir() else path


def _read_object(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _minimax_state(quota_dir=None, data_dir=None):
    locations = list(_quota_locations(quota_dir, data_dir))
    for work_dir in locations:
        state = _read_object(work_dir / "STATE.json")
        if type(state.get("window_id")) is int or type(state.get("pid")) is int:
            return work_dir, state
    return locations[-1], {}


def _is_windows():
    return sys.platform.startswith("win")


def _windows_pid_alive(pid):
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5
    try:
        exit_code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == 259
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid):
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return False
    if _is_windows() and hasattr(ctypes, "WinDLL"):
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def validate_nightly_window(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[01]?[0-9]|2[0-3])-(?:[01]?[0-9]|2[0-3])", value.strip(),
    ):
        raise ValueError("夜间专窗时段须为 0-23 小时范围，例如 19-23")
    start, end = map(int, value.strip().split("-"))
    return f"{start}-{end}"


def format_nightly_window(window: str | None, enabled: bool = True) -> str:
    if not enabled:
        return "已关闭"
    try:
        start, end = map(int, validate_nightly_window(window or "19-23").split("-"))
    except ValueError:
        return "19:00–23:59"
    return f"{start:02d}:00–{end:02d}:59"


def format_active_window(window: str | None, enabled: bool = True) -> str:
    if not enabled:
        return "全天不限（含高峰 1×）"
    try:
        start, end = map(int, validate_nightly_window(window or MINIMAX_OFF_PEAK_WINDOW).split("-"))
    except ValueError:
        return "23:00–20:00"
    return f"{start:02d}:00–{(end + 1) % 24:02d}:00"


def is_in_hour_window(window: str, *, now=None) -> bool:
    try:
        start, end = map(int, validate_nightly_window(window).split("-"))
    except ValueError:
        return True
    if (start == 0 and end == 23) or start == (end + 1) % 24:
        return True
    hour = (datetime.fromtimestamp(now) if now is not None else datetime.now()).hour
    return start <= hour <= end if start <= end else hour >= start or hour <= end


def _effective_minimax_active_policy(charter=None, data_dir=None) -> tuple[bool, str]:
    if charter is None:
        charter = _read_state(_data_dir(data_dir) / _STATE_FILE)["charter"]
    enabled = bool(charter.get("minimax_off_peak_only", True))
    try:
        window = validate_nightly_window(charter.get("minimax_active_hours", MINIMAX_OFF_PEAK_WINDOW))
    except ValueError:
        window = MINIMAX_OFF_PEAK_WINDOW
    return enabled, window


def minimax_schedule_fields(*, charter=None, data_dir=None):
    enabled, window = _effective_minimax_active_policy(charter, data_dir)
    return dict(
        minimax_off_peak_only=enabled,
        minimax_active_hours_raw=window,
        minimax_active_hours=format_active_window(window, enabled),
        minimax_in_off_peak=is_in_hour_window(MINIMAX_OFF_PEAK_DISCOUNT_WINDOW),
        minimax_in_active_window=True if not enabled else is_in_hour_window(window),
    )


def _effective_nightly_policy(charter=None, data_dir=None) -> tuple[bool, str, int]:
    if charter is None:
        charter = _read_state(_data_dir(data_dir) / _STATE_FILE)["charter"]
    enabled = bool(charter.get("nightly_ingest_enabled", True))
    try:
        window = validate_nightly_window(charter.get("nightly_ingest_window", "19-23"))
    except ValueError:
        window = "19-23"
    limit = charter.get("nightly_ingest_max_papers", 24)
    if type(limit) is not int or not 1 <= limit <= 60:
        limit = 24
    return enabled, window, limit


def nightly_policy_fields(*, charter=None, data_dir=None):
    enabled, window, limit = _effective_nightly_policy(charter, data_dir)
    fields = dict(nightly_ingest_enabled=enabled,
                  nightly_ingest_window=format_nightly_window(window, enabled),
                  nightly_ingest_window_raw=window, nightly_ingest_max_papers=limit)
    try:
        rubric = paper_scoring.load_rubric(data_dir)
        fields.update(paper_scoring_enabled=bool(rubric["enabled"]),
                      paper_scoring_min_score=rubric["min_ingest_score"],
                      paper_scoring_preset=rubric["preset_id"],
                      paper_scoring_judges_count=sum(judge["enabled"] for judge in rubric["judges"]),
                      paper_scoring_aggregation=rubric["aggregation"])
    except (OSError, ValueError, KeyError):
        pass
    return fields


def _probe_harvester_minimax(data_dir=None):
    try:
        from core import quota_harvester
        return quota_harvester.probe_pool_telemetry("minimax_5h", data_dir=data_dir)
    except Exception:
        return None


def probe_minimax_live(quota_dir=None, *, charter=None, data_dir=None):
    work_dir, state = _minimax_state(quota_dir, data_dir)
    receipt_pid = _read_object(work_dir / "nightly_ingest_ui.json").get("pid")
    ingest_pid = receipt_pid if _nightly_ingest_pid(receipt_pid) else None
    in_proc_ingest = _in_process_nightly_running(work_dir)
    nightly_running = ingest_pid is not None or in_proc_ingest
    nightly_pid = ingest_pid if ingest_pid is not None else (os.getpid() if in_proc_ingest else None)
    stats = state.get("stats")
    stats = stats if isinstance(stats, dict) else {}
    totals = state.get("lifetime")
    totals = totals if isinstance(totals, dict) else {}
    inputs = _count(stats.get("input_tokens"))
    cached = _count(stats.get("cache_read_tokens"))
    hit_rate = None
    if inputs is not None and cached is not None and inputs + cached:
        hit_rate = round(100 * (cached / (inputs + cached)), 2)
    started = _timestamp(state.get("window_started_at")) or _timestamp(state.get("window_started_ts"))
    reset = _timestamp(state.get("next_reset_estimate")) or _timestamp(state.get("next_reset_at"))
    phase = state.get("phase")
    pid = _count(state.get("pid"))
    alive = pid_alive(pid)
    legacy_running = alive and phase != "STOPPED"
    exhausted = state.get("exhausted_models")
    now_utc = _now()
    reached = (
        state.get("completion_reason") == "quota_exhausted"
        and (
            phase == "WAITING_FOR_RESET"
            or (phase == "WAITING_OFF_PEAK" and reset is not None and now_utc < reset)
        )
    )

    harvester = _probe_harvester_minimax(data_dir) if quota_dir is None else None
    if harvester is not None:
        h_started = _timestamp(harvester.get("window_started_ts"))
        prefer_harvester = (
            not state
            or (harvester.get("running") and not legacy_running)
            or (not legacy_running and h_started is not None and (started is None or h_started > started))
        )
        if prefer_harvester:
            h_reset = _timestamp(harvester.get("next_reset_ts"))
            h_reached = bool(harvester.get("reached"))
            return dict(
                source="quota_harvester", available=True, window_id=harvester.get("window_id"),
                phase=harvester.get("phase"), pid=os.getpid() if harvester.get("running") else None,
                pid_alive=bool(harvester.get("running")), running=bool(harvester.get("running")),
                window_started_at=h_started.isoformat() if h_started else None,
                next_reset_at=h_reset.isoformat() if h_reset else None,
                seconds_to_reset=_seconds(h_reset, _now()),
                cache_hit_rate_pct=harvester.get("cache_hit_rate_pct"),
                window_total_tokens=harvester.get("window_total_tokens"),
                window_deliverables=harvester.get("window_deliverables"),
                window_notes_written=0,
                lifetime_total_tokens=harvester.get("lifetime_total_tokens"),
                exhausted_models=[_MINIMAX_MODEL] if h_reached else [],
                used_pct=100.0 if h_reached else None, reached=h_reached,
                work_dir=harvester.get("work_dir", str(work_dir)),
                nightly_ingest=_read_object(work_dir / "nightly_ingest_state.json") or None,
                nightly_ingest_running=nightly_running, nightly_ingest_pid=nightly_pid,
                next_active_at=None,
                **nightly_policy_fields(charter=charter, data_dir=data_dir),
                **minimax_schedule_fields(charter=charter, data_dir=data_dir),
            )

    return dict(source="minimax_state_json", available=bool(state), window_id=_count(state.get("window_id")),
                phase=phase if isinstance(phase, str) else None, pid=pid, pid_alive=alive,
                running=legacy_running,
                window_started_at=started.isoformat() if started else None,
                next_reset_at=reset.isoformat() if reset else None, seconds_to_reset=_seconds(reset, _now()),
                next_active_at=state.get("next_active_at") if isinstance(state.get("next_active_at"), str) else None,
                cache_hit_rate_pct=hit_rate, window_total_tokens=_count(stats.get("total_tokens")),
                window_deliverables=_count(stats.get("deliverables_written")),
                window_notes_written=_count(stats.get("notes_written")),
                lifetime_total_tokens=_count(totals.get("total_tokens")),
                exhausted_models=[m for m in exhausted if isinstance(m, str)] if isinstance(exhausted, list) else [],
                used_pct=100.0 if reached else None, reached=reached, work_dir=str(work_dir),
                nightly_ingest=_read_object(work_dir / "nightly_ingest_state.json") or None,
                nightly_ingest_running=nightly_running, nightly_ingest_pid=nightly_pid,
                **nightly_policy_fields(charter=charter, data_dir=data_dir),
                **minimax_schedule_fields(charter=charter, data_dir=data_dir))


def _readonly_db(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0))


def _reversed_lines(stream):
    """从尾部逐块读取，遇到最新快照即可停止。"""
    offset = stream.seek(0, os.SEEK_END)
    prefix = b""
    while offset:
        size = min(offset, 65536)
        offset -= size
        stream.seek(offset)
        prefix, *lines = (stream.read(size) + prefix).split(b"\n")
        yield from reversed(lines)
    yield prefix


def _rate_snapshot(path):
    with path.open("rb") as stream:
        for line in _reversed_lines(stream):
            if b'"rate_limits"' not in line:
                continue
            try:
                event = json.loads(line, parse_constant=lambda _: None, parse_float=_finite_float)
                payload = event.get("payload")
                limits = payload.get("rate_limits")
                primary = limits.get("primary")
                used = _pct(primary.get("used_percent"))
                reset = _timestamp(primary.get("resets_at"))
                minutes = _count(primary.get("window_minutes"))
                if used is not None or reset is not None or minutes:
                    return event, limits, used, reset, minutes
            except (AttributeError, ValueError, RecursionError):
                continue
    return None


def _finite_float(value):
    number = float(value)
    return number if math.isfinite(number) else None


def probe_codex_live(codex_home=None):
    home = Path(codex_home).expanduser() if codex_home is not None else Path.home() / ".codex"
    result = dict(source="codex_local_sqlite", available=False, used_pct=None, remaining_pct=None,
                  window_minutes=None, next_reset_at=None, seconds_to_reset=None, snapshot_at=None,
                  plan_type=None, credits=None, reached=False)
    try:
        with _readonly_db(home / "state_5.sqlite") as conn:
            rows = conn.execute("SELECT rollout_path FROM threads WHERE rollout_path IS NOT NULL "
                                "ORDER BY updated_at DESC LIMIT 20").fetchall()
    except (OSError, sqlite3.Error, ValueError):
        return result

    snapshots = []
    for (rollout_path,) in rows:
        if not isinstance(rollout_path, str) or not rollout_path:
            continue
        try:
            snapshot = _rate_snapshot(home / Path(rollout_path).expanduser())
        except (OSError, ValueError, RuntimeError):
            continue
        if snapshot is not None:
            snapshots.append(snapshot)
    if not snapshots:
        return result
    event, limits, used, reset, minutes = max(
        snapshots, key=lambda snapshot: _timestamp(snapshot[0].get("timestamp")) or datetime.min.replace(tzinfo=timezone.utc)
    )
    timestamp = event.get("timestamp")
    plan = limits.get("plan_type")
    return dict(result, available=True, used_pct=used,
                remaining_pct=round(100 - used, 1) if used is not None else None,
                window_minutes=minutes, next_reset_at=reset.isoformat() if reset else None,
                seconds_to_reset=_seconds(reset, _now()), snapshot_at=timestamp if isinstance(timestamp, str) else None,
                plan_type=plan if isinstance(plan, str) else None,
                credits=limits.get("credits"), reached=used is not None and used >= 100)


def probe_analytics_pool_usage(pool_id, data_dir=None):
    patterns = {"antigravity_gemini": ("gemini",), "antigravity_other": ("claude", "sonnet", "opus", "anthropic")}
    matches = patterns[pool_id]
    conditions = " OR ".join("lower(model_name) LIKE ?" for _ in matches)
    cutoff = time.time() - 7 * 86400
    try:
        with _readonly_db(_data_dir(data_dir) / "usage_analytics.db") as conn:
            calls, tokens = conn.execute(
                f"SELECT COUNT(*), COALESCE(SUM(input_tokens + output_tokens + thinking_tokens), 0) "
                f"FROM usage_events WHERE ts >= ? AND ({conditions})",
                (cutoff, *(f"%{term}%" for term in matches)),
            ).fetchone()
    except (OSError, sqlite3.Error, ValueError):
        calls, tokens = 0, 0
    return dict(source="usage_analytics_db", calls_7d=calls, tokens_7d=tokens)


def read_telemetry(*, charter=None):
    return {
        "minimax_5h": probe_minimax_live(charter=charter),
        "codex_weekly": probe_codex_live(),
        **{pool_id: probe_analytics_pool_usage(pool_id) for pool_id in POOL_IDS[2:]},
    }


def sync_telemetry_to_relay_router(
    telemetry: dict | None = None,
    router=None,
    *,
    now_fn=None,
    monotonic_fn=None,
) -> dict[str, str]:
    """将配额遥测中各池的耗尽 / 恢复状态同步给 ``ModelRelayRouter`` 熔断器。

    当 ``codex_weekly`` / ``minimax_5h`` 等池探测到 ``reached=True``（或 ``used_pct >= 100``）时，
    调用 ``router.sync_external_exhaustion(...)`` 熔断对应提供方；
    当该池遥测可用且未耗尽时，调用 ``router.clear_external_exhaustion(...)`` 解除外部熔断。
    """
    if telemetry is None:
        telemetry = read_telemetry()
    if router is None:
        try:
            from app.backend.budget_relay_api import get_runtime_relay_router

            _, router = get_runtime_relay_router()
        except Exception:
            return {}
    if router is None:
        return {}

    from core.model_relay import ROLLING_WINDOW_SECONDS

    sync_window = getattr(router, "sync_provider_window", None)
    wall_clock_kwargs = {"now_fn": now_fn} if now_fn is not None else {}
    clock_kwargs = dict(wall_clock_kwargs)
    if monotonic_fn is not None:
        clock_kwargs["monotonic_fn"] = monotonic_fn

    synced: dict[str, str] = {}
    for pool_id, provider in POOL_PROVIDER_MAP.items():
        live = telemetry.get(pool_id)
        if not isinstance(live, dict) or not live.get("available"):
            continue
        started_at = live.get("window_started_at")
        reset_at = live.get("next_reset_at")
        if callable(sync_window) and provider in ROLLING_WINDOW_SECONDS and (started_at or reset_at):
            sync_window(
                provider, window_started_at_iso=started_at, window_ends_at_iso=reset_at, **wall_clock_kwargs,
            )
        used = _pct(live.get("used_pct"))
        reached = bool(live.get("reached")) or (used is not None and used >= 100.0)
        if reached:
            tripped = router.sync_external_exhaustion(
                provider,
                reset_at_iso=reset_at if isinstance(reset_at, str) else None,
                reason=f"{pool_id}_quota_exhausted",
                **clock_kwargs,
            )
            synced[provider] = "tripped" if tripped else "cleared"
        elif router.clear_external_exhaustion(provider):
            synced[provider] = "cleared"
    return synced


def resolve_codex_runner(*, env=None, which=shutil.which) -> tuple[str, bool]:
    """安全检测或读取可配置的 Codex 派发脚本路径，返回 ``(runner, available)``。"""
    source_env = os.environ if env is None else env
    for key in _CODEX_RUNNER_ENV_KEYS:
        raw = source_env.get(key)
        if not isinstance(raw, str):
            continue
        candidate = raw.strip()
        if not candidate or any(ch in candidate for ch in ("\0", "\r", "\n")):
            continue
        expanded = Path(candidate).expanduser()
        if expanded.is_file():
            return str(expanded.resolve()), True
        found = which(candidate)
        if found:
            return found, True
        return candidate, False

    detected = which(_DEFAULT_CODEX_RUNNER)
    if detected:
        return detected, True
    return _DEFAULT_CODEX_RUNNER, False


def effective_pools(state, telemetry, *, now=None):
    now = now or _now()
    result = []
    for pool_id in POOL_IDS:
        pool = state["pools"][pool_id]
        live = telemetry.get(pool_id, {})
        used = _pct(live.get("used_pct")) if live.get("available") else None
        if used is None:
            used = pool["manual_used_pct"]
        remaining = round(max(0.0, 100.0 - used), 1) if used is not None else None
        mode = pool["mode"]
        reserve = 0 if mode == "flush" else pool["user_reserve_pct"]
        known_or_full = remaining if remaining is not None else 100.0
        if mode == "flush":
            allowed = known_or_full
        elif mode == "granted":
            allowed = min(pool["grant_budget_pct"], known_or_full)
        else:
            allowed = max(0.0, known_or_full - reserve)
        reset = _timestamp(live.get("next_reset_at")) or _timestamp(pool["manual_reset_at"])
        seconds = live.get("seconds_to_reset")
        if seconds is None:
            seconds = _seconds(reset, now)
        urgent = (seconds is not None and 0 < seconds <= pool["auto_flush_before_reset_min"] * 60
                  and (remaining is None or remaining >= 10.0))
        result.append(dict(pool, id=pool_id, priority_label=f"P{pool['priority_rank']}",
                           live=live, effective_used_pct=used, effective_remaining_pct=remaining,
                           effective_reserve_pct=reserve, background_allowed_pct=allowed, urgent_expiring=urgent,
                           next_reset_at=reset.isoformat() if reset else None, seconds_to_reset=seconds,
                           reset_restore_due=_restore_due(pool, live, now)))
    return result


def compute_allocation_plan(state, telemetry=None, *, pools=None):
    if pools is None:
        pools = effective_pools(state, telemetry if telemetry is not None else read_telemetry())

    def order(pool):
        seconds = pool["seconds_to_reset"]
        return (pool["mode"] != "flush", not pool["urgent_expiring"],
                seconds if seconds is not None else pool["cycle_seconds"], pool["priority_rank"])

    plan = []
    for pool in sorted(pools, key=order):
        pool_id = pool["pool_id"]
        queued = sum(task["status"] == "queued" and resolve_task_pool(task) == pool_id for task in state["tasks"])
        allowed = pool["background_allowed_pct"]
        if not allowed:
            action, reason = "hold", "当前后台预算为零"
        elif pool["mode"] == "flush":
            action, reason = "flush", "已授权清仓"
        elif pool["urgent_expiring"]:
            action, reason = "prioritize", "即将重置，优先使用后台预算"
        else:
            action, reason = "schedule", "按当前额度门控分配后台任务"
        plan.append(dict(pool_id=pool_id, name=pool["name"], mode=pool["mode"],
                         urgent_expiring=pool["urgent_expiring"], action=action, reason=reason,
                         available_bg_pct=allowed, queued_tasks_count=queued))
    return plan


_CODE_TASK = re.compile(r"修复|单测|代码|补丁|\b(?:refactor\w*|fix(?:es|ed|ing)?|test\w*|scripts?|bugs?)\b", re.I)
_REVIEW_TASK = re.compile(r"review|red.?team|rebuttal|审稿|提案|把关", re.I)
_EXPLORE_TASK = re.compile(r"hypothesis|roadmap|对比|实验设计|假设|探索", re.I)
_SCAN_TASK = re.compile(r"scan|精读|笔记|审计|four.part|批处理", re.I)
_AUDIT_TASK = re.compile(r"审计|缺陷初筛|\baudit\b", re.I)
_BACKFILL_TASK = re.compile(r"four.part|4.part|回填|入库", re.I)


def _task_text(task):
    return f"{task.get('title', '')}\n{task.get('description', '')}"


def resolve_task_pool(task):
    assigned = task.get("assigned_pool")
    if assigned in POOL_IDS:
        return assigned
    text = _task_text(task)
    explore = task.get("tier") == "explore"
    if task.get("source") == "audit_finding" or _CODE_TASK.search(text):
        return "codex_weekly"
    if explore and _REVIEW_TASK.search(text):
        return "antigravity_other"
    if explore or _EXPLORE_TASK.search(text):
        return "antigravity_gemini"
    if _SCAN_TASK.search(text):
        return "minimax_5h"
    return "codex_weekly"


def task_view(task):
    return dict(task, resolved_pool=resolve_task_pool(task))


def add_task(state, **fields):
    now = _now().isoformat()
    task = dict(tier="main", description="", project_id="", assigned_pool="auto", priority="P1",
                budget_tokens=None, status="queued", deliverable_path="", result_summary="", source="manual")
    task.update(fields, id="qt_" + uuid4().hex[:12], created_at=now, updated_at=now)
    state["tasks"].append(task)
    return task


def add_proposal(state, **fields):
    now = _now().isoformat()
    proposal = dict(project_id="", summary="", evidence_paths=[], min_verification_cost="", expected_gain="",
                    status="pending", decision_note="", promoted_task_id="")
    proposal.update(fields, id="qp_" + uuid4().hex[:12], created_at=now, updated_at=now)
    state["proposals"].append(proposal)
    return proposal


def decide_proposal(state, proposal, *, promote_to_task=True, **fields):
    proposal.update(fields, updated_at=_now().isoformat())
    if fields.get("status") != "accepted" or not promote_to_task or proposal["promoted_task_id"]:
        return None
    task = add_task(state, title=proposal["title"], description=proposal["summary"],
                    project_id=proposal["project_id"], source="proposal")
    proposal["promoted_task_id"] = task["id"]
    return task


def _quota_knowledge():
    try:
        from core import quota_knowledge
    except ImportError:
        quota_knowledge = None
    return quota_knowledge


def read_knowledge_summary():
    knowledge = _quota_knowledge()
    if knowledge is not None:
        try:
            return knowledge.knowledge_summary()
        except (OSError, sqlite3.Error, ValueError):
            pass
    return dict(status="unavailable", indexed=False)


def read_project_progress():
    knowledge = _quota_knowledge()
    if knowledge is not None and hasattr(knowledge, "summarize_project_progress"):
        try:
            return knowledge.summarize_project_progress()
        except (OSError, sqlite3.Error, ValueError):
            pass
    return dict(status="unavailable", indexed=False, projects=[], divergent={"total_docs": 0, "recent": []})


def list_active_projects():
    try:
        with _readonly_db(paths.data_root() / "research_projects.db") as conn:
            conn.row_factory = sqlite3.Row
            has_pp = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_papers'"
            ).fetchone() is not None
            count_sql = (
                ", (SELECT COUNT(*) FROM project_papers pp WHERE pp.project_id = rp.id AND pp.state = 'active')"
                " AS paper_count"
                if has_pp else ", 0 AS paper_count"
            )
            rows = conn.execute(
                f"SELECT rp.id, rp.title, rp.objective, rp.stage, rp.status, rp.revision, rp.created_at, rp.updated_at{count_sql} "
                "FROM research_projects rp WHERE rp.status = 'active' ORDER BY rp.updated_at DESC, rp.id"
            )
            return [dict(row) for row in rows]
    except (OSError, sqlite3.Error, ValueError):
        return []


def read_audit_findings(severities, limit):
    knowledge = _quota_knowledge()
    if knowledge is None:
        return []
    findings = []
    for severity in sorted(set(severities)):
        result = knowledge.list_audit_findings(severity=severity, deduplicate=True, limit=limit)
        findings.extend(result["findings"])
    return findings


def import_audit_findings(state, findings, limit):
    existing = {task.get("source_key") for task in state["tasks"]}
    imported = []
    skipped = 0
    for finding in findings:
        key = finding["dedup_key"]
        if key in existing:
            skipped += 1
            continue
        label = f"{finding['file_path']} {finding['issue']}".strip()
        details = "\n".join(finding.get(field, "") for field in
                            ("issue", "impact", "fix", "regression_test")).strip()
        task = add_task(state, title=label[:200], description=details[:4000],
                        priority=min(finding["severity"], "P2"), source="audit_finding", source_key=key)
        imported.append(task_view(task))
        existing.add(key)
        if len(imported) >= limit:
            break
    return imported, skipped


def build_flush_dispatch_plan(pool_id, state, projects):
    if pool_id not in POOL_IDS:
        raise KeyError(pool_id)
    charter = state["charter"]
    allowed = set(charter["allowed_project_ids"])
    active = {project["id"] for project in projects if project.get("status", "active") == "active"}

    def in_scope(task):
        project_id = task["project_id"]
        text = _task_text(task)
        if allowed and project_id not in allowed:
            return False
        if project_id and project_id not in active:
            return False
        if not charter["allow_codebase_audit"] and (
                task["source"] == "audit_finding" or _AUDIT_TASK.search(text)):
            return False
        return charter["allow_four_part_backfill"] or not _BACKFILL_TASK.search(text)

    open_tasks = [task for task in state["tasks"] if task["status"] in _OPEN]
    has_main = any(task["tier"] == "main" for task in open_tasks)
    can_explore = (not has_main and charter["allow_frontier_exploration"]
                   and charter["exploration_ratio_pct"] > 0)
    selected = sorted(
        (task_view(task) for task in open_tasks
         if resolve_task_pool(task) == pool_id and in_scope(task)
         and (task["tier"] == "main" or can_explore)),
        key=lambda task: (task["tier"] != "main", task["priority"], task["created_at"]),
    )
    token_cap = state["pools"][pool_id]["grant_tokens"]
    exploration_cap = None
    if token_cap is not None:
        # 已知预算按优先级扣减。无报量的任务仍须在提示中的总量内执行。
        if can_explore:
            numerator, denominator = charter["exploration_ratio_pct"].as_integer_ratio()
            exploration_cap = token_cap * numerator // (100 * denominator)
        capacity = exploration_cap if exploration_cap is not None else token_cap
        bounded = []
        for task in selected:
            amount = task["budget_tokens"] or 0
            if capacity > 0 and amount <= capacity:
                bounded.append(task)
                capacity -= amount
        selected = bounded
    tier1 = sum(task["tier"] == "main" for task in selected)
    enabled, window, max_papers = _effective_nightly_policy(charter)
    instructions = [
        f"配额池 {pool_id}。请按 Scope Charter 执行任务。",
        "允许项目：" + (", ".join(charter["allowed_project_ids"]) if allowed else
                        "所有活动项目" + ("（" + ", ".join(sorted(active)) + "）" if active else "")),
        f"自定义重点：{charter['custom_focus']}",
        f"代码审计：{'允许' if charter['allow_codebase_audit'] else '禁止'}",
        f"4-part 回填：{'允许' if charter['allow_four_part_backfill'] else '禁止'}",
        f"自由探索：{'允许' if can_explore else '禁止'}。探索预算上限 {charter['exploration_ratio_pct']}%。",
        f"夜间新论文专窗：{format_nightly_window(window, enabled)}（上限 {max_papers} 篇）",
        "红线：", *[f"- {line}" for line in charter["redlines"]],
        "派发队列（Tier-1 → Tier-2）。仅执行队列中标为 queued 的任务。",
    ]
    for task in selected:
        tier = "Tier-1" if task["tier"] == "main" else "Tier-2"
        budget = task["budget_tokens"]
        instructions.append(f"- {tier} {task['priority']} [{task['status']}] {task['id']} "
                            f"{task['title']}（项目 {task['project_id'] or '全局'}，"
                            f"预算 {budget if budget is not None else '未指定'}）\n  {task['description']}")
    if token_cap is not None:
        instructions.append(f"本次授权总量上限 {token_cap} tokens。")
        if exploration_cap is not None:
            instructions.append(f"探索队列总量上限 {exploration_cap} tokens。")
    instructions.append("探索结束后提交决策提案卡，包含证据路径、最小验证成本和预期收益，等待人工采纳。")
    prompt = "\n".join(instructions)
    result = dict(pool_id=pool_id, mode="flush", selected_tasks=selected, tier1_count=tier1,
                  tier2_count=len(selected) - tier1, dispatch_command=None,
                  antigravity_prompt=None, scope_charter=charter)
    if pool_id == "minimax_5h":
        directory, _ = _minimax_state()
        mode = _supported_cache_mode("max_yield")
        result["dispatch_command"] = shlex.join(
            _daemon_command(directory, paths.data_root(), mode, _MINIMAX_DEFAULT_WORKERS, "low", charter=charter)
        )
    elif pool_id == "codex_weekly":
        runner, available = resolve_codex_runner()
        result["dispatch_command"] = shlex.join([runner, prompt])
        result["codex_runner"] = runner
        result["codex_runner_available"] = available
    else:
        result["antigravity_prompt"] = prompt
    return result


def _daemon_script():
    return paths.resource_root() / "scripts" / "minimax_quota_daemon.py"


def _daemon_script_supports_nightly() -> bool:
    try:
        return "--nightly-ingest-window" in _daemon_script().read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return True


def _daemon_script_supports_active_hours() -> bool:
    try:
        return "--active-hours" in _daemon_script().read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return True


def _daemon_command(out_dir, data_dir, cache_mode, workers, effort, *, charter=None):
    executable = "python3" if paths.is_frozen() else sys.executable
    command = [executable, "-u", str(_daemon_script()), "run", "--out-dir", str(out_dir),
               "--data-dir", str(data_dir), "--cache-mode", cache_mode, "--workers", str(workers),
               "--models", _MINIMAX_MODEL, "--effort", effort, "--probe-near-s", "60", "--probe-far-s", "300"]
    if _daemon_script_supports_active_hours():
        off_peak_only, active_hours = _effective_minimax_active_policy(charter, data_dir)
        command.extend(["--active-hours", active_hours if off_peak_only else "00-23"])
    if _daemon_script_supports_nightly():
        enabled, window, limit = _effective_nightly_policy(charter, data_dir)
        command.extend(["--nightly-ingest-window", window if enabled else "off",
                        "--nightly-ingest-max-papers", str(limit)])
    return command


def _process_command_line(pid):
    if _is_windows():
        cmd = [
            "powershell", "-NoProfile", "-NonInteractive", "-Command",
            f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine",
        ]
    else:
        cmd = ["ps", "-p", str(pid), "-o", "command="]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    command = result.stdout.strip()
    return command or None


def _python_script_args(pid, script):
    if not pid_alive(pid):
        return None
    command = _process_command_line(pid)
    if not command:
        return None
    windows = _is_windows()
    try:
        tokens = [tok.strip('"') for tok in shlex.split(command, posix=not windows)]
    except ValueError:
        tokens = command.split()
    if len(tokens) < 2:
        return None
    exe_name = re.split(r"[/\\]", tokens[0])[-1]
    if not re.fullmatch(r"[Pp]ython(?:w|[0-9.]+)?(?:\.exe)?", exe_name):
        return None
    index = 1
    if index < len(tokens) and tokens[index] == "-u":
        index += 1
    if index >= len(tokens):
        return None
    script_token = tokens[index]
    expected = str(script)
    script_name = re.split(r"[/\\]", script_token)[-1]
    if script_token != expected and script_name.lower() != script.name.lower():
        return None
    return tokens[index + 1:]


def _daemon_pid(pid):
    args = _python_script_args(pid, _daemon_script())
    return args is not None and (not args or args[0] == "run" or args[0].startswith("--"))


def _nightly_ingest_script() -> Path:
    return paths.resource_root() / "scripts" / "nightly_paper_ingest.py"


def _nightly_ingest_pid(pid) -> bool:
    return _python_script_args(pid, _nightly_ingest_script()) is not None


def _terminate_windows_pid(pid):
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return False
    pid_arg = f"{int(pid):d}"
    if hasattr(ctypes, "WinDLL"):
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x0001, False, pid)
        if handle:
            try:
                return bool(kernel32.TerminateProcess(handle, 1))
            finally:
                kernel32.CloseHandle(handle)
        if ctypes.get_last_error() == 87:
            return False
    try:
        result = subprocess.run(
            ["taskkill", "/PID", pid_arg, "/T", "/F"],
            shell=False,
            capture_output=True, text=True, timeout=5, check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _stop_daemon(pid):
    if not _daemon_pid(pid):
        return None
    if _is_windows():
        return pid if _terminate_windows_pid(pid) else None
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return None
    return pid


def _supported_cache_mode(requested):
    if requested != "max_yield":
        return requested
    script = _daemon_script()
    if not script.is_file():
        return requested
    # 旧工作树的解析器只支持 ultra。合并后的脚本可直接使用 max_yield。
    try:
        lines = script.read_text(encoding="utf-8").splitlines()
    except OSError:
        return requested
    for line in lines:
        if re.search(r'add_argument\(["\']--cache-mode["\']', line):
            return requested if '"max_yield"' in line or "'max_yield'" in line else "ultra"
    return requested


def _spawn_detached(command, log_path):
    from core.cli_agents import sanitize_subprocess_env

    popen_kwargs = dict(stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT, shell=False, env=sanitize_subprocess_env())
    if _is_windows():
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if flags:
            popen_kwargs["creationflags"] = flags
    else:
        popen_kwargs["start_new_session"] = True
    with log_path.open("ab") as log:
        return subprocess.Popen(command, stdout=log, **popen_kwargs)


def control_minimax_daemon(action: Literal["start", "stop"], *, cache_mode="max_yield",
                           workers=_MINIMAX_DEFAULT_WORKERS, effort="low", quota_dir=None, data_dir=None, restart=False):
    if action not in ("start", "stop"):
        raise ValueError("action 须为 start 或 stop")
    if cache_mode not in ("max_yield", "ultra", "standard"):
        raise ValueError("无效的 cache_mode")
    if type(workers) is not int or not 1 <= workers <= 12:
        raise ValueError("workers 须为 1 到 12 的整数")
    if effort not in ("low", "medium", "high"):
        raise ValueError("无效的 effort")
    out_dir, _ = _minimax_state(quota_dir, data_dir)
    with _file_lock(out_dir / "daemon_ui_control.lock"):
        state = _read_object(out_dir / "STATE.json")
        receipt = out_dir / "daemon_ui_control.json"
        candidates = (state.get("pid"), _read_object(receipt).get("pid"))
        pid = next((candidate for candidate in candidates if _daemon_pid(candidate)), None)
        if action == "stop":
            stopped = _stop_daemon(pid)
            harvester_stopped = False
            try:
                from core import quota_harvester
                harvester_stopped = bool(quota_harvester.get_manager().stop("minimax_code", data_dir=data_dir))
            except Exception:
                harvester_stopped = False
            result = dict(status="ok", action="stop", stopped_pid=stopped, stopped_harvester=harvester_stopped)
            if stopped is None and not harvester_stopped:
                result["message"] = "当前没有运行中的 MiniMax 守护进程"
            elif harvester_stopped and stopped is None:
                result["message"] = "已停止内置高缓存配额推进引擎"
            return result
        if paths.is_frozen():
            # 打包态直接转调进程内高缓存自治推进引擎，避免 Popen 外挂脚本撞单实例锁。
            from core import quota_harvester

            safe_workers = min(workers, 6)
            resolved_data = _data_dir(data_dir)
            off_peak_only, active_hours = _effective_minimax_active_policy(data_dir=resolved_data)
            quota_harvester.upsert_profile(
                "minimax_code",
                {
                    "workers": safe_workers,
                    "effort": effort,
                    "active_hours": active_hours if off_peak_only else "00-23",
                },
                data_dir=resolved_data,
            )
            manager = quota_harvester.get_manager()
            if restart:
                manager.stop("minimax_code", data_dir=resolved_data)
            res = manager.start_continuous("minimax_code", data_dir=resolved_data)
            already = not res.get("started", False) and res.get("reason") == "already_running"
            return dict(
                status="ok",
                action="start",
                engine="in_process_harvester",
                already_running=already,
                pid=os.getpid(),
                cache_mode=cache_mode,
                workers=safe_workers,
                message=("内置高缓存配额推进引擎已在运行中。"
                         if already else f"已启动内置高缓存配额推进引擎（{safe_workers} 路并发）。"),
            )
        script = _daemon_script()
        if not script.is_file():
            return dict(
                status="unavailable",
                action="start",
                reason="missing_script",
                script=str(script),
                message=f"未找到 MiniMax 守护进程脚本：{script}",
            )
        if pid is not None:
            if not restart:
                return dict(status="ok", already_running=True, pid=pid)
            _stop_daemon(pid)
            deadline = time.monotonic() + 5
            while _daemon_pid(pid):
                if time.monotonic() >= deadline:
                    raise OSError("MiniMax 守护进程尚未退出")
                time.sleep(0.1)
        actual_mode = _supported_cache_mode(cache_mode)
        resolved_data = _data_dir(data_dir)
        charter = _read_state(resolved_data / _STATE_FILE)["charter"]
        command = _daemon_command(out_dir, resolved_data, actual_mode, workers, effort, charter=charter)
        proc = _spawn_detached(command, out_dir / "daemon_ui_control.log")
        atomic_json_write(receipt, {"pid": proc.pid})
        result = dict(status="ok", action="start", pid=proc.pid, cache_mode=actual_mode, workers=workers)
        if actual_mode != cache_mode:
            result["requested_cache_mode"] = cache_mode
        return result


def _in_process_nightly_running(out_dir: Path) -> bool:
    key = str(Path(out_dir).expanduser().resolve())
    with _IN_PROCESS_NIGHTLY_LOCK:
        thread = _IN_PROCESS_NIGHTLY_THREADS.get(key)
        if thread is not None and thread.is_alive():
            return True
        if thread is not None:
            _IN_PROCESS_NIGHTLY_THREADS.pop(key, None)
        return False


def _run_in_process_nightly_ingest(resolved_data: Path, out_dir: Path, limit: int, force: bool, log_path: Path) -> None:
    from core.nightly_paper_ingest import run_nightly_ingest

    try:
        result = run_nightly_ingest(resolved_data, out_dir, max_new_papers=limit, force=force)
        summary = json.dumps(
            dict(
                at=_now().isoformat(),
                status=result.get("status"),
                ingested_count=result.get("ingested_count", 0),
                fulltext_count=result.get("fulltext_count", 0),
                rejected_count=result.get("rejected_count", 0),
            ),
            ensure_ascii=False,
        )
    except Exception as exc:
        summary = json.dumps(
            dict(at=_now().isoformat(), status="error", error_type=type(exc).__name__),
            ensure_ascii=False,
        )
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(summary + "\n")
    except OSError:
        pass


_NIGHTLY_LIMIT_CHOICES = tuple((n, str(n)) for n in range(1, 61))


def trigger_nightly_ingest(data_dir=None, quota_dir=None, *, force=True, max_new_papers=None) -> dict:
    resolved_data = _data_dir(data_dir)
    out_dir, _ = _minimax_state(quota_dir, data_dir)
    raw_limit = max_new_papers
    if raw_limit is None:
        raw_limit = _effective_nightly_policy(data_dir=data_dir)[2]
    elif type(raw_limit) is not int or not 1 <= raw_limit <= 60:
        raise ValueError("max_new_papers 须为 1 到 60 的整数")
    limit_pair = next(((num, text) for num, text in _NIGHTLY_LIMIT_CHOICES if num == raw_limit), None)
    if limit_pair is None:
        raise ValueError("max_new_papers 须为 1 到 60 的整数")
    limit, limit_arg = limit_pair
    if paths.is_frozen():
        # 打包态直接通过进程内受控后台线程执行夜间论文入库，避免依赖外部 scripts/ 路径。
        key = str(out_dir.expanduser().resolve())
        log_path = out_dir / "nightly_ingest_ui.log"
        receipt = out_dir / "nightly_ingest_ui.json"
        with _IN_PROCESS_NIGHTLY_LOCK:
            existing = _IN_PROCESS_NIGHTLY_THREADS.get(key)
            if existing is not None and existing.is_alive():
                return dict(
                    status="ok", action="start", engine="in_process_nightly_ingest",
                    already_running=True, pid=os.getpid(), max_new_papers=limit,
                    force=bool(force), log_path=str(log_path),
                    message="内置新论文拉取已在后台运行中。",
                )
            out_dir.mkdir(parents=True, exist_ok=True)
            worker = threading.Thread(
                target=_run_in_process_nightly_ingest,
                args=(resolved_data, out_dir, limit, bool(force), log_path),
                daemon=True,
                name="in-process-nightly-ingest",
            )
            _IN_PROCESS_NIGHTLY_THREADS[key] = worker
            worker.start()
        atomic_json_write(
            receipt,
            dict(
                pid=os.getpid(),
                engine="in_process_nightly_ingest",
                started_at=_now().isoformat(),
                max_new_papers=limit,
                force=bool(force),
            ),
        )
        return dict(
            status="ok", action="start", engine="in_process_nightly_ingest",
            already_running=False, pid=os.getpid(), max_new_papers=limit,
            force=bool(force), log_path=str(log_path),
            message=f"已在内置引擎启动新论文拉取（上限 {limit} 篇）。",
        )
    script = _nightly_ingest_script()
    if not script.is_file():
        return dict(status="unavailable", action="start", reason="missing_script", script=str(script),
                    message=f"未找到夜间拉取脚本：{script}")
    with _file_lock(out_dir / "nightly_ingest_ui.lock"):
        receipt = out_dir / "nightly_ingest_ui.json"
        pid = _read_object(receipt).get("pid")
        if _nightly_ingest_pid(pid):
            return dict(status="ok", action="start", already_running=True, pid=pid,
                        max_new_papers=limit, message=f"新论文拉取已在后台运行中（PID {pid}）。")
        command = [sys.executable, "-u", str(script), "--data-dir", str(resolved_data),
                   "--out-dir", str(out_dir), "--max-new-papers", limit_arg]
        if force:
            command.append("--force")
        log_path = out_dir / "nightly_ingest_ui.log"
        proc = _spawn_detached(command, log_path)
        atomic_json_write(receipt, dict(pid=proc.pid, started_at=_now().isoformat(),
                                        max_new_papers=limit, force=bool(force)))
        return dict(status="ok", action="start", already_running=False, pid=proc.pid,
                    max_new_papers=limit, force=bool(force), log_path=str(log_path))


def minimax_autostart_in_scope(state):
    """守护进程独立排队。仅在内置范围与默认授权一致时允许从清仓自动启动。"""
    charter = state["charter"]
    baseline = default_state()["charter"]
    ignored = {
        "updated_at", "nightly_ingest_enabled", "nightly_ingest_window",
        "nightly_ingest_max_papers", "allow_ultra_dossiers",
        "minimax_off_peak_only", "minimax_active_hours",
    }
    return (all(charter[key] == value for key, value in baseline.items() if key not in ignored)
            and state["pools"]["minimax_5h"]["grant_tokens"] is None
            and not any(task["status"] in _OPEN for task in state["tasks"]))
