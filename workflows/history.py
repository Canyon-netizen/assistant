"""本地科研运行账本：默认仅状态/产物引用；显式启用时保存有界节点值预览。

桌面应用只有一个后端进程。应用启动时把前一进程的未结束记录标为中断；
读历史不启动模型或重跑工作流。时间存 Unix 秒，记录写入原子提交。
"""
from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from core.paths import data_root

OWNER = uuid.uuid4().hex
TERMINAL = {"ok", "partial", "failed", "interrupted"}
WORKFLOW_RESTART_INTERRUPTED = "上次应用退出时运行未结束；本次没有自动重跑，已保存的步骤产物仍可查看"
logger = logging.getLogger(__name__)


def history_unavailable_reason(exc: Exception) -> str:
    """Return an actionable message without exposing storage diagnostics."""
    logger.warning("工作流运行记录不可用（%s）", type(exc).__name__)
    sqlite_code = getattr(exc, "sqlite_errorcode", None)
    sqlite_readonly = isinstance(exc, sqlite3.OperationalError) and (
        (isinstance(sqlite_code, int) and (sqlite_code & 0xFF) == sqlite3.SQLITE_READONLY)
        # Python 3.10 does not attach SQLite result codes to exceptions.
        or (sqlite_code is None and exc.args == ("attempt to write a readonly database",))
    )
    if sqlite_readonly or (isinstance(exc, OSError) and exc.errno == errno.EROFS):
        return "运行历史存储为只读。请检查应用数据目录和数据库的写入权限。"
    return "运行历史暂不可用。请检查应用数据目录与本地存储状态。"


class RunConflict(ValueError):
    """运行 ID 已被使用，不能覆盖另一次科研运行。"""


def validate_run_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", value):
        raise ValueError("运行 ID 须为 1 至 160 位字母、数字、下划线、点或短横线")
    return value


def _payload(value):
    try:
        data = json.loads(value)
        if not isinstance(data, dict) or not {"run_id", "status", "steps", "name"}.issubset(data):
            raise ValueError("运行记录结构非法")
        if data["status"] not in TERMINAL | {"pending", "running"} or not isinstance(data["steps"], list):
            raise ValueError("运行状态或步骤结构非法")
        if any(not isinstance(step, dict) or "status" not in step for step in data["steps"]):
            raise ValueError("步骤记录结构非法")
        if 'task_context' in data:
            _task_context(data['task_context'])
            if not isinstance(data.get('task_request_hash'), str) or not re.fullmatch(r'[a-f0-9]{64}', data['task_request_hash']):
                raise ValueError('任务运行的请求记录无法判读')
        if 'report_literature' in data:
            from workflows.report_materials import selected
            selected(data['name'], data.get('task_context'), data['report_literature'])
        return data
    except (ValueError, TypeError) as exc:
        raise OSError(f"运行记录损坏：{exc}") from exc


def _task_context(value):
    if (not isinstance(value, dict) or set(value) not in ({'id','title','source'}, {'id','title','source','plan'})
            or not isinstance(value['id'], str) or not re.fullmatch(r'[a-f0-9]{32}', value['id'])
            or not isinstance(value['title'], str) or not 1 <= len(value['title'].strip()) <= 300
            or (value['source'] is not None and not isinstance(value['source'], dict))):
        raise ValueError('科研任务上下文无法判读')
    source = value['source']
    if source is not None:
        if (set(source) != {'kind','scan_id','paper_id','title','url','scan_date','result_digest'}
                or source.get('kind') != 'paper_scan'
                or not isinstance(source.get('paper_id'), str) or not 1 <= len(source['paper_id']) <= 300
                or not isinstance(source.get('title'), str) or not source['title'].strip()
                or (source.get('scan_id') is not None and (not isinstance(source['scan_id'], str) or not re.fullmatch(r'[a-f0-9]{32}', source['scan_id'])))
                or (source.get('scan_date') is not None and not isinstance(source['scan_date'], str))
                or not isinstance(source.get('result_digest'), str) or not re.fullmatch(r'[a-f0-9]{64}', source['result_digest'])):
            raise ValueError('任务原始论文来源无法判读')
        if source['url'] is not None:
            if not isinstance(source['url'], str) or any(c.isspace() for c in source['url']):
                raise ValueError('任务原始论文链接无法判读')
            parsed = urlsplit(source['url'])
            if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('任务原始论文链接无法判读')
    if 'plan' in value:
        from app.backend.research_plan_contract import snapshot
        snapshot(value['plan'])
    # 这里只保留受理时的来源；它不代表实际工作流参数已锁定研究对象。
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def artifact_path(value: str, root: Path | None = None):
    """预览和下载用同一边界；解析符号链接后仍须在产物目录内。"""
    from core.paths import data_root
    if not value:
        raise ValueError("path 不能为空")
    target = Path(os.path.normpath(str(value))).expanduser()
    if not target.is_absolute():
        raise ValueError("path 必须是绝对路径")
    base = (Path(root) if root is not None else data_root()) / "workflow_runs"
    target, base = target.resolve(), base.resolve()
    if not os.path.normpath(str(target)).startswith(str(base) + os.sep):
        raise ValueError(f"只能读 {base} 目录下的产出（越界拒绝）")
    if not target.exists():
        raise FileNotFoundError("产出文件不存在（可能被清理了）")
    if not target.is_file():
        raise ValueError("不是普通文件")
    return target


