"""C-071-2：从真实本地记录生成科研日报/周报，无模型、网络或遥测依赖。

统计对象是保留的会话消息和已记录的任务变更；检索/工作流/反馈尚未接入，
不以推断补齐。读取错误只保留已知部分，归档写入失败不得报生成成功。
"""
from __future__ import annotations

from app.backend.config import _safe_client_error

import asyncio
import json
import logging
import math
import os
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, time as day_time, timedelta
from pathlib import Path

from core.paths import data_root
from app.backend.tasks import TaskStore
logger = logging.getLogger(__name__)

SCOPE = "保留的对话消息、已记录的任务变更与科研工作流终态；不含独立检索、反馈、已删除的对话或早期未登记工作流"
TASK_LABELS = {"created": "创建任务", "completed": "完成任务", "reopened": "重新打开任务",
               "started": "开始任务", "pending": "任务转为待办", "deleted": "删除任务"}


async def run_report_scheduler():
    """独立于网络论文扫描与 C8 模块导入；失败后下一分钟重试。"""
    if os.environ.get("C8_SCHEDULER_ENABLED", "1") == "0":
        return
    while True:
        work = asyncio.create_task(asyncio.to_thread(ReportStore().catch_up))
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            # 取消协程不会停止 to_thread。关服前等待本轮事务完成，避免线程越过 lifespan。
            try:
                await work
            except Exception as _exc:
                logger.debug("Ignored error in app/backend/research_reports.py:40: %s", _exc)
            raise
        except (OSError, sqlite3.Error, ValueError) as exc:
            logging.getLogger(__name__).warning("科研报告自动归档失败：%s: %s", type(exc).__name__, exc)
        await asyncio.sleep(60)


def _period(kind: str, value: str | None, now: float):
    if kind not in ("daily", "weekly"):
        raise ValueError("报告类型须为 daily 或 weekly")
    try:
        start = date.fromisoformat(value) if value else datetime.fromtimestamp(now).date()
        if value and start.isoformat() != value:
            raise ValueError("报告日期须为 YYYY-MM-DD")
    except (TypeError, ValueError) as exc:
        raise ValueError("报告日期须为 YYYY-MM-DD") from exc
    if not 1970 <= start.year <= 2099 or start > datetime.fromtimestamp(now).date():
        raise ValueError("报告日期须在 1970 年至今天之间")
    if kind == "weekly":
        start -= timedelta(days=start.weekday())
    end = start + timedelta(days=1 if kind == "daily" else 7)
    # naive.timestamp 按操作系统的本地时区规则处理 DST，不固定使用今日偏移。
    lo = datetime.combine(start, day_time.min).timestamp()
    hi = datetime.combine(end, day_time.min).timestamp()
    return start, end, lo, hi


def _stamp(value):
    if not isinstance(value, str):
        raise ValueError("消息缺少时间")
    ts = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    if not math.isfinite(ts):
        raise ValueError("消息时间非法")
    return ts


def _load_payload(value):
    try:
        report = json.loads(value)
        required = {"id", "kind", "date", "period_end", "generated_at", "status",
                    "finalized", "summary", "sources"}
        if not isinstance(report, dict) or not required.issubset(report):
            raise ValueError("报告结构非法")
        return report
    except (ValueError, TypeError) as exc:
        raise OSError("归档内容损坏") from exc


def _sessions(root: Path, lo: float, hi: float):
    events, warnings = [], []
    folder = root / "sessions"
    try:
        files = sorted(folder.iterdir())
    except FileNotFoundError:
        return events, warnings, "ok"
    except OSError as exc:
        return events, [_safe_client_error(exc)], "unavailable"
    for path in files:
        if path.suffix != ".json":
            continue
        try:
            session = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(session, dict) or not isinstance(session.get("messages"), list):
                raise ValueError("会话结构非法")
            grouped = {}
            for index, message in enumerate(session["messages"]):
                if not isinstance(message, dict):
                    warnings.append(f"对话 {path.stem} 第 {index + 1} 条消息结构非法")
                    continue
                if message.get("role") not in ("user", "assistant"):
                    continue
                try:
                    ts = _stamp(message.get("ts"))
                except (ValueError, OverflowError, OSError) as exc:
                    warnings.append(f"对话 {path.stem} 无法读取或统计：" + _safe_client_error(exc))
                    continue
                if not lo <= ts < hi:
                    continue
                key = datetime.fromtimestamp(ts).date().isoformat()
                group = grouped.setdefault(key, {"type": "chat", "ref": path.stem,
                    "title": str(session.get("title") or "新对话")[:200], "ts": ts,
                    "date": key, "user_messages": 0, "assistant_messages": 0})
                group[message["role"] + "_messages"] += 1
                group["ts"] = max(group["ts"], ts)
            for group in grouped.values():
                group["text"] = f"{group['title']} · 用户 {group['user_messages']} 条 / 助手 {group['assistant_messages']} 条消息"
                events.append(group)
        except (OSError, ValueError, UnicodeError) as exc:
            warnings.append(f"对话 {path.stem} 无法读取或统计：" + _safe_client_error(exc))
    return events, warnings, "partial" if warnings else "ok"


