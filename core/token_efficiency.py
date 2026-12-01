"""从本机调用、采纳反馈和配额窗口计算 Token 使用效率。"""
from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path

from core import paths, usage_analytics

_LOG = logging.getLogger(__name__)
_KINDS = ("proposal_selected", "answer_accepted", "answer_rejected")
_FAILURES = {"error": "调用错误", "cancelled": "取消", "quota_switched": "配额切换"}
_SQLITE_INT_MAX = 2**63 - 1
_FEEDBACK_SCHEMA = """
CREATE TABLE IF NOT EXISTS efficiency_feedback (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('proposal_selected', 'answer_accepted', 'answer_rejected')),
    model_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    task_type TEXT NOT NULL,
    project_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    option_id TEXT NOT NULL,
    option_count INTEGER NOT NULL CHECK (option_count >= 0),
    selected_index INTEGER NOT NULL CHECK (selected_index >= 0),
    tokens_used INTEGER NOT NULL CHECK (tokens_used >= 0),
    metadata_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS efficiency_feedback_ts ON efficiency_feedback(ts);
CREATE INDEX IF NOT EXISTS efficiency_feedback_project_ts ON efficiency_feedback(project_id, ts);
"""
_TOKENS = "input_tokens + output_tokens + thinking_tokens"
_USAGE_COLUMNS = f"""
    COUNT(*) AS calls,
    COALESCE(SUM(status = 'ok'), 0) AS ok_calls,
    COALESCE(SUM(input_tokens), 0) AS input_tokens,
    COALESCE(SUM(output_tokens), 0) AS output_tokens,
    COALESCE(SUM(thinking_tokens), 0) AS thinking_tokens,
    COALESCE(SUM({_TOKENS}), 0) AS total_tokens,
    COALESCE(SUM(CASE WHEN status = 'ok' THEN {_TOKENS} END), 0) AS effective_tokens,
    COALESCE(SUM(CASE WHEN status = 'ok' THEN output_tokens END), 0) AS ok_output_tokens,
    COALESCE(SUM(CASE WHEN status = 'ok' THEN latency_ms END), 0) AS ok_latency_ms,
    COALESCE(SUM(status = 'ok' AND output_tokens > 0), 0) AS productive_calls,
    COALESCE(SUM(usage_source IN ('exact_api', 'exact_cli_json')), 0) AS exact_calls
"""
_WASTE_COLUMNS = ", ".join(
    f"COALESCE(SUM(CASE WHEN status = '{status}' THEN {_TOKENS} END), 0) AS waste_{status}"
    for status in _FAILURES
)
_FORMULA = (
    "有效 Token 率 40% + 成功率 20% + 思考与产出 25% + 反馈或计量 15%。"
    "思考占比不超过 50% 时该项满分，之后线性降至 0。输入超过输出 20 倍时该项再扣 20 分（最低 0）。"
    "缺少分母的指标不计分。反馈项优先用采纳率，无反馈时取精确计量率和成功调用中有输出的比例的均值。"
)
_EMPTY_SUMMARY = "暂无调用数据，完成对话或任务后自动生成 Token 使用效率评估。"


def _divide(value, denominator):
    return value / denominator if denominator else None


def _pct(value, denominator):
    return _divide(100 * value, denominator)


def _time_filter(days: int, project_id: str) -> tuple[str, tuple]:
    cutoff = time.time() - max(1, min(days, 365)) * 86400
    if project_id:
        return "WHERE ts >= ? AND project_id = ?", (cutoff, project_id)
    return "WHERE ts >= ?", (cutoff,)


def _readonly(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.3)
    db.row_factory = sqlite3.Row
    return db