class RunHistory:
    def __init__(self, root: Path | None = None, *, read_only: bool = False):
        self.root = (Path(root) if root is not None else data_root()).absolute()
        self.path = self.root / "workflow_history.db"
        self.read_only = read_only

    @contextmanager
    def _connection(self):
        if self.read_only:
            conn = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
            finally:
                conn.close()
            return
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS workflow_runs (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
                started_at REAL NOT NULL, ended_at REAL, status TEXT NOT NULL,
                payload TEXT NOT NULL
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS workflow_runs_time ON workflow_runs(ended_at)")
            conn.execute("CREATE TABLE IF NOT EXISTS workflow_history_meta (key TEXT PRIMARY KEY, value REAL)")
            conn.execute('CREATE TABLE IF NOT EXISTS workflow_task_links (run_id TEXT PRIMARY KEY, task_id TEXT NOT NULL)')
            conn.execute('CREATE INDEX IF NOT EXISTS workflow_task_links_task ON workflow_task_links(task_id)')
            conn.execute("INSERT OR IGNORE INTO workflow_history_meta VALUES ('tracking_since', ?)", (time.time(),))
            conn.commit()
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def start(self, name, template="", run_id=None, *, task_context=None, task_request_hash=None, report_literature=False):
        rid = validate_run_id(run_id or uuid.uuid4().hex)
        now = time.time()
        digest = ""
        try:
            digest = hashlib.sha256(Path(template).read_bytes()).hexdigest()
        except OSError:
            pass  # 引擎负责报告模板读取错误，账本仍能记录这次失败请求。
        payload = {"run_id": rid, "name": str(name), "status": "pending",
            "started_at": datetime.fromtimestamp(now).astimezone().isoformat(),
            "started_ts": now, "ended_ts": None, "elapsed_ms": 0, "steps": [],
            "template": Path(template).name if template else "", "template_sha256": digest,
            "history_status": {"state": "ok", "reason": ""}}
        from workflows.report_materials import selected
        selected(name, task_context, report_literature)
        if report_literature:
            payload['report_literature'] = True
        if task_context is not None:
            payload.update(task_context=_task_context(task_context), task_request_hash=task_request_hash)
            _payload(json.dumps(payload, ensure_ascii=False))
        with self._connection() as conn:
            inserted = conn.execute(
                "INSERT INTO workflow_runs VALUES (?, ?, ?, ?, NULL, 'pending', ?) "
                "ON CONFLICT(id) DO NOTHING",
                (rid, OWNER, str(name), now, json.dumps(payload, ensure_ascii=False)),
            )
            if inserted.rowcount == 0:
                raise RunConflict("运行 ID 已存在，请使用新的运行 ID")
            if task_context is not None:
                conn.execute('INSERT INTO workflow_task_links VALUES (?,?)', (rid, task_context['id']))
        return RunRecord(self, rid, payload)

    def get(self, rid):
        with self._connection() as conn:
            row = conn.execute("SELECT payload FROM workflow_runs WHERE id=?", (rid,)).fetchone()
            link = conn.execute('SELECT task_id FROM workflow_task_links WHERE run_id=?', (rid,)).fetchone()
        if row is None:
            raise KeyError(rid)
        data = _payload(row[0])
        if data['run_id'] != rid or (data.get('task_context') or {}).get('id') != (link[0] if link else None):
            raise OSError('科研运行身份或任务关联不一致')
        return data

    def for_task(self, task_id, *, limit=20, offset=0):
        if not 1 <= limit <= 50 or not 0 <= offset <= 1000000:
            raise ValueError('任务运行每页 1 至 50 条，起点 0 至 1000000')
        with self._connection() as conn:
            absent = conn.execute("SELECT 1 FROM workflow_runs r LEFT JOIN workflow_task_links l ON l.run_id=r.id WHERE json_valid(r.payload) AND json_extract(r.payload,'$.task_context.id')=? AND (l.task_id IS NULL OR l.task_id!=?) LIMIT 1", (task_id,task_id)).fetchone()
            if absent:
                raise OSError('科研运行的已保存任务关联缺失或不一致')
            rows = conn.execute('SELECT l.run_id,r.payload FROM workflow_task_links l LEFT JOIN workflow_runs r ON r.id=l.run_id WHERE l.task_id=? ORDER BY r.started_at DESC,l.run_id DESC LIMIT ? OFFSET ?', (task_id,limit,offset)).fetchall()
            total = conn.execute('SELECT COUNT(*) FROM workflow_task_links WHERE task_id=?', (task_id,)).fetchone()[0]
        runs = []
        for row in rows:
            if row['payload'] is None:
                raise OSError('已关联的科研运行记录缺失')
            data = _payload(row['payload'])
            if data['run_id'] != row['run_id'] or (data.get('task_context') or {}).get('id') != task_id:
                raise OSError('科研运行与任务关联不一致')
            runs.append(data)
        return {'runs':runs,'total':total,'limit':limit,'offset':offset,
                'next_offset':offset+len(runs) if offset+len(runs)<total else None}

    def artifacts(self, **kwargs):
        from workflows.artifacts import registered
        return registered(self, **kwargs)

    def list(self, *, name=None, status=None, limit=50, offset=0):
        if status is not None and status not in TERMINAL | {"pending", "running"}:
            raise ValueError("未知的运行状态")
        if not 1 <= limit <= 100:
            raise ValueError("每页须为 1 至 100 条")
        if not 0 <= offset <= 1000000:
            raise ValueError("历史页起点须在 0 至 1000000 之间")
        conditions, values = [], []
        for key, value in (("name", name), ("status", status)):
            if value:
                conditions.append(key + "=?")
                values.append(value)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self._connection() as conn:
            rows = conn.execute("SELECT payload FROM workflow_runs" + where + " ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?", (*values, limit, offset)).fetchall()
            counts = conn.execute("SELECT status, COUNT(*) FROM workflow_runs" + where + " GROUP BY status", values).fetchall()
            since = conn.execute("SELECT value FROM workflow_history_meta WHERE key='tracking_since'").fetchone()[0]
            names = [r[0] for r in conn.execute("SELECT DISTINCT name FROM workflow_runs ORDER BY name")]
        stats = {row[0]: row[1] for row in counts}
        return {"runs": [_payload(row[0]) for row in rows], "total": sum(stats.values()),
                "stats": stats, "tracking_since": since, "names": names, "offset": offset, "limit": limit}

    def recover_interrupted(self):
        """由单进程桌面后端的 lifespan 调一次，不由 GET 猜测存活状态。"""
        now = time.time()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT id, payload, started_at FROM workflow_runs WHERE owner!=? AND status IN ('pending','running')", (OWNER,)).fetchall()
            for row in rows:
                data = _payload(row["payload"])
                data.update(status="interrupted", ended_ts=now, interrupted_detected_ts=now,
                    elapsed_ms=None,
                    error=WORKFLOW_RESTART_INTERRUPTED)
                for step in data["steps"]:
                    if step["status"] in ("pending", "running"):
                        step.update(status="skipped", error="应用退出，步骤没有完成")
                        if (step.get("human_decision") or {}).get("state") == "waiting":
                            step["human_decision"].update(state="interrupted", interrupted_detected_ts=now)
                conn.execute("UPDATE workflow_runs SET status='interrupted', ended_at=?, payload=? WHERE id=?", (now, json.dumps(data, ensure_ascii=False), row["id"]))
        return len(rows)

    def activity(self, lo, hi):
        with self._connection() as conn:
            rows = conn.execute("SELECT payload FROM workflow_runs WHERE ended_at>=? AND ended_at<? ORDER BY ended_at, id", (lo, hi)).fetchall()
            since = conn.execute("SELECT value FROM workflow_history_meta WHERE key='tracking_since'").fetchone()[0]
        return [_payload(row[0]) for row in rows], since

    def legacy_artifacts(self, limit=100):
        """未登记的早期产物单列；有文件不能证明某次运行成功或通过验收。"""
        with self._connection() as conn:
            steps = [step for row in conn.execute("SELECT payload FROM workflow_runs")
                     for step in _payload(row[0])["steps"]]
        known = {step[key] for step in steps for key in ('output_path','bundle_path')
                 if isinstance(step.get(key), str) and step[key]}
        # 已登记报告包的同目录 materials-UUID 是随包保存的材料快照，
        # 不能把其中笔记/JSON 再宣称为「没有执行记录的早期产物」。
        bundle_parents = {Path(step['output_path']).parent for step in steps
                          if isinstance(step.get('output_path'), str) and step['output_path']
                          and isinstance(step.get('bundle_path'), str)
                          and Path(step['bundle_path']) == Path(step['output_path']).with_suffix('.zip')}
        files = []
        folder = self.root / "workflow_runs"
        if not folder.exists():
            return files, False
        if not folder.is_dir():
            raise OSError("workflow_runs 不是产物目录")
        def fail(exc):
            raise exc
        for parent, dirs, names in os.walk(folder, followlinks=False, onerror=fail):
            if Path(parent) in bundle_parents:
                dirs[:] = [d for d in dirs if not re.fullmatch(r'materials-[a-f0-9]{32}', d)]
            for name in sorted(names):
                path = Path(parent) / name
                if str(path) in known or path.suffix.lower() not in {".md", ".txt", ".json", ".csv", ".bib"}:
                    continue
                try:
                    target = artifact_path(str(path.absolute()), self.root)
                except (ValueError, FileNotFoundError):
                    continue
                stat = target.stat()
                files.append({"name": name, "folder": path.parent.name,
                    "path": str(path.absolute()), "size": stat.st_size, "modified_at": stat.st_mtime})
        files.sort(key=lambda item: (item["modified_at"], item["path"]), reverse=True)
        return files[:limit], len(files) > limit


class RunRecord:
    def __init__(self, store, rid, payload, reason=""):
        self.store, self.id, self.payload = store, rid, payload
        self.warning = reason

    @classmethod
    def unavailable(cls, rid, name, reason):
        return cls(None, rid, {"run_id": rid, "name": name}, reason)

    @property
    def status(self):
        return {"state": "unavailable" if self.warning else "ok", "reason": self.warning}

    def update(self, run=None, error=None):
        if self.store is None:
            return
        try:
            data = dict(self.payload)
            if run is not None:
                data.update(run.summary())
                data["run_id"] = self.id
            if error is not None:
                data.update(status="failed", error=str(error), elapsed_ms=max(0,
                    int((time.time() - data["started_ts"]) * 1000)))
            if data["status"] in TERMINAL and not data.get("ended_ts"):
                data["ended_ts"] = time.time()
            data["history_status"] = {"state": "ok", "reason": ""}
            with self.store._connection() as conn:
                if conn.execute("UPDATE workflow_runs SET name=?, status=?, ended_at=?, payload=? WHERE id=? AND owner=?", (
                    data["name"], data["status"], data.get("ended_ts"),
                    json.dumps(data, ensure_ascii=False), self.id, OWNER)).rowcount != 1:
                    raise OSError("运行记录已改变，不能覆盖")
            self.payload, self.warning = data, ""
        except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
            if not self.warning:
                self.warning = history_unavailable_reason(exc)

    def begin(self):
        self.payload["status"] = "running"
        self.update()
