"""独立状态库；反馈和笔记只追加，论文库不增加表。

WAL 要求所有访问者在同一台机器上，不要让两个节点同时打开同一个状态库。
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep

from core.paths import data_path
from core.records import MemoryItem, RunEvent


_BUSY_TIMEOUT_SECONDS = 30

_SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('saved','read','hidden','rating','not_interested','meeting','project')),
    on_value INTEGER, rating INTEGER, ts TEXT NOT NULL, actor TEXT, search_id INTEGER,
    reason TEXT, project_id TEXT, source TEXT
);
CREATE TABLE IF NOT EXISTS paper_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_items (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL,
    content TEXT NOT NULL, trust TEXT NOT NULL, created_at TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL,
    supersedes TEXT, last_used_at TEXT
);
CREATE TABLE IF NOT EXISTS run_events (
    event_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, ts TEXT NOT NULL,
    actor TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, status TEXT NOT NULL,
    parent_run_id TEXT, error TEXT, tokens_in INTEGER, tokens_cached INTEGER,
    tokens_out INTEGER, tokens_reasoning INTEGER, cost REAL, latency_ms INTEGER,
    artifacts TEXT NOT NULL DEFAULT '[]', tags TEXT NOT NULL DEFAULT '[]'
);
"""


def _enable_wal(conn: sqlite3.Connection) -> None:
    # SQLite 的日志模式切换在锁升级竞争时可能直接返回 SQLITE_BUSY。
    deadline = monotonic() + _BUSY_TIMEOUT_SECONDS
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL").fetchone()
            return
        except sqlite3.OperationalError as exc:
            remaining = deadline - monotonic()
            if str(exc) != "database is locked" or remaining <= 0:
                raise
            sleep(min(0.01, remaining))


def connect_state(path=None) -> sqlite3.Connection:
    """打开状态库；等待写锁最多 30 秒，调用方负责关闭连接。"""
    path = data_path("assistant_state.db") if path is None else Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=0)
    try:
        _enable_wal(conn)
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_SECONDS * 1000}")
        conn.executescript(_SCHEMA)
    except Exception:
        conn.close()
        raise
    return conn


def open_state(path) -> sqlite3.Connection:
    """打开已初始化的状态库；只设置连接级等待时间，不建表或重设 WAL。"""
    return sqlite3.connect(str(path), timeout=_BUSY_TIMEOUT_SECONDS)


FEEDBACK_STATES = ('saved', 'read', 'hidden', 'rating', 'not_interested', 'meeting', 'project')
FEEDBACK_REASONS = ('off_topic', 'too_theoretical', 'benchmark_only', 'seen_similar', 'other')
FEEDBACK_MIGRATION = '反馈表还是旧结构，请先运行 python -m scripts.ops.migrate_feedback --apply'


def feedback_schema_version(conn) -> int:
    columns = {row[1] for row in conn.execute('PRAGMA table_info(paper_feedback)')}
    return 2 if {'reason', 'project_id', 'source'} <= columns else 1


def upgrade_feedback_schema(conn):
    """只供显式迁移调用；重建失败时保留原表与原 id。"""
    conn.execute('BEGIN IMMEDIATE')
    try:
        if feedback_schema_version(conn) == 2:
            conn.commit()
            return
        count = conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0]
        definition = _SCHEMA.split(';', 1)[0].replace(
            'IF NOT EXISTS paper_feedback', 'paper_feedback_v2')
        conn.execute(definition)
        conn.execute('INSERT INTO paper_feedback_v2 '
                     '(id,paper_id,state,on_value,rating,ts,actor,search_id) '
                     'SELECT id,paper_id,state,on_value,rating,ts,actor,search_id FROM paper_feedback')
        copied = conn.execute('SELECT count(*) FROM paper_feedback_v2').fetchone()[0]
        if count != copied:
            raise AssertionError(f'反馈升级行数不等：{count} != {copied}')
        conn.execute('DROP TABLE paper_feedback')
        conn.execute('ALTER TABLE paper_feedback_v2 RENAME TO paper_feedback')
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def validate_feedback(state, on=True, rating=None, reason=None, project_id=None):
    if state not in FEEDBACK_STATES:
        raise ValueError('state 不合法：请使用 ' + '、'.join(FEEDBACK_STATES))
    if type(on) is not bool:
        raise ValueError('on 必须是布尔值：请使用 true 或 false')
    if state == 'rating' and rating is not None and (type(rating) is not int or not 1 <= rating <= 5):
        raise ValueError('rating 必须是 1–5 的整数或 None：请给出评分或清除评分')
    if reason is not None and (state != 'not_interested' or reason not in FEEDBACK_REASONS):
        raise ValueError('reason 只用于 not_interested：请使用 ' + '、'.join(FEEDBACK_REASONS))
    if state == 'project' and project_id is None:
        raise ValueError('project 必须提供 project_id：请指定课题的 32 位十六进制 id')
    if project_id is not None and (not isinstance(project_id, str) or not re.fullmatch(r'[0-9a-fA-F]{32}', project_id)):
        raise ValueError('project_id 须为 32 位十六进制文本：请提供实际课题 id')