def _collect(root: Path, lo: float, hi: float):
    events, warnings, session_state = _sessions(root, lo, hi)
    sources = {"sessions": {"state": session_state, "reason": "；".join(warnings[:5])}}
    try:
        task_events, since = TaskStore(root / "tasks.db").activity(lo, hi)
        reason = ""
        if since > lo:
            reason = "旧任务缺少变更历史，仅统计 " + datetime.fromtimestamp(since).isoformat(timespec="seconds") + " 起记录的变更"
            warnings.append(reason)
        sources["tasks"] = {"state": "partial" if reason else "ok", "tracking_since": since, "reason": reason}
        for item in task_events:
            events.append({"type": "task_" + item["kind"], "ref": item["task_id"],
                "title": item["title"], "ts": item["ts"],
                "date": datetime.fromtimestamp(item["ts"]).date().isoformat(),
                "text": TASK_LABELS.get(item["kind"], item["kind"]) + "：" + item["title"]})
    except (OSError, sqlite3.Error) as exc:
        _safe_client_error(exc)
        reason = "任务历史读取失败，请检查本地数据库"
        warnings.append(reason)
        sources["tasks"] = {"state": "unavailable", "reason": reason}
    from workflows.history import RunHistory
    try:
        runs, since = RunHistory(root).activity(lo, hi)
        reason = ""
        if since > lo:
            reason = "工作流历史仅从 " + datetime.fromtimestamp(since).isoformat(timespec="seconds") + " 起登记，早期产物不推断为成功运行"
            warnings.append(reason)
        sources["workflows"] = {"state": "partial" if reason else "ok", "tracking_since": since, "reason": reason}
        labels = {"ok": "执行完成", "partial": "部分完成", "failed": "执行失败", "interrupted": "运行中断"}
        for run in runs:
            events.append({"type": "workflow_" + run["status"], "ref": run["run_id"],
                "title": run["name"], "ts": run["ended_ts"],
                "date": datetime.fromtimestamp(run["ended_ts"]).date().isoformat(),
                "text": "科研工作流" + labels[run["status"]] + "：" + run["name"]})
    except (OSError, sqlite3.Error) as exc:
        _safe_client_error(exc)
        reason = "工作流历史读取失败，请检查本地账本"
        warnings.append(reason)
        sources["workflows"] = {"state": "unavailable", "reason": reason}
    events.sort(key=lambda item: (item["ts"], item["type"], item["ref"]), reverse=True)
    metrics = {
        "conversations": len({e["ref"] for e in events if e["type"] == "chat"}),
        "user_messages": sum(e.get("user_messages", 0) for e in events),
        "assistant_messages": sum(e.get("assistant_messages", 0) for e in events),
        "tasks_created": len({e["ref"] for e in events if e["type"] == "task_created"}),
        "tasks_completed": len({e["ref"] for e in events if e["type"] == "task_completed"}),
        "workflow_runs": len([e for e in events if e["type"].startswith("workflow_")]),
        **{"workflow_" + state: len([e for e in events if e["type"] == "workflow_" + state])
           for state in ("ok", "partial", "failed", "interrupted")},
    }
    if session_state == "unavailable":
        metrics.update(conversations=None, user_messages=None, assistant_messages=None)
    if sources["tasks"]["state"] == "unavailable":
        metrics.update(tasks_created=None, tasks_completed=None)
    if sources["workflows"]["state"] == "unavailable":
        metrics.update({key: None for key in metrics if key.startswith("workflow_")})
    return events, metrics, sources, warnings


class ReportStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root is not None else data_root()
        self.path = self.root / "research_reports.db"

    @contextmanager
    def _connection(self):
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS research_reports (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, period_start TEXT NOT NULL,
                generated_at REAL NOT NULL, finalized INTEGER NOT NULL, payload TEXT NOT NULL
            )""")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def generate(self, kind="daily", value=None, *, now=None):
        now = time.time() if now is None else now
        start, end, lo, hi = _period(kind, value, now)
        events, metrics, sources, warnings = _collect(self.root, lo, min(hi, now + 0.000001))
        finalized = now >= hi
        known = lambda value: "未知" if value is None else str(value)
        messages = (metrics["user_messages"] + metrics["assistant_messages"]
                    if metrics["user_messages"] is not None else None)
        report = {"id": f"{kind}:{start.isoformat()}", "kind": kind,
            "date": start.isoformat(), "week_start": start.isoformat() if kind == "weekly" else None,
            "period_start": start.isoformat(), "period_end": (end - timedelta(days=1)).isoformat(),
            "timezone": datetime.fromtimestamp(lo).astimezone().tzname(),
            "generated_at": now, "finalized": finalized, "scope": SCOPE,
            "status": "partial" if warnings else "ok", "module_status": "ok",
            "data_available": True, "sources": sources, "warnings": warnings[:20],
            "warning_count": len(warnings), "metrics": metrics,
            "total_items": len(events), "days": len({e["date"] for e in events}),
            "by_type": dict(Counter(e["type"] for e in events)),
            "events": events, "items": [e["type"] + ": " + e["text"] for e in events],
            "summary": f"已记录对话 {known(metrics['conversations'])} 个、消息 {known(messages)} 条、完成任务 {known(metrics['tasks_completed'])} 个、科研运行 {known(metrics['workflow_runs'])} 次",
            "comparison": None}
        if kind == "weekly" and finalized:
            previous = start - timedelta(days=7)
            prev_lo = datetime.combine(previous, day_time.min).timestamp()
            _, prev_metrics, prev_sources, prev_warnings = _collect(self.root, prev_lo, lo)
            # 两边覆盖完整才能谈增减；历史缺口不能被零填充。
            complete = not warnings and not prev_warnings
            report["comparison"] = {"period_start": previous.isoformat(),
                "status": "ok" if complete else "unavailable",
                "reason": "" if complete else "本周或上周记录不完整，不能计算增减",
                "sources": prev_sources, "metrics": prev_metrics if complete else None,
                "delta": {k: metrics[k] - prev_metrics[k] for k in metrics} if complete else None}
        elif kind == "weekly":
            report["comparison"] = {"status": "unavailable", "reason": "本周尚未结束，完整周之间的比较待周一生成"}
        with self._connection() as conn:
            conn.execute("""INSERT INTO research_reports VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET generated_at=excluded.generated_at,
                finalized=excluded.finalized, payload=excluded.payload""", (
                    report["id"], kind, start.isoformat(), now, int(finalized),
                    json.dumps(report, ensure_ascii=False)))
        return report

    def view(self, kind="daily", value=None):
        """已结束期间优先读取归档；当前期间刷新真实快照。"""
        start, _, _, hi = _period(kind, value, time.time())
        if time.time() >= hi:
            try:
                saved = self.get(f"{kind}:{start.isoformat()}")
                if self._reusable(saved):
                    return saved
            except KeyError:
                pass
        return self.generate(kind, value)

    def history(self, kind="daily"):
        if kind not in ("daily", "weekly"):
            raise ValueError("报告类型须为 daily 或 weekly")
        with self._connection() as conn:
            rows = conn.execute("SELECT payload FROM research_reports WHERE kind=? ORDER BY period_start DESC LIMIT 100", (kind,)).fetchall()
        reports = [_load_payload(row[0]) for row in rows]
        return [{k: report[k] for k in ("id", "date", "period_end", "generated_at", "status", "finalized", "summary")} for report in reports]

    def get(self, report_id):
        with self._connection() as conn:
            row = conn.execute("SELECT payload FROM research_reports WHERE id=?", (report_id,)).fetchone()
        if row is None:
            raise KeyError(report_id)
        return _load_payload(row[0])

    def catch_up(self, *, now=None):
        """启动及每分钟补最近已结束的日/周；成功归档后重启不重复生成。

        先生成的空快照、读取失败的部分报告不能阻止下一轮重试。
        """
        now = time.time() if now is None else now
        today = datetime.fromtimestamp(now).date()
        periods = [("daily", today - timedelta(days=1)),
                   ("weekly", today - timedelta(days=today.weekday() + 7))]
        generated = []
        for kind, start in periods:
            try:
                saved = self.get(f"{kind}:{start.isoformat()}")
                if self._reusable(saved):
                    continue
            except KeyError:
                pass
            generated.append(self.generate(kind, start.isoformat(), now=now))
        return generated

    @staticmethod
    def _reusable(saved):
        sources = saved.get("sources") or {}
        sessions = sources.get("sessions") or {}
        return (bool(saved.get("finalized"))
                and saved.get("status") != "partial"
                and sessions.get("state") == "ok"
                and all((s or {}).get("state") not in ("unavailable", "partial")
                        for s in sources.values()))


def _markdown(report, *, template=None, data_dir=None):
    from core.format_templates import get_template, render_sections
    tpl = template or get_template('research_report', data_dir)
    if template is not None or tpl.get('customized') or tpl.get('preset_id') != 'standard':
        comparison = report.get('comparison')
        contents = dict(overview=report['summary'] + '\n\n统计范围：' + report['scope'] + '\n状态：' + report['status'] + ('（期间已结束）' if report['finalized'] else '（期间尚未结束）'),
            warnings='\n'.join('- ' + w for w in report['warnings']),
            events='\n'.join('- ' + e['date'] + ' · ' + e['text'].replace('\n',' ') for e in report['events']),
            comparison=(json.dumps(comparison['delta'],ensure_ascii=False) if comparison['status']=='ok' else comparison['reason']) if comparison else '')
        return render_sections(tpl, contents, dict(report,kind_label='日报' if report['kind']=='daily' else '周报'))

    lines = [f"# 科研{'日报' if report['kind'] == 'daily' else '周报'} · {report['period_start']} 至 {report['period_end']}",
        "", report["summary"], "", "统计范围：" + report["scope"],
        "", "状态：" + report["status"] + ("（期间已结束）" if report["finalized"] else "（期间尚未结束）"), ""]
    lines += ["- " + warning.replace("\n", " ") for warning in report["warnings"]]
    lines += ["", "## 已记录活动", ""]
    lines += ["- " + e["date"] + " · " + e["text"].replace("\n", " ") for e in report["events"]]
    if not report["events"]:
        lines.append("没有已记录活动。" if report["status"] == "ok" else "可读记录中没有活动，来源不完整。")
    comparison = report.get("comparison")
    if comparison:
        lines += ["", "## 与上一完整周比较", ""]
        lines += [json.dumps(comparison["delta"], ensure_ascii=False)] if comparison["status"] == "ok" else [comparison["reason"]]
    return "\n".join(lines) + "\n"


def register_report_routes(app):
    from fastapi import HTTPException
    from fastapi.responses import Response

    def run(operation):
        try:
            return operation(ReportStore())
        except ValueError as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, "报告不存在") from exc
        except (OSError, sqlite3.Error) as exc:
            _safe_client_error(exc)
            raise HTTPException(503, "归档内容损坏" if exc.args == ("归档内容损坏",) else "报告存储不可用") from exc

    @app.get("/api/proactive/daily-report")
    def get_daily_report(date: str | None = None):
        return run(lambda store: store.view("daily", date))

    @app.post("/api/proactive/daily-report/generate")
    def regenerate_daily_report(date: str | None = None):
        return run(lambda store: store.generate("daily", date))

    @app.get("/api/proactive/weekly-report")
    def get_weekly_report(date: str | None = None):
        return run(lambda store: store.view("weekly", date))

    @app.get("/api/proactive/reports")
    def report_history(kind: str = "daily"):
        return run(lambda store: {"status": "ok", "reports": store.history(kind)})

    @app.get("/api/proactive/reports/{report_id}/download")
    def download_report(report_id: str):
        report = run(lambda store: store.get(report_id))
        return Response(_markdown(report), media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{report["kind"]}-{report["date"]}.md"'})
