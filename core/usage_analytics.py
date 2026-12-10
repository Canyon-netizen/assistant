"""本机模型用量账本。只存调用元数据和计数。"""
from __future__ import annotations

import logging
import math
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from core import paths

_LOG = logging.getLogger(__name__)
_BUSY_TIMEOUT = 0.3
_WRITE_ATTEMPTS = 3
_WRITE_RETRY_DELAY = 0.05
_MAX_TOKENS = 1_000_000_000
_MAX_LATENCY_MS = 86_400_000

SOFTWARE_LABELS = {
    "minimax_code": "MiniMax Code (mcode CLI)",
    "claude_code": "Claude Code (claude CLI)",
    "codex_cli": "Codex CLI (codex)",
    "antigravity_cli": "Antigravity CLI (agy)",
    "pi_cli": "Pi Agent (pi)",
    "hermes_cli": "Hermes Agent (hermes)",
    "anthropic": "Anthropic API",
    "openai": "OpenAI 兼容 API",
    "ollama": "本机 Ollama",
    "llama_cpp": "本机 llama.cpp",
}
CALLER_LABELS = {
    "chat": "科研对话",
    "project_chat": "课题对话参谋",
    "agent_hub:codex_cli": "协同台 · Codex CLI",
    "agent_hub:antigravity_cli": "协同台 · Antigravity CLI",
    "agent_hub:pi_cli": "协同台 · Pi Agent",
    "agent_hub:hermes_cli": "协同台 · Hermes Agent",
    "agent_hub:claude_code": "协同台 · Claude Code",
    "agent_hub:minimax_code": "协同台 · MiniMax Code",
    "workflow": "科研工作流",
    "ideation": "构思红队",
    "matrix": "论文对比矩阵",
}
_RUNTIME_ALIASES = {
    "agy_cli": "antigravity_cli",
    "agy": "antigravity_cli",
    "pi": "pi_cli",
    "hermes": "hermes_cli",
    "mcode_cli": "minimax_code",
    "claude_cli": "claude_code",
    "anthropic_api": "anthropic",
    "openai_api": "openai",
}
_TOKEN_SUM = "input_tokens + output_tokens + thinking_tokens"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_events (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    caller_agent TEXT NOT NULL,
    software_runtime TEXT NOT NULL,
    model_name TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_type TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    thinking_tokens INTEGER NOT NULL,
    usage_source TEXT NOT NULL CHECK (usage_source IN ('exact_api', 'exact_cli_json', 'estimated')),
    latency_ms REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'error', 'cancelled', 'quota_switched'))
);
CREATE INDEX IF NOT EXISTS usage_events_ts ON usage_events(ts);
CREATE INDEX IF NOT EXISTS usage_events_project_ts ON usage_events(project_id, ts);
"""


def estimate_tokens(text: str) -> int:
    """用 CJK 字符和其余字符的比例估计 Token 数。"""
    if not text:
        return 0
    cjk_chars = sum(
        0x3400 <= code <= 0x4DBF or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF or 0x20000 <= code <= 0x323AF
        or 0x3040 <= code <= 0x30FF or 0xAC00 <= code <= 0xD7A3
        for code in map(ord, text)
    )
    return max(1, math.ceil(cjk_chars * 1.3 + (len(text) - cjk_chars) / 4.0))


def _is_write_contention(exc: sqlite3.OperationalError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    # Python 3.10 does not expose SQLite error codes.
    return str(exc).startswith(("database is locked", "database table is locked", "database schema is locked"))


def _write_usage(path: Path, values: tuple) -> None:
    with closing(sqlite3.connect(path, timeout=_BUSY_TIMEOUT)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        # Schema and row commit together. A failed attempt rolls back before retry.
        db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
        db.execute(
            """INSERT INTO usage_events (
                ts, caller_agent, software_runtime, model_name, project_id, task_type,
                input_tokens, output_tokens, thinking_tokens, usage_source, latency_ms, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            values,
        )


def record_usage(
    caller_agent: str,
    software_runtime: str,
    model_name: str,
    project_id: str = "",
    task_type: str = "",
    input_tokens: int = 0,
    output_tokens: int = 0,
    thinking_tokens: int = 0,
    usage_source: str = "estimated",
    latency_ms: float = 0,
    status: str = "ok",
    ts: float | None = None,
) -> None:
    """尽力记录一次调用，存储失败不影响调用方。时间戳为 Unix 秒。"""
    try:
        if os.environ.get("RA_DISABLE_USAGE_ANALYTICS") == "1":
            return
        path = paths.data_root() / "usage_analytics.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        tokens = tuple(min(_MAX_TOKENS, max(0, int(n))) for n in (input_tokens, output_tokens, thinking_tokens))
        try:
            latency = min(_MAX_LATENCY_MS, max(0.0, float(latency_ms)))
        except OverflowError:
            latency = _MAX_LATENCY_MS if latency_ms > 0 else 0.0
        values = (
            time.time() if ts is None else float(ts), caller_agent, software_runtime,
            model_name, project_id, task_type, *tokens, usage_source, latency, status,
        )
        for attempt in range(_WRITE_ATTEMPTS):
            try:
                _write_usage(path, values)
                return
            except sqlite3.OperationalError as exc:
                if attempt == _WRITE_ATTEMPTS - 1 or not _is_write_contention(exc):
                    raise
                time.sleep(_WRITE_RETRY_DELAY)
    except Exception:
        _LOG.exception("本机用量记录写入失败")