def record_efficiency_feedback(
    kind: str,
    model_name: str = "",
    provider: str = "",
    task_type: str = "",
    project_id: str = "",
    session_id: str = "",
    proposal_id: str = "",
    option_id: str = "",
    option_count: int = 0,
    selected_index: int = 0,
    tokens_used: int = 0,
    metadata: dict | None = None,
) -> dict:
    """原子记录一次采纳反馈，返回包括记录 ID 的摘要。"""
    if kind not in _KINDS:
        raise ValueError("未知采纳反馈类型")
    for name, value in (
        ("option_count", option_count), ("selected_index", selected_index), ("tokens_used", tokens_used),
    ):
        if type(value) is not int or not 0 <= value <= _SQLITE_INT_MAX:
            raise ValueError(f"{name} 必须是 SQLite 范围内的非负整数")
    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError("metadata 必须是 JSON 对象")
    try:
        metadata_json = json.dumps({} if metadata is None else metadata, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("metadata 必须是有效的 JSON 对象") from exc

    record = {
        "ts": time.time(), "kind": kind, "model_name": model_name, "provider": provider,
        "task_type": task_type, "project_id": project_id, "session_id": session_id,
        "proposal_id": proposal_id, "option_id": option_id, "option_count": option_count,
        "selected_index": selected_index, "tokens_used": tokens_used,
    }
    path = paths.data_root() / "token_efficiency.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(_FEEDBACK_SCHEMA)
        cursor = db.execute("""
            INSERT INTO efficiency_feedback (
                ts, kind, model_name, provider, task_type, project_id, session_id,
                proposal_id, option_id, option_count, selected_index, tokens_used, metadata_json
            ) VALUES (
                :ts, :kind, :model_name, :provider, :task_type, :project_id, :session_id,
                :proposal_id, :option_id, :option_count, :selected_index, :tokens_used, :metadata_json
            )
        """, {**record, "metadata_json": metadata_json})
        record["id"] = cursor.lastrowid
    return record


def query_adoption_stats(days: int = 30, project_id: str = "") -> dict:
    """按原始提供方与模型汇总反馈，读取空账本时保持空值。"""
    path = paths.data_root() / "token_efficiency.db"
    where, params = _time_filter(days, project_id)
    rows = []
    status = "ok"
    try:
        if path.exists():
            with closing(_readonly(path)) as db:
                rows = list(db.execute(f"""
                    SELECT provider, model_name, kind, COUNT(*) AS count, TOTAL(tokens_used) AS tokens
                    FROM efficiency_feedback {where}
                    GROUP BY provider, model_name, kind
                    ORDER BY provider, model_name, kind
                """, params))
    except (OSError, sqlite3.Error):
        _LOG.exception("采纳反馈读取失败")
        status = "error"

    counts = dict.fromkeys(_KINDS, 0)
    adopted_tokens = 0.0
    models = {}
    for row in rows:
        count = row["count"]
        counts[row["kind"]] += count
        key = (row["provider"], row["model_name"])
        model = models.setdefault(key, {"adopted": 0, "rejected": 0, "tokens": 0.0})
        if row["kind"] == "answer_rejected":
            model["rejected"] += count
        else:
            model["adopted"] += count
            model["tokens"] += row["tokens"]
            adopted_tokens += row["tokens"]

    selected, accepted, rejected = (counts[kind] for kind in _KINDS)
    adopted = selected + accepted
    total = adopted + rejected
    return {
        "status": status, "total_feedback": total, "proposal_selections": selected,
        "accepted_count": accepted, "rejected_count": rejected,
        "adoption_rate_pct": _pct(adopted, total),
        "avg_tokens_per_adoption": _divide(adopted_tokens, adopted),
        "by_model": [
            {
                "provider": provider, "model_name": name, "adopted": row["adopted"], "rejected": row["rejected"],
                "adoption_rate_pct": _pct(row["adopted"], row["adopted"] + row["rejected"]),
                "avg_tokens_per_adoption": _divide(row["tokens"], row["adopted"]),
            }
            for (provider, name), row in models.items()
        ],
    }


@dataclass(frozen=True)
class _QuotaStats:
    calls_ok: int | None = None
    calls_failed: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    total_tokens: int | None = None
    total_chars: int | None = None
    notes_written: int | None = None
    deliverables_written: int | None = None

    @classmethod
    def read(cls, value) -> _QuotaStats:
        if not isinstance(value, dict):
            return cls()
        return cls(**{
            field.name: count
            for field in fields(cls)
            if type(count := value.get(field.name)) is int and 0 <= count <= _SQLITE_INT_MAX
        })

    def reported(self) -> dict:
        return {key: value for key, value in asdict(self).items() if value is not None}


def _timestamp(value) -> float | None:
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value).timestamp()
        if type(value) in (float, int) and math.isfinite(value):
            return float(value)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _quota_metrics(state: dict, stats: _QuotaStats) -> dict:
    start = _timestamp(state.get("window_started_ts"))
    if start is None:
        start = _timestamp(state.get("window_started_at"))
    exhausted = state.get("exhausted_at")
    end = time.time() if exhausted is None else _timestamp(exhausted)
    minutes = (end - start) / 60 if start is not None and end is not None and end > start else None
    if minutes is not None and not math.isfinite(minutes):
        minutes = None
    ok, failed = stats.calls_ok, stats.calls_failed
    inputs, outputs, cached = stats.input_tokens, stats.output_tokens, stats.cache_read_tokens
    total, deliverables = stats.total_tokens, stats.deliverables_written
    burn_rate = _divide(total, minutes) if total is not None else None
    return {
        "effective_call_rate_pct": _pct(ok, ok + failed) if ok is not None and failed is not None else None,
        "cache_hit_rate_pct": _pct(cached, inputs + cached) if inputs is not None and cached is not None else None,
        "output_yield_ratio": outputs / max(inputs, 1) if inputs is not None and outputs is not None else None,
        "tokens_per_deliverable": _divide(total, deliverables) if total is not None else None,
        "burn_rate_tok_per_min": burn_rate if burn_rate is not None and math.isfinite(burn_rate) else None,
    }


