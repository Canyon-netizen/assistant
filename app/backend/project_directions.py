"""方向版本写入与人工确认；所有写操作沿用课题库事务。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import nullcontext

from app.backend.research_projects import ProjectStore, ProjectConflict, ProjectStorageError, identifier
from app.backend import direction_drafting
from core.directions import validate_body


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _version(value):
    if type(value) is not int or not 1 <= value <= 50:
        raise ValueError('方向 version 须为 1 至 50 的整数')
    return value


def _row(row):
    if row is None:
        raise KeyError('方向版本不存在')
    value = dict(row)
    try:
        value['body'] = json.loads(value['body'])
        value['origin'] = json.loads(value['origin'])
        if not isinstance(value['origin'], dict):
            raise ValueError('方向来源须为对象')
        if (value['status'] not in ('generating', 'failed')
                and not (value['status'] == 'cancelled' and value['source'] == 'ai' and value['body'] == {})):
            value['body'] = validate_body(value['body'])
    except (ValueError, TypeError, KeyError) as exc:
        raise ProjectStorageError('方向版本无法判读') from exc
    return value


class DirectionStore:
    def __init__(self, projects=None):
        self.projects = projects or ProjectStore()

    @staticmethod
    def _prepare(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS project_directions (
            project_id TEXT NOT NULL, version INTEGER NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('generating','draft','active','superseded','failed','cancelled')),
            body TEXT NOT NULL, source TEXT NOT NULL CHECK (source IN ('user','ai','migrated')),
            origin TEXT NOT NULL DEFAULT '{}', reason TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, confirmed_at REAL, PRIMARY KEY(project_id,version))""")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_active_direction ON project_directions(project_id) WHERE status='active'")
        conn.commit()

    @staticmethod
    def _read(conn, pid, version):
        return _row(conn.execute('SELECT * FROM project_directions WHERE project_id=? AND version=?',
                                 (pid, version)).fetchone())

    def list(self, pid):
        identifier(pid)
        with direction_drafting._guard, self.projects.connection() as conn:
            self._prepare(conn)
            project = self.projects.read(conn, pid)
            direction_drafting.recover(self, conn, pid)
            items = [_row(row) for row in conn.execute(
                'SELECT * FROM project_directions WHERE project_id=? ORDER BY version DESC', (pid,))]
        return dict(active=next((v for v in items if v['status'] == 'active'), None),
                    draft=next((v for v in items if v['status'] == 'draft'), None),
                    versions=[{k: v[k] for k in ('version','status','source','created_at','confirmed_at','reason')} for v in items],
                    revision=project['revision'])

    def get(self, pid, version):
        identifier(pid); _version(version)
        with direction_drafting._guard, self.projects.connection() as conn:
            self._prepare(conn)
            project = self.projects.read(conn, pid)
            direction_drafting.recover(self, conn, pid)
            return dict(self._read(conn, pid, version), revision=project['revision'])

    def create_draft(self, pid, body, *, source, request_id, note=None, connection=None):
        identifier(pid); identifier(request_id)
        if source not in ('user', 'ai', 'migrated'):
            raise ValueError('方向 source 须为 user、ai 或 migrated')
        if note is not None:
            if not isinstance(body, dict):
                raise ValueError('方向正文须为对象')
            body = dict(body, note=note)
        body = validate_body(body)
        digest = hashlib.sha256(_encode(dict(body=body, source=source)).encode()).hexdigest()
        with self.projects.connection() if connection is None else nullcontext(connection) as conn:
            if connection is None:
                self._prepare(conn)
                conn.execute('BEGIN IMMEDIATE')
            project = self.projects.read(conn, pid)
            for row in conn.execute('SELECT * FROM project_directions WHERE project_id=?', (pid,)):
                previous = _row(row)
                if previous['origin'].get('request_id') == request_id:
                    if previous['origin'].get('request_hash') != digest:
                        raise ProjectConflict('方向请求号已绑定另一份内容')
                    return dict(previous, replayed=True, revision=project['revision'])
            if project['status'] != 'active':
                raise ProjectConflict('归档课题不能新建方向草稿')
            version = conn.execute('SELECT coalesce(max(version),0)+1 FROM project_directions WHERE project_id=?', (pid,)).fetchone()[0]
            if version > 50:
                raise ValueError('每课题最多保存 50 个方向版本')
            origin = dict(request_id=request_id, request_hash=digest)
            conn.execute('INSERT INTO project_directions VALUES (?,?,?,?,?,?,?,?,?)',
                         (pid, version, 'draft', _encode(body), source, _encode(origin), '', time.time(), None))
            return dict(self._read(conn, pid, version), replayed=False, revision=project['revision'])

    def edit_draft(self, pid, version, body, revision):
        identifier(pid); _version(version)
        body = validate_body(body)
        with self.projects.connection() as conn:
            self._prepare(conn); conn.execute('BEGIN IMMEDIATE')
            project = self.projects.read(conn, pid)
            self.projects.check_version(project, revision)
            current = self._read(conn, pid, version)
            if current['status'] != 'draft':
                raise ProjectConflict('只有 draft 方向可以编辑')
            conn.execute('UPDATE project_directions SET body=? WHERE project_id=? AND version=?', (_encode(body), pid, version))
            return dict(self._read(conn, pid, version), revision=project['revision'])

    def confirm(self, pid, version, revision, *, connection=None):
        identifier(pid); _version(version)
        with self.projects.connection() if connection is None else nullcontext(connection) as conn:
            if connection is None:
                self._prepare(conn)
                conn.execute('BEGIN IMMEDIATE')
            project = self.projects.read(conn, pid)
            self.projects.check_version(project, revision)
            current = self._read(conn, pid, version)
            if project['status'] != 'active' or current['status'] != 'draft':
                raise ProjectConflict('仅未归档课题的 draft 方向可以确认')
            now = time.time()
            conn.execute("UPDATE project_directions SET status='superseded' WHERE project_id=? AND status='active'", (pid,))
            conn.execute("UPDATE project_directions SET status='active',confirmed_at=? WHERE project_id=? AND version=?", (now, pid, version))
            conn.execute('UPDATE research_projects SET revision=revision+1,updated_at=? WHERE id=?', (now, pid))
            return dict(self._read(conn, pid, version), revision=project['revision']+1)

    def cancel(self, pid, version):
        identifier(pid); _version(version)
        with self.projects.connection() as conn:
            self._prepare(conn); conn.execute('BEGIN IMMEDIATE')
            project = self.projects.read(conn, pid)
            current = self._read(conn, pid, version)
            if current['status'] not in ('draft', 'generating'):
                raise ProjectConflict('只有 draft 或 generating 方向可以取消')
            conn.execute("UPDATE project_directions SET status='cancelled' WHERE project_id=? AND version=?", (pid, version))
            return dict(self._read(conn, pid, version), revision=project['revision'])