def add_feedback(conn, paper_id, state, on=True, rating=None, ts=None,
                 actor=None, search_id=None, reason=None, project_id=None, source=None) -> int:
    """追加反馈；同一状态以后插入的行覆盖之前的含义。"""
    ts = ts or datetime.now(timezone.utc).isoformat()
    validate_feedback(state, on, rating, reason, project_id)
    version = feedback_schema_version(conn)
    if version == 1 and (state not in FEEDBACK_STATES[:4] or any(
            value is not None for value in (reason, project_id, source))):
        raise RuntimeError(FEEDBACK_MIGRATION)
    # 调用方已持有事务时不提前提交，版本检查与迁移对数才能共同回滚。
    with conn if not conn.in_transaction else nullcontext():
        if version == 2:
            row = conn.execute(
                'INSERT INTO paper_feedback '
                '(paper_id,state,on_value,rating,ts,actor,search_id,reason,project_id,source) '
                'VALUES (?,?,?,?,?,?,?,?,?,?)',
                (paper_id, state, int(on), rating, ts, actor, search_id, reason, project_id, source))
            return row.lastrowid
        row = conn.execute(
            "INSERT INTO paper_feedback "
            "(paper_id,state,on_value,rating,ts,actor,search_id) VALUES (?,?,?,?,?,?,?)",
            (paper_id, state, int(on), rating, ts, actor, search_id))
    return row.lastrowid


def user_state_of(conn, paper_ids) -> dict[str, dict]:
    """按追加顺序取每种状态的最新值；关闭标记或清除评分都返回 None。"""
    result = {}
    version = feedback_schema_version(conn)
    for paper_id in dict.fromkeys(paper_ids):
        values = dict.fromkeys(("saved", "read", "hidden", "rating"))
        projects = {}
        extra = ',reason,project_id' if version == 2 else ''
        rows = conn.execute(
            "SELECT state,on_value,rating,ts" + extra + " FROM paper_feedback "
            "WHERE paper_id=? ORDER BY id", (paper_id,))
        for row in rows:
            state, on_value, rating, ts = row[:4]
            if state == 'project':
                projects[row[5]] = on_value == 1
                values['projects'] = sorted(key for key, on in projects.items() if on)
            else:
                values[state] = rating if state == "rating" else (ts if on_value == 1 else None)
                if state == 'not_interested':
                    values['not_interested_reason'] = row[4]
        result[paper_id] = values
    return result


def add_note(conn, paper_id, kind, content, provenance=None, created_at=None) -> int:
    """追加笔记，不改写旧版本。"""
    created_at = created_at or datetime.now(timezone.utc).isoformat()
    with conn:
        row = conn.execute(
            "INSERT INTO paper_notes (paper_id,kind,content,provenance_json,created_at) "
            "VALUES (?,?,?,?,?)",
            (paper_id, kind, content, json.dumps(provenance or {}, ensure_ascii=False), created_at))
    return row.lastrowid


def latest_notes(conn, paper_id) -> list[dict]:
    """每个 kind 只返回最后追加的一条，按 kind 排序。"""
    rows = conn.execute(
        "SELECT kind,content,provenance_json,created_at FROM paper_notes "
        "WHERE id IN (SELECT MAX(id) FROM paper_notes WHERE paper_id=? GROUP BY kind) "
        "ORDER BY kind", (paper_id,))
    return [{"kind": kind, "content": content, "provenance": json.loads(provenance),
             "created_at": created_at} for kind, content, provenance, created_at in rows]


def write_memory(conn, item: MemoryItem) -> None:
    """保存契约记录；id 冲突报错，确认记忆应新建记录并填写 supersedes。"""
    values = item.to_dict()
    values["provenance_json"] = json.dumps(values.pop("provenance"), ensure_ascii=False)
    columns = ",".join(values)
    marks = ",".join("?" for _ in values)
    with conn:
        conn.execute(f"INSERT INTO memory_items ({columns}) VALUES ({marks})", tuple(values.values()))


def search_memory(conn, query, scope=None, include_inactive=False, k=10) -> list[MemoryItem]:
    """按空白切词做 AND 匹配；转义 LIKE 通配符，确保每个词真的出现。"""
    clauses, params = [], []
    for term in query.split():
        term = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append("content LIKE ? ESCAPE '\\'")
        params.append(f"%{term}%")
    if scope is not None:
        clauses.append("scope=?")
        params.append(scope)
    if not include_inactive:
        clauses.append("status='active'")
    where = " AND ".join(clauses) or "1=1"
    cursor = conn.execute(
        f"SELECT * FROM memory_items WHERE {where} ORDER BY created_at DESC,id LIMIT ?",
        (*params, k))
    names = [column[0] for column in cursor.description]
    items = []
    for row in cursor:
        values = dict(zip(names, row))
        values["provenance"] = json.loads(values.pop("provenance_json"))
        items.append(MemoryItem.from_dict(values))
    return items


def write_event(conn, event: RunEvent) -> None:
    """写入完整 RunEvent；列表字段保存为 JSON 文本。"""
    values = event.to_dict()
    for name in ("artifacts", "tags"):
        values[name] = json.dumps(values[name], ensure_ascii=False)
    columns = ",".join(values)
    marks = ",".join("?" for _ in values)
    with conn:
        conn.execute(f"INSERT INTO run_events ({columns}) VALUES ({marks})", tuple(values.values()))


def summarize_events(conn, by) -> list[dict]:
    """按工具、状态或运行汇总调用数与耗时（毫秒）。"""
    column = {"tool": "name", "status": "status", "run": "run_id"}.get(by)
    if column is None:
        raise ValueError("by 必须是 tool、status 或 run：请选择一种汇总方式")
    rows = conn.execute(
        f"SELECT {column},COUNT(*),COALESCE(SUM(latency_ms),0) FROM run_events "
        f"GROUP BY {column} ORDER BY COUNT(*) DESC,{column}")
    return [{by: key, "count": count, "latency_ms": latency} for key, count, latency in rows]
