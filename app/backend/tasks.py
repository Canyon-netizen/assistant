"""C-074-2：用户科研任务的持久化与应用内提醒。

任务库独立于论文库，路径始终跟随 core.paths.data_path。提醒由打开的
前端每分钟查询；GET 不确认投递，只有实际显示或用户确认后的 POST 才落盘。
提前提醒与截止提醒分别记账，确认提醒不代表任务完成。
"""
from __future__ import annotations

import math
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from core.paths import data_path
from app.backend.paper_tasks import TaskSourceError, reference, fingerprint


class TaskConflict(ValueError):
    """任务已变化，当前提醒不能再确认。"""


def _deadline(value: Any) -> float:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("截止时间必须包含时区")
            value = parsed.timestamp()
        except (ValueError, OverflowError, OSError) as exc:
            raise ValueError("截止时间须为 Unix 秒或包含时区的 ISO 日期") from exc
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("截止时间须为 Unix 秒或包含时区的 ISO 日期")
    try:
        value = float(value)
    except OverflowError as exc:
        raise ValueError("截止时间超出支持范围") from exc
    if not math.isfinite(value) or not 0 < value < 4102444800:
        raise ValueError("截止时间须在 1970 至 2100 年之间")
    return value


def _fields(body: Dict[str, Any], *, creating: bool = False) -> Dict[str, Any]:
    allowed = {"title", "due_at", "status", "remind_before_minutes"} | ({"source", "request_id"} if creating else set())
    if set(body) - allowed:
        raise ValueError("不支持的任务字段：" + ", ".join(sorted(set(body) - allowed)))
    if creating and not {"title", "due_at"}.issubset(body):
        raise ValueError("请提供任务名称和截止时间")
    if not body:
        raise ValueError("没有提供要修改的任务字段")
    out = dict(body)
    if 'source' in out:
        out['source'] = reference(out['source'])
        if 'request_id' not in out:
            raise ValueError('论文任务须携带固定 request_id，以便确认或重试保存')
    if 'request_id' in out and (not isinstance(out['request_id'], str) or not re.fullmatch(r'[a-f0-9]{32}', out['request_id'])):
        raise ValueError('request_id 须为 32 位小写十六进制请求号')
    if "title" in out:
        title = out["title"]
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 300:
            raise ValueError("任务名称须为 1 至 300 个字符")
        out["title"] = title.strip()
    if "due_at" in out:
        out["due_at"] = _deadline(out["due_at"])
    if "status" in out and out["status"] not in ("pending", "in_progress", "completed"):
        raise ValueError("任务状态须为 pending、in_progress 或 completed")
    if "remind_before_minutes" in out:
        lead = out["remind_before_minutes"]
        if isinstance(lead, bool) or not isinstance(lead, int) or not 0 <= lead <= 10080:
            raise ValueError("提前提醒须为 0 至 10080 分钟的整数")
    return out


def _display(row: sqlite3.Row, now: float) -> Dict[str, Any]:
    task = dict(row)
    stage = None
    if task["status"] != "completed":
        if task["due_at"] <= now:
            stage = "overdue"
        elif task["due_at"] - task["remind_before_minutes"] * 60 <= now:
            stage = "upcoming"
    task["task_status"] = task["status"]
    if stage == "overdue":
        task["status"] = "overdue"
    task["notification_stage"] = stage
    task["reminded"] = bool(task["overdue_ack"] if stage == "overdue" else
                            task["upcoming_ack"] if stage == "upcoming" else False)
    task.pop("upcoming_ack")
    task.pop("overdue_ack")
    return task


