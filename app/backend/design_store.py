"""单用户设计记录独立落盘；评分绑定实际候选，读历史不触发模型。"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

PROCESS_ID = uuid.uuid4().hex


class DesignStore:
    def __init__(self, path: Path, owner: str = PROCESS_ID):
        self.path, self.owner = Path(path), owner
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS design_runs (
                    id TEXT PRIMARY KEY, prompt TEXT NOT NULL, n INTEGER NOT NULL,
                    state TEXT NOT NULL, result_json TEXT, error TEXT NOT NULL DEFAULT '',
                    attempts INTEGER, created_at REAL NOT NULL, finished_at REAL, owner TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS design_ratings (
                    run_id TEXT NOT NULL REFERENCES design_runs(id),
                    proposal_id TEXT NOT NULL, rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
                    comment TEXT NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY(run_id, proposal_id)
                );
            """)
            # 2026-10-18：方案生成接课题上下文。旧库用 ALTER 迁移，
            # 不重建表（重建会丢历史与评分）；两列都可空。
            cols = {row[1] for row in c.execute("PRAGMA table_info(design_runs)")}
            if "project_id" not in cols:
                c.execute("ALTER TABLE design_runs ADD COLUMN project_id TEXT")
            if "background_json" not in cols:
                c.execute("ALTER TABLE design_runs ADD COLUMN background_json TEXT")
            # 后端进程已换：旧请求没有可恢复 worker，不能继续标成仍在生成。
            c.execute("UPDATE design_runs SET state='interrupted', error=?, finished_at=? "
                      "WHERE state='running' AND owner<>?",
                      ('应用已重启；上次生成未确认完成，未自动重跑。', time.time(), owner))

    @contextmanager
    def _connect(self):
        c = sqlite3.connect(self.path, timeout=5)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        try:
            with c:
                yield c
        finally:
            c.close()

    def start(self, prompt: str, n: int, project_id: str = "", background=None) -> str:
        """background 是生成时冻结的课题/文献/本地论文背景；None = 纯 prompt。"""
        rid = uuid.uuid4().hex
        raw = (json.dumps(background, ensure_ascii=False, allow_nan=False)
               if background is not None else None)
        with self._connect() as c:
            c.execute("INSERT INTO design_runs(id,prompt,n,state,created_at,owner,project_id,background_json) "
                      "VALUES(?,?,?,'running',?,?,?,?)",
                      (rid, prompt, n, time.time(), self.owner, project_id or None, raw))
        return rid

    def finish(self, rid: str, state: str, *, result=None, error='', attempts=0):
        if state not in ('completed', 'failed', 'degraded'):
            raise ValueError('非法设计结果状态')
        raw = json.dumps(result, ensure_ascii=False, allow_nan=False) if result is not None else None
        with self._connect() as c:
            changed = c.execute('UPDATE design_runs SET state=?,result_json=?,error=?,attempts=?,finished_at=? '
                                "WHERE id=? AND state='running' AND owner=?",
                                (state, raw, error, attempts, time.time(), rid, self.owner)).rowcount
            if changed != 1:
                raise ValueError('设计请求已中断或不存在，未确认保存')

    @staticmethod
    def _view(row, ratings=()):
        result = json.loads(row['result_json']) if row['result_json'] else {}
        state = row['state']
        background = None
        if row['background_json']:
            try:
                background = json.loads(row['background_json'])
            except (ValueError, TypeError):
                background = None
        return dict(result, run_id=row['id'], prompt=row['prompt'], n=row['n'], state=state,
                    project_id=row['project_id'] or '', background=background,
                    status='ok' if state == 'completed' else state,
                    error=row['error'], created_at=row['created_at'], finished_at=row['finished_at'],
                    source='configured_model' if state == 'completed' else 'none',
                    proposals=result.get('proposals', []), persistence={'saved': True},
                    generation=dict(result.get('generation', {}),
                                    source='configured_model' if state == 'completed' else 'none',
                                    model_calls_attempted=row['attempts']),
                    ratings={r['proposal_id']: dict(rating=r['rating'], comment=r['comment'], updated_at=r['updated_at'])
                             for r in ratings})

    def get(self, rid: str):
        with self._connect() as c:
            row = c.execute('SELECT * FROM design_runs WHERE id=?', (rid,)).fetchone()
            if row is None:
                return None
            return self._view(row, c.execute('SELECT * FROM design_ratings WHERE run_id=?', (rid,)).fetchall())

    def list(self, limit=20, before=None):
        with self._connect() as c:
            args, clause = [], ''
            if before:
                anchor = c.execute('SELECT created_at,id FROM design_runs WHERE id=?', (before,)).fetchone()
                if anchor is None:
                    raise ValueError('历史游标不存在')
                clause = 'WHERE (created_at,id)<(?,?)'
                args = [anchor['created_at'], anchor['id']]
            rows = c.execute(f'SELECT * FROM design_runs {clause} ORDER BY created_at DESC,id DESC LIMIT ?',
                             (*args, limit + 1)).fetchall()
            more = len(rows) > limit
            items = [dict(run_id=r['id'], prompt=r['prompt'], n=r['n'], state=r['state'],
                          created_at=r['created_at'], finished_at=r['finished_at'], error=r['error'],
                          project_id=r['project_id'] or '',
                          has_background=bool(r['background_json']))
                     for r in rows[:limit]]
            return dict(status='ok', runs=items, next_cursor=items[-1]['run_id'] if more else None)

    def rate(self, rid: str, pid: str, rating: int, comment: str):
        with self._connect() as c:
            row = c.execute('SELECT * FROM design_runs WHERE id=?', (rid,)).fetchone()
            if row is None or row['state'] != 'completed':
                raise ValueError('须选择已保存且生成完成的设计记录')
            result = json.loads(row['result_json'])
            if pid not in {p['id'] for p in result['proposals']}:
                raise ValueError('该候选不属于这次设计记录')
            now = time.time()
            c.execute('INSERT INTO design_ratings VALUES(?,?,?,?,?) '
                      'ON CONFLICT(run_id,proposal_id) DO UPDATE SET '
                      'rating=excluded.rating,comment=excluded.comment,updated_at=excluded.updated_at',
                      (rid, pid, rating, comment, now))
        return dict(status='ok', run_id=rid, proposal_id=pid, rating=rating, comment=comment,
                    updated_at=now, persistence={'saved': True}, note='仅记录个人偏好，未批准或执行方案。')