def read_quota_window_efficiency(quota_dir: str | Path | None = None) -> dict:
    """读取第一个可识别的守护状态，兼容仅包含部分计数的旧记录。"""
    locations = (
        quota_dir, os.environ.get("RA_QUOTA_WORK_DIR"),
        paths.resource_root() / "docs" / "minimax_quota_work",
        paths.data_root() / "minimax_quota_daemon",
    )
    for location in filter(None, locations):
        try:
            path = Path(location).expanduser()
            if path.name != "STATE.json" or path.is_dir():
                path /= "STATE.json"
            if not path.is_file():
                continue
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RuntimeError, RecursionError):
            continue
        if not isinstance(state, dict) or type(state.get("window_id")) is not int:
            continue
        stats = _QuotaStats.read(state.get("stats"))
        reported = stats.reported()
        if not reported:
            continue
        exhausted_models = state.get("exhausted_models")
        return {
            "available": True, "window_id": state["window_id"],
            "phase": state["phase"] if isinstance(state.get("phase"), str) else None,
            "window_started_at": state["window_started_at"] if isinstance(state.get("window_started_at"), str) else None,
            "stats": reported, "lifetime": _QuotaStats.read(state.get("lifetime")).reported(),
            "exhausted_models": [model for model in exhausted_models if isinstance(model, str)]
            if isinstance(exhausted_models, list) else [],
            **_quota_metrics(state, stats),
        }
    return {"available": False, "reason": "未检测到本地配额守护状态"}


def _read_usage(days: int, project_id: str) -> tuple:
    path = paths.data_root() / "usage_analytics.db"
    try:
        if not path.exists():
            return {}, [], [], [], "ok"
        where, params = _time_filter(days, project_id)
        with closing(_readonly(path)) as db:
            db.execute("BEGIN")
            total = dict(db.execute(
                f"SELECT {_USAGE_COLUMNS}, {_WASTE_COLUMNS} FROM usage_events {where}", params
            ).fetchone())
            if not total["calls"]:
                return total, [], [], [], "ok"
            models = list(db.execute(f"""
                SELECT software_runtime, model_name, {_USAGE_COLUMNS} FROM usage_events {where}
                GROUP BY software_runtime, model_name ORDER BY total_tokens DESC, software_runtime, model_name
            """, params))
            callers = list(db.execute(f"""
                SELECT caller_agent, {_USAGE_COLUMNS} FROM usage_events {where}
                GROUP BY caller_agent ORDER BY total_tokens DESC, caller_agent
            """, params))
            daily = list(db.execute(f"""
                SELECT date(ts, 'unixepoch', 'localtime') AS date, COUNT(*) AS calls,
                       SUM({_TOKENS}) AS total_tokens,
                       SUM(CASE WHEN status = 'ok' THEN {_TOKENS} ELSE 0 END) AS effective_tokens
                FROM usage_events {where} GROUP BY date ORDER BY date
            """, params))
        return total, models, callers, daily, "ok"
    except (OSError, sqlite3.Error):
        _LOG.exception("Token 效率用量读取失败")
        return {}, [], [], [], "error"


def _token_split(row) -> dict:
    total, effective = row["total_tokens"], row["effective_tokens"]
    return {
        "total_tokens": total, "effective_tokens": effective, "wasted_tokens": total - effective,
        "effective_token_ratio_pct": _pct(effective, total),
    }


def _usage_metrics(row) -> dict:
    inputs, outputs, thinking = (row[key] for key in ("input_tokens", "output_tokens", "thinking_tokens"))
    calls, ok = row["calls"], row["ok_calls"]
    return {
        **_token_split(row), "calls": calls, "ok_calls": ok, "calls_failed": calls - ok,
        "input_tokens": inputs, "output_tokens": outputs, "thinking_tokens": thinking,
        "output_to_input_ratio": _divide(outputs, inputs),
        "thinking_overhead_pct": _pct(thinking, outputs + thinking),
        "avg_output_tok_per_sec": _divide(row["ok_output_tokens"], row["ok_latency_ms"] / 1000),
        "exact_measurement_pct": _pct(row["exact_calls"], calls), "success_rate_pct": _pct(ok, calls),
    }