class TaskStore:
    """每次操作开关连接，SQLite 事务保护并发修改，不缓存进程级任务状态。"""

    def __init__(self, path: Optional[Path] = None, *, read_only: bool = False):
        self.path = Path(path) if path is not None else data_path("tasks.db")
        self.read_only = read_only

    @contextmanager
    def _connection(self):
        if self.read_only:
            # 首页只读已有结构，不迁移、不确认提醒。
            conn = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
            finally:
                conn.close()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            # 两个冷启动读请求也会迁移：先取得 SQLite 写事务，
            # 再查结构和新增列，避免另一进程读到同一个旧结构。
            conn.execute("BEGIN IMMEDIATE")
            existed = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'research_tasks'").fetchone()
            conn.execute("""CREATE TABLE IF NOT EXISTS research_tasks (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, due_at REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                remind_before_minutes INTEGER NOT NULL DEFAULT 60,
                upcoming_ack INTEGER NOT NULL DEFAULT 0,
                overdue_ack INTEGER NOT NULL DEFAULT 0,
                revision INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL, updated_at REAL NOT NULL
            )""")
            # 同库事务记录真实变更，旧任务的 updated_at 不能冒充完成时间。
            conn.execute("""CREATE TABLE IF NOT EXISTS task_events (
                id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, title TEXT NOT NULL,
                kind TEXT NOT NULL, ts REAL NOT NULL
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS task_events_ts ON task_events(ts)")
            conn.execute("""CREATE TABLE IF NOT EXISTS task_mobile_reminders (
                task_id TEXT NOT NULL, revision INTEGER NOT NULL, stage TEXT NOT NULL,
                started_at REAL NOT NULL, finished_at REAL,
                state TEXT NOT NULL CHECK(state IN ('sending', 'delivered', 'unconfirmed')),
                sent INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(task_id, revision, stage)
            )""")
            conn.execute("CREATE TABLE IF NOT EXISTS task_history_meta (key TEXT PRIMARY KEY, value REAL)")
            # 与真实任务和变更同库事务；删除任务后仍保留回执，不能重试复活。
            conn.execute('CREATE TABLE IF NOT EXISTS task_create_requests (request_id TEXT PRIMARY KEY, request_hash TEXT NOT NULL, task_id TEXT NOT NULL, source_expected INTEGER NOT NULL)')
            conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS task_create_requests_tid ON task_create_requests(task_id)')
            if 'plan_expected' not in {r[1] for r in conn.execute('PRAGMA table_info(task_create_requests)')}:
                conn.execute('ALTER TABLE task_create_requests ADD COLUMN plan_expected INTEGER NOT NULL DEFAULT 0')
            conn.execute('CREATE TABLE IF NOT EXISTS task_plan_sources (task_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)')
            conn.execute('CREATE TABLE IF NOT EXISTS task_paper_sources (task_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)')
            from app.backend.task_reviews import migrate
            migrate(conn)
            conn.execute("INSERT OR IGNORE INTO task_history_meta VALUES ('tracking_since', ?)",
                         (time.time() if existed else 0,))
            conn.commit()
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list(self, *, include_completed: bool = False, now: Optional[float] = None):
        now = time.time() if now is None else now
        with self._connection() as conn:
            where = "" if include_completed else "WHERE status != 'completed'"
            rows = conn.execute(
                f"SELECT * FROM research_tasks {where} "
                "ORDER BY (status = 'completed'), due_at, created_at, id").fetchall()
            return [self._task(conn, row, now) for row in rows]

    def due(self, *, now: Optional[float] = None):
        return [task for task in self.list(now=now)
                if task["notification_stage"] and not task["reminded"]]

    def claim_mobile_reminder(self, task_id, revision, stage, *, now=None):
        now = time.time() if now is None else now
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM research_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None or row["revision"] != revision:
                return None
            current = _display(row, now)
            if stage not in ("upcoming", "overdue") or current["notification_stage"] != stage:
                return None
            claimed = conn.execute("""
                INSERT INTO task_mobile_reminders(task_id, revision, stage, started_at, state)
                VALUES (?, ?, ?, ?, 'sending') ON CONFLICT(task_id, revision, stage) DO NOTHING
            """, (task_id, revision, stage, now)).rowcount
            return current if claimed else None

    def finish_mobile_reminder(self, task_id, revision, stage, sent):
        with self._connection() as conn:
            outcome = "delivered" if sent > 0 else "unconfirmed"
            conn.execute("""
                UPDATE task_mobile_reminders SET state=?, sent=?, finished_at=?
                WHERE task_id=? AND revision=? AND stage=? AND state='sending'
            """, (outcome, sent, time.time(), task_id, revision, stage))

    def latest_mobile_reminders(self, task_ids):
        wanted = set(task_ids)
        if not wanted:
            return {}
        latest = {}
        with self._connection() as conn:
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE name='task_mobile_reminders'").fetchone()
            if table is None:
                return latest
            for row in conn.execute("""
                SELECT m.task_id, m.state, m.stage, m.started_at, m.finished_at, m.sent
                FROM task_mobile_reminders AS m JOIN research_tasks AS t
                    ON t.id=m.task_id AND t.revision=m.revision
                ORDER BY m.started_at DESC, m.task_id, m.stage
            """):
                if row["task_id"] in wanted:
                    latest.setdefault(row["task_id"], {name: row[name] for name in
                                      ("state", "stage", "started_at", "finished_at", "sent")})
        return latest

    def get(self, tid):
        with self._connection() as conn:
            row = conn.execute('SELECT * FROM research_tasks WHERE id=?', (tid,)).fetchone()
            if row is None:
                raise KeyError(tid)
            return self._task(conn, row, time.time())

    def create(self, body: Dict[str, Any]):
        # 无效输入不创建或迁移数据库；事务内复用入口也独立核验。
        _fields(body, creating=True)
        with self._connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            return self._create_in_transaction(conn, body)

    def _create_in_transaction(self, conn, body):
        """复用创建契约；课题计划的同事务受理也走真实任务和事件账本。"""
        if not conn.in_transaction:
            raise ValueError('任务创建须在明确的事务中执行')
        fields = _fields(body, creating=True)
        request_id = fields.pop('request_id', None)
        digest = fingerprint(fields)
        now, tid = time.time(), uuid.uuid4().hex
        if request_id:
            receipt = self._request(conn, request_id)
            if receipt:
                if receipt['request_hash'] != digest:
                    raise TaskConflict('该创建请求的内容已不同，本次没有新建任务')
                return self._existing_request(conn, receipt, now)
        source_ref = fields.pop('source', None)
        source = None
        if source_ref:
            from app.backend.paper_tasks import resolve
            source = resolve(source_ref)
        conn.execute("""INSERT INTO research_tasks
            (id, title, due_at, status, remind_before_minutes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)""", (
                tid, fields["title"], fields["due_at"], fields.get("status", "pending"),
                fields.get("remind_before_minutes", 60), now, now))
        if source:
            conn.execute('INSERT INTO task_paper_sources VALUES (?,?)', (tid, json.dumps(source, ensure_ascii=False)))
        if request_id:
            conn.execute('INSERT INTO task_create_requests (request_id,request_hash,task_id,source_expected) VALUES (?,?,?,?)', (request_id, digest, tid, int(source is not None)))
        row = conn.execute("SELECT * FROM research_tasks WHERE id = ?", (tid,)).fetchone()
        self._event(conn, row, "created", now)
        if row["status"] == "completed":
            self._event(conn, row, "completed", now)
        return self._task(conn, row, now)

    def update(self, tid: str, body: Dict[str, Any]):
        fields = _fields(body)
        now = time.time()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM research_tasks WHERE id = ?", (tid,)).fetchone()
            if row is None:
                raise KeyError(tid)
            previous_status = row["status"]
            # 时间/提前量改变或重新打开：旧通知不再能代表新安排。
            reset = any(k in fields and fields[k] != row[k]
                        for k in ("due_at", "remind_before_minutes"))
            reset = reset or (row["status"] == "completed"
                              and fields.get("status", "completed") != "completed")
            if reset:
                fields.update(upcoming_ack=0, overdue_ack=0, revision=row["revision"] + 1)
            fields["updated_at"] = now
            assignments = ", ".join(f"{key} = ?" for key in fields)
            conn.execute(f"UPDATE research_tasks SET {assignments} WHERE id = ?",
                         (*fields.values(), tid))
            row = conn.execute("SELECT * FROM research_tasks WHERE id = ?", (tid,)).fetchone()
            if row["status"] != previous_status:
                kind = "completed" if row["status"] == "completed" else "reopened" if previous_status == "completed" else "started" if row["status"] == "in_progress" else "pending"
                self._event(conn, row, kind, now)
            return self._task(conn, row, now)

    @staticmethod
    def _request(conn, request_id):
        row = conn.execute('SELECT * FROM task_create_requests WHERE request_id=?', (request_id,)).fetchone()
        if row is None:
            return None
        receipt = dict(row)
        if (not isinstance(receipt['request_hash'], str) or not re.fullmatch(r'[a-f0-9]{64}', receipt['request_hash'])
                or not isinstance(receipt['task_id'], str) or not re.fullmatch(r'[a-f0-9]{32}', receipt['task_id'])
                or type(receipt['source_expected']) is not int or receipt['source_expected'] not in (0,1)
                or type(receipt['plan_expected']) is not int or receipt['plan_expected'] not in (0,1)):
            raise TaskSourceError('创建请求记录无法判读，不能重复创建')
        return receipt

    def _task(self, conn, row, now):
        from app.backend.paper_tasks import read
        task = _display(row, now)
        receipt_row = conn.execute('SELECT request_id FROM task_create_requests WHERE task_id=?', (row['id'],)).fetchone()
        receipt = self._request(conn, receipt_row[0]) if receipt_row else None
        task['request_id'] = receipt_row[0] if receipt_row else None
        task.update(read(conn, row['id'], expected=bool(receipt and receipt['source_expected'])))
        from app.backend.research_plan_contract import read_task_plan
        task.update(read_task_plan(conn, row['id'], expected=bool(receipt and receipt['plan_expected'])))
        from app.backend.task_reviews import read_summary
        task.update(read_summary(conn, row['id'], row['review_revision']))
        return task

    def _existing_request(self, conn, receipt, now):
        row = conn.execute('SELECT * FROM research_tasks WHERE id=?', (receipt['task_id'],)).fetchone()
        if row is None:
            raise TaskConflict('该请求关联任务已删除；本次未重新创建')
        return self._task(conn, row, now)

    def request(self, request_id):
        if not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9]{32}', request_id):
            raise ValueError('request_id 须为 32 位小写十六进制请求号')
        with self._connection() as conn:
            receipt = self._request(conn, request_id)
            if receipt is None:
                raise KeyError(request_id)
            return self._existing_request(conn, receipt, time.time())

    def source(self, tid):
        from app.backend.paper_tasks import availability
        with self._connection() as conn:
            row = conn.execute('SELECT * FROM research_tasks WHERE id=?', (tid,)).fetchone()
            if row is None:
                raise KeyError(tid)
            task = self._task(conn, row, time.time())
        source = task['source']
        result = {'status': 'ok', 'task_id': tid, 'source': source, 'archive_status': 'none', 'reason': task['source_reason'], 'job': None}
        if task['source_status'] == 'unavailable':
            result['archive_status'] = 'unavailable'
        elif source:
            result.update(availability(source))
        return result

    def acknowledge(self, tid: str, body: Optional[Dict[str, Any]] = None):
        body = body or {}
        if set(body) - {"stage", "due_at", "remind_before_minutes", "revision"}:
            raise ValueError("不支持的提醒确认字段")
        now = time.time()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM research_tasks WHERE id = ?", (tid,)).fetchone()
            if row is None:
                raise KeyError(tid)
            task = _display(row, now)
            if "revision" in body and body["revision"] != row["revision"]:
                raise TaskConflict("任务安排已变化，请刷新任务")
            stage = body.get("stage", task["notification_stage"])
            if stage not in ("upcoming", "overdue") or stage != task["notification_stage"]:
                raise TaskConflict("提醒阶段已变化，请刷新任务")
            if "due_at" in body and _deadline(body["due_at"]) != row["due_at"]:
                raise TaskConflict("截止时间已修改，请刷新任务")
            if ("remind_before_minutes" in body
                    and body["remind_before_minutes"] != row["remind_before_minutes"]):
                raise TaskConflict("提前提醒时间已修改，请刷新任务")
            column = "upcoming_ack" if stage == "upcoming" else "overdue_ack"
            conn.execute(f"UPDATE research_tasks SET {column} = 1, updated_at = ? WHERE id = ?",
                         (now, tid))
        return {"status": "ok", "acknowledged": True, "task_id": tid, "stage": stage}

    def delete(self, tid: str):
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM research_tasks WHERE id = ?", (tid,)).fetchone()
            if row is None:
                raise KeyError(tid)
            self._event(conn, row, "deleted", time.time())
            if conn.execute("DELETE FROM research_tasks WHERE id = ?", (tid,)).rowcount != 1:
                raise KeyError(tid)
        return {"status": "ok", "deleted": True, "task_id": tid}

    @staticmethod
    def _event(conn, row, kind, ts):
        conn.execute("INSERT INTO task_events (task_id, title, kind, ts) VALUES (?, ?, ?, ?)",
                     (row["id"], row["title"], kind, ts))

    def activity(self, start: float, end: float):
        """已记录的变更与历史起点；删除任务不删除这份真实变更记录。"""
        with self._connection() as conn:
            since = conn.execute("SELECT value FROM task_history_meta WHERE key = 'tracking_since'").fetchone()[0]
            rows = conn.execute("SELECT * FROM task_events WHERE ts >= ? AND ts < ? ORDER BY ts, id",
                                (start, end)).fetchall()
            from app.backend.paper_tasks import read
            events = []
            for row in rows:
                item = dict(row)
                receipt = conn.execute('SELECT source_expected FROM task_create_requests WHERE task_id=?', (row['task_id'],)).fetchone()
                item.update(read(conn, row['task_id'], expected=bool(receipt and receipt[0])))
                events.append(item)
        return events, since


def _create_task_conversation(task, body):
    from app.backend.research_projects import ProjectStore, identifier
    from app.backend.session import get_store

    if set(body) - {"request_id", "project_id"}:
        raise ValueError("新建任务对话仅支持 request_id 和可选的 project_id")
    request_id = identifier(body.get("request_id"))
    binding = None
    if "project_id" in body:
        pid = identifier(body["project_id"])
        project = ProjectStore().get(pid)
        if project["status"] != "active" or not any(link["task_id"] == task["id"] for link in project["tasks"]):
            raise TaskConflict("任务与当前项目的关联已变更")
        binding = {"id": pid, "title_at_bind": project["title"]}

    sessions = get_store()
    with sessions._lock:
        path = sessions._path(request_id)
        if path is None or path.is_symlink():
            raise OSError("会话路径不可用")
        if path.exists():
            existing = sessions.load(request_id)
            if existing is None or existing.get("id") != request_id or not isinstance(existing.get("messages"), list):
                raise OSError("已有会话无法读取")
            previous = existing.get("research_project")
            previous_id = previous.get("id", "") if isinstance(previous, dict) else ""
            if (existing.get("task_chat_origin") != task["id"]
                    or previous_id != (binding or {}).get("id", "")):
                raise TaskConflict("请求号已用于其他对话")
            return existing
        session = sessions.create(
            title="任务 · " + task["title"], session_id=request_id,
            research_project=binding, task_origin=task["id"],
        )
        if session is None:
            raise OSError("任务对话保存失败")
        return session


def register_task_routes(app) -> None:
    """保留 C8 任务端点；所有读写失败明确报错，无演示数据兜底。"""
    from fastapi import Depends, HTTPException
    from app.backend.security import require_local_origin

    def run(operation):
        try:
            return operation(TaskStore())
        except TaskConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from exc
        except (OSError, sqlite3.Error, TaskSourceError) as exc:
            raise HTTPException(503, "任务存储不可用：%s: %s" %
                                (type(exc).__name__, exc)) from exc

    @app.get("/api/proactive/task-reminders")
    def list_tasks(include_completed: bool = False):
        return run(lambda store: {"status": "ok", "tasks": store.list(
            include_completed=include_completed), "notification_mode": "in_app"})

    @app.get("/api/proactive/task-reminders/due")
    def due_tasks():
        return run(lambda store: {"status": "ok", "tasks": store.due(),
                                  "notification_mode": "in_app"})

    @app.post("/api/proactive/task-reminders", status_code=201)
    def create_task(body: Dict[str, Any]):
        return run(lambda store: {"status": "ok", "task": store.create(body)})

    @app.get('/api/proactive/task-reminders/requests/{request_id}')
    def read_request(request_id: str):
        return run(lambda store: {'status': 'ok', 'task': store.request(request_id)})

    @app.get('/api/proactive/task-reminders/{task_id}/source')
    def read_source(task_id: str):
        return run(lambda store: store.source(task_id))

    @app.get('/api/proactive/task-reminders/{task_id}/runs')
    def task_runs(task_id: str, limit: int = 20, offset: int = 0):
        from workflows.history import RunHistory
        def read(store):
            store.get(task_id)
            return {'status':'ok','task_id':task_id, **RunHistory().for_task(task_id, limit=limit, offset=offset)}
        return run(read)

    conversations = '/api/proactive/task-reminders/{task_id}/conversations'

    @app.get(conversations)
    def task_conversations(task_id: str, limit: int = 100, offset: int = 0):
        from app.backend.session import get_store

        def read(store):
            task = store.get(task_id)
            start = max(0, offset)
            rows, total, _ = get_store().list(task_id=task_id, limit=limit, offset=start, include_total=True)
            return {"status": "ok", "task_id": task_id, "title": task["title"],
                    "sessions": rows, "next_offset": start + len(rows) if start + len(rows) < total else None}

        return run(read)

    @app.post(conversations, dependencies=[Depends(require_local_origin)])
    def create_task_conversation(task_id: str, body: Dict[str, Any]):
        return run(lambda store: {"status": "ok", "session": _create_task_conversation(store.get(task_id), body)})

    @app.put(conversations + '/{session_id}', dependencies=[Depends(require_local_origin)])
    def link_task_conversation(task_id: str, session_id: str):
        return change_task_link(task_id, session_id, True)

    @app.delete(conversations + '/{session_id}', dependencies=[Depends(require_local_origin)])
    def unlink_task_conversation(task_id: str, session_id: str):
        return change_task_link(task_id, session_id, False)

    def change_task_link(task_id, session_id, linked):
        from app.backend.session import get_store

        def change(store):
            store.get(task_id)
            get_store().set_task_link(session_id, task_id, linked)
            return {"status": "ok", "task_id": task_id, "session_id": session_id, "linked": linked}

        return run(change)

    @app.get('/api/proactive/task-reminders/{task_id}')
    def read_task(task_id: str):
        return run(lambda store: {'status':'ok','task':store.get(task_id)})

    @app.patch("/api/proactive/task-reminders/{task_id}", dependencies=[Depends(require_local_origin)])
    def update_task(task_id: str, body: Dict[str, Any]):
        return run(lambda store: {"status": "ok", "task": store.update(task_id, body)})

    @app.post("/api/proactive/task-reminders/{task_id}/ack")
    def acknowledge_task(task_id: str, body: Optional[Dict[str, Any]] = None):
        return run(lambda store: store.acknowledge(task_id, body))

    @app.delete("/api/proactive/task-reminders/{task_id}")
    def delete_task(task_id: str):
        return run(lambda store: store.delete(task_id))