def _percentage(part: int, total: int) -> float:
    return round(100 * part / total, 2) if total else 0.0


def _preferences(by_model: list[dict], by_agent: list[dict]) -> dict:
    if not by_model:
        return {
            "top_model": "", "top_software": "", "top_agent": "",
            "summary": "暂无调用记录，完成对话或 Agent 任务后将自动统计你的模型偏好与 Token 分布。",
        }
    model_calls: dict[str, int] = {}
    software_calls: dict[str, int] = {}
    for model in by_model:
        name, label = model["model_name"], model["software_label"]
        model_calls[name] = model_calls.get(name, 0) + model["calls"]
        software_calls[label] = software_calls.get(label, 0) + model["calls"]
    top_model = max(model_calls, key=model_calls.__getitem__)
    top_software = max(software_calls, key=software_calls.__getitem__)
    top_agent = by_agent[0]["label"]
    return {
        "top_model": top_model, "top_software": top_software, "top_agent": top_agent,
        "summary": f"你最常使用的模型是 {top_model or '未命名模型'}，"
                   f"最常通过 {top_software or '未知运行环境'} 调用，"
                   f"其中 {top_agent} 的 Token 用量最高。",
    }


def query_usage_summary(days: int = 30, project_id: str = "", recent_limit: int = 20) -> dict[str, Any]:
    """从同一个只读快照统计指定时间范围和课题的模型用量。"""
    days = max(1, min(365, days))
    recent_limit = max(1, min(100, recent_limit))
    result: dict[str, Any] = {
        "status": "ok", "days": days,
        "totals": dict.fromkeys((
            "calls", "input_tokens", "output_tokens", "thinking_tokens", "total_tokens",
            "exact_calls", "estimated_calls",
        ), 0),
        "by_agent": [], "by_model": [], "by_project": [], "recent": [],
        "preferences": _preferences([], []),
    }
    path = paths.data_root() / "usage_analytics.db"
    if not path.exists():
        return result

    where = "WHERE ts >= ?"
    params: tuple = (time.time() - days * 86400,)
    if project_id:
        where += " AND project_id = ?"
        params += (project_id,)

    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=_BUSY_TIMEOUT)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")

            def rows(columns, suffix="", extra=()):
                return [dict(row) for row in db.execute(
                    f"SELECT {columns} FROM usage_events {where} {suffix}", params + extra
                )]

            token_columns = (
                "SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens, "
                f"SUM(thinking_tokens) AS thinking_tokens, SUM({_TOKEN_SUM}) AS total_tokens"
            )
            totals = rows(
                f"COUNT(*) AS calls, {token_columns}, "
                "SUM(usage_source IN ('exact_api', 'exact_cli_json')) AS exact_calls, "
                "SUM(usage_source = 'estimated') AS estimated_calls"
            )[0]
            if not totals["calls"]:
                return result
            agents = rows(
                f"caller_agent, COUNT(*) AS calls, {token_columns}, "
                "ROUND(AVG(latency_ms), 2) AS avg_latency_ms",
                "GROUP BY caller_agent ORDER BY total_tokens DESC, calls DESC, caller_agent",
            )
            models = rows(
                f"software_runtime, model_name, COUNT(*) AS calls, SUM({_TOKEN_SUM}) AS total_tokens, "
                "ROUND(AVG(status = 'ok'), 4) AS success_rate",
                "GROUP BY software_runtime, model_name "
                "ORDER BY calls DESC, total_tokens DESC, software_runtime, model_name",
            )
            projects = rows(
                f"project_id, COUNT(*) AS calls, SUM({_TOKEN_SUM}) AS total_tokens",
                "AND project_id <> '' GROUP BY project_id ORDER BY total_tokens DESC, project_id",
            )
            recent = rows(
                "ts, caller_agent, software_runtime, model_name, project_id, task_type, "
                f"input_tokens, output_tokens, thinking_tokens, {_TOKEN_SUM} AS total_tokens, "
                "usage_source, latency_ms, status",
                "ORDER BY ts DESC, id DESC LIMIT ?", (recent_limit,),
            )
    except sqlite3.Error:
        _LOG.exception("本机用量记录读取失败")
        return dict(result, status="error")

    for agent in agents:
        caller = agent["caller_agent"]
        agent["label"] = CALLER_LABELS.get(caller, caller)
        agent["share_pct"] = _percentage(agent["total_tokens"], totals["total_tokens"])
    for model in models:
        runtime = model["software_runtime"]
        model["software_label"] = SOFTWARE_LABELS.get(_RUNTIME_ALIASES.get(runtime, runtime), runtime)
        model["share_pct"] = _percentage(model["total_tokens"], totals["total_tokens"])
    return dict(result, totals=totals, by_agent=agents, by_model=models, by_project=projects,
                preferences=_preferences(models, agents), recent=recent)


def clear_usage() -> dict[str, Any]:
    """事务内删除用量记录。空账本无需创建数据库。"""
    path = paths.data_root() / "usage_analytics.db"
    try:
        if not path.exists():
            return {"status": "ok", "deleted": 0}
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=_BUSY_TIMEOUT)) as db, db:
            deleted = db.execute("DELETE FROM usage_events").rowcount
    except sqlite3.Error:
        _LOG.exception("本机用量记录清理失败")
        return {"status": "error", "deleted": 0}
    return {"status": "ok", "deleted": deleted}