def _score(metrics: dict, productive_calls: int, adoption_rate: float | None) -> dict:
    if not metrics["calls"]:
        return {"score": None, "grade": "N/A", "formula_note": _FORMULA, "summary": _EMPTY_SUMMARY}

    thinking = metrics["thinking_overhead_pct"]
    reasoning = 0 if thinking is None else min(100, 2 * (100 - thinking))
    if metrics["input_tokens"] > 20 * metrics["output_tokens"]:
        reasoning = max(0, reasoning - 20)
    quality = adoption_rate
    if quality is None:
        stability = _pct(productive_calls, metrics["ok_calls"]) or 0
        quality = (metrics["exact_measurement_pct"] + stability) / 2
    score = round(
        0.40 * (metrics["effective_token_ratio_pct"] or 0)
        + 0.20 * metrics["success_rate_pct"] + 0.25 * reasoning + 0.15 * quality
    )
    grade = next(letter for minimum, letter in ((90, "S"), (80, "A"), (65, "B"), (50, "C"), (0, "D"))
                 if score >= minimum)
    basis = "用户采纳率" if adoption_rate is not None else "精确计量率与产出稳定性"
    return {
        "score": score, "grade": grade, "formula_note": _FORMULA,
        "summary": f"共统计 {metrics['calls']} 次调用，其中 {metrics['ok_calls']} 次成功。评分的反馈项采用{basis}。",
    }


def _runtime_key(runtime: str) -> str:
    return usage_analytics._RUNTIME_ALIASES.get(runtime, runtime)


def _model_adoption_rates(models, feedback: list[dict]) -> dict:
    runtimes_by_name: dict[str, set[str]] = {}
    for row in models:
        runtimes_by_name.setdefault(row["model_name"], set()).add(_runtime_key(row["software_runtime"]))
    counts: dict[tuple[str, str], tuple[int, int]] = {}
    for row in feedback:
        name = row["model_name"]
        if not name:
            continue
        runtime = _runtime_key(row["provider"])
        if not runtime:
            candidates = runtimes_by_name.get(name, set())
            if len(candidates) != 1:
                continue
            runtime = next(iter(candidates))
        adopted, total = counts.get((runtime, name), (0, 0))
        counts[runtime, name] = (adopted + row["adopted"], total + row["adopted"] + row["rejected"])
    return {key: _pct(*parts) for key, parts in counts.items()}


def _model_shift(models: list[dict]) -> dict | None:
    if len(models) < 2:
        return None
    heavy = models[0]
    heavy_rate, heavy_speed = heavy["effective_token_ratio_pct"], heavy["avg_output_tok_per_sec"]
    for model in sorted(models[1:], key=lambda row: row["efficiency_score"], reverse=True):
        rate, speed = model["effective_token_ratio_pct"], model["avg_output_tok_per_sec"]
        comparisons = []
        if rate is not None and heavy_rate is not None and rate - heavy_rate >= 15:
            comparisons.append(f"有效 Token 率高 {rate - heavy_rate:.1f} 个百分点")
        if speed is not None and heavy_speed and speed >= 2 * heavy_speed:
            comparisons.append(f"输出速度为 {speed / heavy_speed:.1f} 倍")
        if comparisons:
            candidate = model["model_name"] or "未命名模型"
            current = heavy["model_name"] or "未命名模型"
            return {
                "code": "model_shift_opportunity", "severity": "medium", "title": "试用效率更高的模型",
                "detail": f"相较于消耗最高的 {current}（{heavy['software_label']}），"
                          f"{candidate}（{model['software_label']}）{'，'.join(comparisons)}。先在同类任务中小批量验证。",
                "estimated_saving_pct": None,
            }
    return None