def call(operation, *args, **kwargs):
    from fastapi import HTTPException
    try:
        return {'status': 'ok', **operation(*args, **kwargs)}
    except ProjectConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ProjectStorageError, OSError, sqlite3.Error) as exc:
        raise HTTPException(503, '课题方向不可用：'+str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc


def _operation(action, pid, version=None, body=None):
    store = DirectionStore()
    if action == 'list':
        return store.list(pid)
    if action == 'get':
        return {'direction': store.get(pid, version)}
    if not isinstance(body, dict):
        raise ValueError('请求须为对象')
    if action == 'create':
        if body.get('mode') == 'ai':
            return {'direction': direction_drafting.create(store, pid, body)}
        if body.get('mode') != 'manual' or set(body) - {'mode','body','request_id','note'}:
            raise ValueError('请提供 manual 模式、body 和 request_id')
        return {'direction': store.create_draft(pid, body.get('body'), source='user',
                                               request_id=body.get('request_id'), note=body.get('note'))}
    if action == 'edit':
        if set(body) != {'body','revision'}:
            raise ValueError('编辑须包含 body 和 revision')
        value = store.edit_draft(pid, version, body['body'], body['revision'])
    elif action == 'confirm':
        if set(body) != {'revision'}:
            raise ValueError('确认须包含课题 revision')
        value = store.confirm(pid, version, body['revision'])
    else:
        if body:
            raise ValueError('取消不接受附加字段')
        value = store.cancel(pid, version)
    return {'direction': value}


def list_directions(project_id: str):
    return call(_operation, 'list', project_id)


def get_direction(project_id: str, version: int):
    return call(_operation, 'get', project_id, version)


def create_direction(project_id: str, body: dict):
    return call(_operation, 'create', project_id, body=body)


def edit_direction(project_id: str, version: int, body: dict):
    return call(_operation, 'edit', project_id, version, body)


def confirm_direction(project_id: str, version: int, body: dict):
    return call(_operation, 'confirm', project_id, version, body)


def cancel_direction(project_id: str, version: int):
    return call(_operation, 'cancel', project_id, version, {})


def register_direction_routes(app):
    base = '/api/research-projects/{project_id}/directions'
    app.add_api_route(base, list_directions, methods=['GET'])
    app.add_api_route(base+'/draft', create_direction, methods=['POST'], status_code=201)
    app.add_api_route(base+'/{version}', get_direction, methods=['GET'])
    app.add_api_route(base+'/{version}', edit_direction, methods=['PATCH'])
    app.add_api_route(base+'/{version}/confirm', confirm_direction, methods=['POST'])
    app.add_api_route(base+'/{version}/cancel', cancel_direction, methods=['POST'])
