"""首页「今天」只读聚合，各栏独立降级。"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.backend import daily_papers
from app.backend.paper_scans import ScanService, _ACTIVE
from app.backend.tasks import TaskStore
from core.paths import data_path
from mcp_server.state import user_state_of
from router.config import load_config
from router.panel import collect
from workflows.history import RunHistory


def _column(load):
    try:
        return load()
    except Exception as exc:
        return {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}", "items": []}


def _must_read():
    result = daily_papers.load_result()
    if not result:
        return {"status": "ok", "reason": "还没有跑过每日扫描", "items": [], "data_date": None}
    papers = [p for p in result.get("papers", []) if p.get("tier") == "deep" or (
        "tier" not in p and (p.get("analysis") or {}).get("relevance") == "高度相关")]
    reason = ""
    try:
        path = data_path("assistant_state.db")
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
            conn.execute('BEGIN')
            states = user_state_of(conn, [p["id"].removeprefix("arxiv:") for p in papers])
        papers = [p for p in papers if not any(states[p["id"].removeprefix("arxiv:")].get(key)
                                              for key in ("read", "hidden", "not_interested"))]
    except Exception as exc:
        reason = f"未按反馈过滤：{type(exc).__name__}: {exc}"
    items = [{"id": p["id"], "title": p["title"], "url": p.get("url"), "sub": p.get("sub"),
              "why": (p.get("analysis") or {}).get("why"), "tier": p.get("tier"),
              "published": p.get("published"), "version": p.get("version"),
              "reading_depth": p.get("reading_depth")} for p in papers[:5]]
    return {"status": "ok", "reason": reason, "items": items, "data_date": result.get("date")}


def _router_items():
    path = data_path("router", "config.json")
    # 缺配置不能被 load_config 的默认值掩盖成「没有待决定事项」。
    if not path.exists():
        return {"status": "not_configured", "reason": "尚未配置路由器", "items": []}
    result = collect(load_config(path))
    items = []
    for item in result["items"]:
        if item["kind"] == "gate":
            items.append({"title": item["title"], "from": "路由器闸门",
                          "ask": item["question"], "since": item["since"]})
        elif item["kind"] == "status":
            title = Path(item["task_dir"]).name
            if item.get("error"):
                items.append({"title": title, "from": "STATUS 第 4 节",
                              "ask": "读不到：" + item["error"], "since": None})
            else:
                items.extend({"title": title, "from": "STATUS 第 4 节", "ask": line,
                              "since": item.get("status_updated_at")} for line in item["lines"])
    return {"status": "ok", "reason": "", "items": items}


def _tasks():
    store = TaskStore(read_only=True)
    return store.list() if store.path.exists() else []


def _task_reminders():
    items = []
    for task in _tasks():
        overdue = task["status"] == "overdue"
        if overdue or task["notification_stage"] == "upcoming":
            items.append({"title": task["title"], "from": "任务提醒",
                          "ask": "已逾期" if overdue else "即将到期",
                          "since": datetime.fromtimestamp(task["due_at"], timezone.utc).isoformat()})
    return {"status": "ok", "reason": "", "items": items}


def _waiting():
    router = _column(_router_items)
    tasks = _column(_task_reminders)
    sources = {"router": router["status"], "tasks": tasks["status"]}
    status = "unavailable" if "unavailable" in sources.values() else (
        "not_configured" if "not_configured" in sources.values() else "ok")
    reasons = [name + "：" + source["reason"] for name, source in (("路由器", router), ("任务提醒", tasks))
               if source["reason"]]
    return {"status": status, "reason": "；".join(reasons),
            "sources": sources, "items": router["items"] + tasks["items"]}


def _in_progress():
    items = [{"title": task["title"], "where": "任务", "state": "进行中"}
             for task in _tasks() if task["task_status"] == "in_progress"]
    history = RunHistory(read_only=True)
    if history.path.exists():
        items.extend({"title": run["name"], "where": "研究流程", "state": "执行中"}
                     for run in history.list(status="running", limit=10)["runs"])
    scans = ScanService(read_only=True)
    if scans.path.exists():
        job = scans.read()["job"]
        if job and job["state"] in _ACTIVE:
            items.append({"title": "每日论文扫描", "where": "每日发现", "state": "运行中"})
    return {"status": "ok", "reason": "", "items": items}


def _blog_picks():
    from app.backend.blog_api import recommend_blog_posts

    return recommend_blog_posts(limit=4, read_only=True)


def _daily_todos():
    from core.daily_todos import get_today_todo_state
    state = get_today_todo_state(include_completed=True)
    return dict(status="ok", reason="", date=state["date"], items=state["today_todos"],
                recommendations=state["pending_recommendations"], latest_briefing=state["latest_briefing"], settings=state["settings"])


def get_home_today():
    must_read = _column(_must_read)
    must_read.setdefault("data_date", None)
    return {"status": "ok", "generated_at": datetime.now(timezone.utc).isoformat(),
            "daily_todos": _column(_daily_todos), "must_read": must_read, "waiting": _column(_waiting),
            "in_progress": _column(_in_progress), "blog_picks": _column(_blog_picks)}


def register_home_routes(app):
    app.add_api_route('/api/home/today', get_home_today, methods=['GET'])