def _recommendations(overview: dict, models: list[dict], adoption: dict, quota: dict) -> list[dict]:
    recommendations: list[dict] = []

    def add(code, severity, title, detail, saving=None):
        recommendations.append({
            "code": code, "severity": severity, "title": title, "detail": detail,
            "estimated_saving_pct": saving,
        })

    total, wasted = overview["total_tokens"], overview["wasted_tokens"]
    inputs, outputs, thinking = (overview[key] for key in ("input_tokens", "output_tokens", "thinking_tokens"))
    calls = overview["calls_total"]
    if total and wasted / total > 0.15:
        breakdown = overview["waste_breakdown"]
        cause = max(breakdown, key=breakdown.__getitem__)
        actions = {
            "error": "先排查错误并限制失败重试",
            "cancelled": "优先用短输出验证方向，减少中途取消",
            "quota_switched": "在额度接近上限时提前切换模型",
        }
        add("high_waste_ratio", "high", "优先处理 Token 浪费",
            f"浪费占 {wasted / total:.1%}，主要来源为{_FAILURES[cause]}（{breakdown[cause]:,} Token）。"
            f"{actions[cause]}。预估按消除这部分消耗计算。", _pct(breakdown[cause], total))
    if calls and thinking > 0.65 * (outputs + thinking) and outputs / calls < 300:
        add("excessive_thinking", "medium", "调低推理档位",
            f"思考占比 {overview['thinking_overhead_pct']:.1f}%，平均输出 {outputs / calls:.0f} Token。"
            "可将推理档位调至 low 或 medium，再对比同类任务。预估假设输出量不变且思考 Token 减半。",
            _pct(thinking / 2, total))
    if outputs and inputs > 15 * outputs:
        add("heavy_input_context", "medium", "缩减输入上下文",
            f"输入是输出的 {inputs / outputs:.1f} 倍。降低检索 Top-K 或清理长会话上下文。"
            "预估按输出量不变且输入缩至输出的 15 倍计算。", _pct(inputs - 15 * outputs, total))
    if adoption["total_feedback"] >= 3 and adoption["adoption_rate_pct"] < 50:
        add("low_adoption_rate", "medium", "提高回答采纳率",
            f"{adoption['total_feedback']} 条反馈的采纳率为 {adoption['adoption_rate_pct']:.1f}%。"
            "试用多方案模式，或将同类任务交给采纳率更高的模型。")
    shift = _model_shift(models)
    if shift:
        recommendations.append(shift)
    cache = quota.get("cache_hit_rate_pct")
    if quota["available"] and cache is not None and cache < 10:
        add("quota_low_cache_hit", "medium", "复用系统提示词前缀",
            f"配额窗口缓存命中率为 {cache:.1f}%。保持系统提示词前缀固定，把每次变化的内容放在后面。")
    if not recommendations and total and overview["usage_status"] == "ok" and adoption["status"] == "ok":
        add("healthy_usage", "info", "当前用量表现平稳", "当前记录未触发效率优化规则，可继续观察后续调用和采纳反馈。")
    return recommendations


def compute_token_efficiency(days: int = 30, project_id: str = "", quota_dir: str | Path | None = None) -> dict:
    """合并调用快照、采纳账本和独立于筛选条件的当前配额窗口。"""
    days = max(1, min(days, 365))
    total, models, callers, daily, status = _read_usage(days, project_id)
    adoption = query_adoption_stats(days, project_id)
    quota = read_quota_window_efficiency(quota_dir)
    overview = _usage_metrics(total or dict.fromkeys((
        "calls", "ok_calls", "input_tokens", "output_tokens", "thinking_tokens", "total_tokens",
        "effective_tokens", "ok_output_tokens", "ok_latency_ms", "exact_calls",
    ), 0))
    score = _score(overview, total.get("productive_calls", 0), adoption["adoption_rate_pct"])
    if status == "error":
        score["summary"] = "暂时无法读取本机调用记录，请稍后刷新。"
    overview["calls_total"] = overview.pop("calls")
    overview["calls_ok"] = overview.pop("ok_calls")
    overview["usage_status"] = status
    overview["waste_breakdown"] = {key: total.get(f"waste_{key}", 0) for key in _FAILURES}

    adoption_rates = _model_adoption_rates(models, adoption["by_model"])
    by_model = []
    for row in models:
        runtime, name = row["software_runtime"], row["model_name"]
        canonical = _runtime_key(runtime)
        metrics = _usage_metrics(row)
        rate = adoption_rates.get((canonical, name))
        by_model.append({
            "software_runtime": runtime, "model_name": name,
            "software_label": usage_analytics.SOFTWARE_LABELS.get(canonical, runtime),
            **metrics, "efficiency_score": _score(metrics, row["productive_calls"], rate)["score"],
            "adoption_rate_pct": rate,
        })
    return {
        "status": "ok", "days": days, "project_id": project_id,
        "overview": overview, "efficiency_score": score, "adoption": adoption, "quota_window": quota,
        "by_model": by_model,
        "by_caller": [
            {"caller_agent": row["caller_agent"],
             "label": usage_analytics.CALLER_LABELS.get(row["caller_agent"], row["caller_agent"]),
             **_usage_metrics(row)}
            for row in callers
        ],
        "daily_trend": [
            {"date": row["date"], "calls": row["calls"], **_token_split(row)}
            for row in daily
        ],
        "recommendations": _recommendations(overview, by_model, adoption, quota),
    }
