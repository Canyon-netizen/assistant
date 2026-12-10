"""课题文献架引用本机论文；手动状态与备注由用户维护。"""
from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
from typing import Optional
import time
from contextlib import closing, contextmanager, nullcontext

from app.backend.paper_tasks import fingerprint
from app.backend.paper_feedback import normalize_paper_id
from core.paths import data_path
from mcp_server.state import add_feedback, connect_state, feedback_schema_version, user_state_of
from app.backend.research_projects import (
    ProjectConflict, ProjectStorageError, ProjectStore, identifier, revision,
)

MAX_PAPERS = 200
MAX_RECEIPTS = 2000
READING = ('unread', 'reading', 'read')
ACTIONS = ('add', 'edit', 'remove', 'restore')
logger = logging.getLogger(__name__)


def record_feedback(conn, key, pid, state):
    version = feedback_schema_version(conn)
    if version == 1 and state == 'project':
        return 'skipped_old_schema'
    key = normalize_paper_id(key)
    current = user_state_of(conn, [key])[key]
    if state != 'project' or pid not in current.get('projects', []):
        extra = {'project_id': pid, 'source': 'app'} if version == 2 else {}
        add_feedback(conn, key, state, actor='app', **extra)
    return 'ok'


def _feedback(key, pid, state):
    """在状态库独立事务中写入一条反馈。"""
    try:
        with closing(connect_state(data_path('assistant_state.db'))) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            return record_feedback(conn, key, pid, state)
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as exc:
        raise ProjectStorageError('论文反馈写入失败：' + str(exc)) from exc


def paper_id(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 300
            or value != value.strip() or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError('请提供本机库中的实际论文 ID（1 至 300 字符）')
    return value


def _body(value):
    if not isinstance(value, dict):
        raise ValueError('文献变更须为对象')
    required = {'request_id', 'revision', 'action', 'paper_id'}
    action = value.get('action')
    if action not in ACTIONS or set(value) != required | ({'note', 'reading_status'} if action == 'edit' else set()):
        raise ValueError('文献变更字段不完整或含不支持字段')
    identifier(value['request_id']); revision(value['revision']); paper_id(value['paper_id'])
    if action == 'edit':
        _paper_fields(value)
    return dict(value)


def _paper_fields(value):
    if 'note' in value and (not isinstance(value['note'], str) or len(value['note']) > 2000):
        raise ValueError('相关性备注须为最多 2000 字符的文本')
    if 'reading_status' in value and value['reading_status'] not in READING:
        raise ValueError('阅读状态须为 unread、reading 或 read')


def _batch_items(body):
    if not isinstance(body, dict) or set(body) != {'request_id', 'revision', 'items'}:
        raise ValueError('批量文献请求须包含 request_id、revision 和 items')
    items = body['items']
    if not isinstance(items, list) or not 1 <= len(items) <= 30:
        raise ValueError('每次须提交 1 至 30 条文献')
    unique = {}
    for item in items:
        if not isinstance(item, dict) or 'paper_id' not in item or set(item) - {'paper_id', 'note', 'reading_status'}:
            raise ValueError('批量文献条目须提供 paper_id，可附带备注和阅读状态')
        key = paper_id(item['paper_id'])
        _paper_fields(item)
        # 保留首次出现的位置，后续条目只覆盖显式提供的字段。
        unique.setdefault(key, {}).update(item)
    return unique


def _row(row):
    result = dict(row)
    try:
        identifier(result['project_id']); paper_id(result['paper_id'])
        if (not isinstance(result['title_at_add'], str) or not 1 <= len(result['title_at_add']) <= 1000
                or not isinstance(result['note'], str) or len(result['note']) > 2000
                or result['reading_status'] not in READING or result['state'] not in ('active', 'removed')
                or any(type(result[k]) not in (int, float) or not math.isfinite(result[k])
                       or result[k] <= 0 for k in ('created_at', 'updated_at'))):
            raise ValueError('文献记录字段无法判读')
    except (ValueError, TypeError, KeyError) as exc:
        raise ProjectStorageError('课题文献记录损坏；未把损坏当作空清单') from exc
    return result


def _identities(ids):
    # 与论文详情/摘录使用同一生产路径与标题查询，不另行拼接数据库位置。
    from app.backend.library import paper_identities
    values, reason = paper_identities(ids)
    if reason is not None or not isinstance(values, dict):
        raise ProjectStorageError('本机论文库不可读：'+str(reason or '标题响应无法判读'))
    for key, item in values.items():
        paper_id(key)
        if not isinstance(item, dict) or any(not isinstance(item.get(k), str) for k in ('title', 'title_zh')):
            raise ProjectStorageError('本机论文标题无法判读')
    titles = {key: item['title_zh'] or item['title'] for key, item in values.items()}
    if any(len(title) > 1000 for title in titles.values()):
        raise ProjectStorageError('当前论文标题超过文献架容量')
    return titles


def search_papers(pid, query='', offset=0):
    """收集文献按标题/摘要原文片段检索，覆盖没有正文块的论文。"""
    identifier(pid)
    ProjectStore().get(pid)
    if not isinstance(query, str) or len(query) > 200 or type(offset) is not int or not 0 <= offset <= 100000:
        raise ValueError('检索文本最多 200 字符，offset 须为 0 至 100000 的整数')
    from app.backend import library
    try:
        conn = library._connect(library.db_path())
    except library._Degraded as exc:
        raise ProjectStorageError('本机论文库不可读：'+exc.reason) from exc
    try:
        cols = library._columns(conn, 'papers')
        if not {'id', 'title'} <= cols:
            raise ProjectStorageError('论文库缺少实际 ID 或标题列')
        try:
            conn.execute("SELECT json_valid('{}')").fetchone()
            has_json = 'meta_json' in cols
        except sqlite3.Error:
            has_json = False
        terms = ["COALESCE(title,'')"]
        if 'abstract' in cols:
            terms.append("COALESCE(abstract,'')")
        if has_json:
            for key in ('title_zh', 'abstract_zh'):
                terms.append("COALESCE(json_extract(CASE WHEN json_valid(meta_json) THEN meta_json ELSE '{}' END,'$."+key+"'),'')")
        text = query.strip()
        pattern = '%'+text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')+'%'
        where = '('+' OR '.join(term+" LIKE ? ESCAPE '\\'" for term in terms)+')' if text else '1'
        args = [pattern]*len(terms) if text else []
        total = conn.execute('SELECT count(*) FROM papers WHERE '+where, args).fetchone()[0]
        meta = ',meta_json' if 'meta_json' in cols else ''
        rows = conn.execute('SELECT id,title'+meta+' FROM papers WHERE '+where+' ORDER BY title COLLATE NOCASE,id LIMIT 20 OFFSET ?', (*args,offset)).fetchall()
        papers = []
        for row in rows:
            try:
                key = paper_id(row['id'])
            except ValueError as exc:
                raise ProjectStorageError('检索到的论文 ID 无法判读') from exc
            title = row['title']
            zh = ''
            if 'meta_json' in cols:
                try:
                    value = json.loads(row['meta_json'] or '{}')
                    if isinstance(value, dict) and isinstance(value.get('title_zh'), str):
                        zh = value['title_zh']
                except (ValueError, TypeError):
                    pass
            if not isinstance(title, str) or not (zh or title).strip() or max(len(title),len(zh)) > 1000:
                raise ProjectStorageError('检索到的论文标题无法判读或超过容量')
            papers.append({'id': key, 'title': title, 'title_zh': zh})
        return {'project_id': pid, 'query': text, 'papers': papers, 'total': total,
                'offset': offset, 'limit': 20, 'metadata_zh_search': 'available' if has_json else 'unavailable'}
    except sqlite3.Error as exc:
        raise ProjectStorageError('本机标题/摘要检索不可用：'+str(exc)) from exc
    finally:
        conn.close()


class PaperShelfStore:
    def __init__(self, path=None):
        self.projects = ProjectStore(path)

    @contextmanager
    def connection(self):
        with self.projects.connection() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS project_papers (project_id TEXT NOT NULL, paper_id TEXT NOT NULL, title_at_add TEXT NOT NULL, note TEXT NOT NULL, reading_status TEXT NOT NULL, state TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(project_id,paper_id))')
            conn.execute('CREATE TABLE IF NOT EXISTS project_paper_receipts (request_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, request_hash TEXT NOT NULL, payload_hash TEXT NOT NULL, payload TEXT NOT NULL)')
            conn.commit()
            yield conn

    def reading_member(self, conn, pid, key, *, write=False):
        """Require an exact local paper ID on this shelf."""
        identifier(pid)
        paper_id(key)
        project = self.projects.read(conn, pid)
        row = conn.execute(
            'SELECT * FROM project_papers WHERE project_id=? AND paper_id=?', (pid, key),
        ).fetchone()
        if row is None or _row(row)['state'] != 'active':
            raise KeyError('该论文不在当前课题文献架上')
        if write and project['status'] != 'active':
            raise ProjectConflict('请先恢复归档课题，再保存精读笔记')
        return project

    @staticmethod
    def _receipt(conn, rid, pid, digest=None):
        row = conn.execute('SELECT * FROM project_paper_receipts WHERE request_id=?', (rid,)).fetchone()
        if row is None:
            return None
        try:
            identifier(row['project_id'])
            if row['project_id'] != pid:
                raise ProjectConflict('请求号已绑定另一课题')
            payload = json.loads(row['payload'])
            if (not isinstance(payload, dict) or payload['request_id'] != rid or payload['project_id'] != pid
                    or fingerprint(payload) != row['payload_hash']
                    or not isinstance(row['request_hash'], str) or not re.fullmatch(r'[a-f0-9]{64}', row['request_hash'])):
                raise ValueError('回执内容无法判读')
            if payload['action'] == 'batch':
                if (set(payload) != {'request_id', 'project_id', 'action', 'shelf', 'applied', 'added', 'updated'}
                        or payload['shelf']['project_id'] != pid
                        or any(type(payload[k]) is not int or not 0 <= payload[k] <= 30
                               for k in ('applied', 'added', 'updated'))
                        or not 1 <= payload['applied'] or payload['added'] + payload['updated'] > payload['applied']):
                    raise ValueError('批量回执内容无法判读')
                revision(payload['shelf']['revision'])
            else:
                if (set(payload) - {'feedback'} != {'request_id', 'project_id', 'paper_id', 'action', 'project_revision', 'changed'}
                        or payload['action'] not in ACTIONS or type(payload['changed']) is not bool
                        or ('feedback' in payload and payload['feedback'] not in ('ok', 'skipped_old_schema'))):
                    raise ValueError('文献回执内容无法判读')
                paper_id(payload['paper_id']); revision(payload['project_revision'])
            if digest is not None and row['request_hash'] != digest:
                raise ProjectConflict('请求号已绑定另一份正文；本次没有覆盖文献')
            return dict(payload, replayed=True)
        except (ValueError, TypeError, KeyError) as exc:
            # 冲突类型单独传递，存储异常不能伪装为尚未提交。
            if isinstance(exc, ProjectConflict):
                raise
            raise ProjectStorageError('课题文献变更回执损坏') from exc

    def receipt(self, pid, rid):
        identifier(pid); identifier(rid)
        with self.connection() as conn:
            result = self._receipt(conn, rid, pid)
            if result is None:
                raise KeyError('该请求尚无保存回执；请继续使用原请求号核对或重试')
            return result

    def list(self, pid, include_removed=False):
        identifier(pid)
        with self.connection() as conn:
            project = self.projects.read(conn, pid)
            rows = self._rows(conn, pid)
        return self._view(project, rows, include_removed, _identities)

    @staticmethod
    def _rows(conn, pid):
        return [_row(row) for row in conn.execute(
            'SELECT * FROM project_papers WHERE project_id=? ORDER BY created_at DESC,paper_id', (pid,))]

    @staticmethod
    def _view(project, rows, include_removed, identity_lookup):
        chosen = [row for row in rows if include_removed or row['state'] == 'active']
        reason = ''
        try:
            identities = identity_lookup([row['paper_id'] for row in chosen]) if chosen else {}
        except Exception as exc:
            identities = None; reason = str(exc)
        for item in chosen:
            title = identities.get(item['paper_id']) if identities is not None else None
            state = ('unavailable' if identities is None else 'missing' if title is None
                     else 'changed' if title != item['title_at_add'] else 'available')
            item.update(paper_state=state, title=title, paper_reason=(
                reason if state == 'unavailable' else
                '原论文已不在当前本机库中，入架记录仍保留。' if state == 'missing' else
                '当前标题与入架时不同；请核对论文身份。' if state == 'changed' else ''))
        return {'project_id': project['id'], 'revision': project['revision'], 'project_status': project['status'],
                'items': chosen, 'total_saved': len(rows),
                'library_state': 'unavailable' if identities is None else 'ok', 'library_reason': reason}

    def change(self, pid, body, *, connection=None, identity_lookup=None, feedback_writer=None):
        identifier(pid); values = _body(body)
        digest = fingerprint({'project_id': pid, **values})
        rid, key, action = values['request_id'], values['paper_id'], values['action']
        identity_lookup = _identities if identity_lookup is None else identity_lookup
        feedback_writer = _feedback if feedback_writer is None else feedback_writer
        with self.connection() if connection is None else nullcontext(connection) as conn:
            if connection is None:
                conn.execute('BEGIN IMMEDIATE')
            previous = self._receipt(conn, rid, pid, digest)
            if previous is not None:
                return previous
            project = self.projects.read(conn, pid)
            self.projects.check_version(project, values['revision'])
            if project['status'] != 'active':
                raise ProjectConflict('课题已归档，请先恢复再修改文献架')
            if conn.execute('SELECT count(*) FROM project_paper_receipts WHERE project_id=?', (pid,)).fetchone()[0] >= MAX_RECEIPTS:
                raise ValueError(f'每课题最多保存 {MAX_RECEIPTS} 个文献变更回执，未清理已有记录')
            raw = conn.execute('SELECT * FROM project_papers WHERE project_id=? AND paper_id=?', (pid, key)).fetchone()
            row = _row(raw) if raw is not None else None
            changed = False; now = time.time()
            feedback = None
            if action == 'add':
                if row is not None:
                    if row['state'] == 'removed':
                        raise ProjectConflict('该论文已被移出，请使用恢复操作保留原备注')
                else:
                    if conn.execute('SELECT count(*) FROM project_papers WHERE project_id=?', (pid,)).fetchone()[0] >= MAX_PAPERS:
                        raise ValueError(f'每课题最多保存 {MAX_PAPERS} 篇文献（含移出）')
                    title = identity_lookup([key]).get(key)
                    if title is None:
                        raise KeyError('论文不在当前本机库中；没有创建替代论文')
                    if not title.strip() or len(title) > 1000:
                        raise ProjectStorageError('原论文标题为空或超过入架容量')
                    feedback = feedback_writer(key, pid, 'project')
                    conn.execute('INSERT INTO project_papers VALUES (?,?,?,?,?,?,?,?)',
                                 (pid, key, title, '', 'unread', 'active', now, now))
                    changed = True
            else:
                if row is None:
                    raise KeyError('论文尚未加入此课题')
                if action == 'edit':
                    if row['state'] != 'active':
                        raise ProjectConflict('请先恢复文献，再编辑备注')
                    changed = row['note'] != values['note'] or row['reading_status'] != values['reading_status']
                    if values['reading_status'] == 'read' and row['reading_status'] != 'read':
                        feedback_writer(key, pid, 'read')
                    if changed:
                        conn.execute('UPDATE project_papers SET note=?,reading_status=?,updated_at=? WHERE project_id=? AND paper_id=?',
                                     (values['note'], values['reading_status'], now, pid, key))
                else:
                    state = 'removed' if action == 'remove' else 'active'
                    changed = row['state'] != state
                    if changed:
                        conn.execute('UPDATE project_papers SET state=?,updated_at=? WHERE project_id=? AND paper_id=?', (state, now, pid, key))
            if changed:
                conn.execute('UPDATE research_projects SET revision=revision+1,updated_at=? WHERE id=?', (now, pid))
            result = {'request_id': rid, 'project_id': pid, 'paper_id': key, 'action': action,
                      'project_revision': project['revision']+int(changed), 'changed': changed}
            if feedback is not None:
                result['feedback'] = feedback
            conn.execute('INSERT INTO project_paper_receipts VALUES (?,?,?,?,?)',
                         (rid, pid, digest, fingerprint(result), json.dumps(result, ensure_ascii=False)))
            return dict(result, replayed=False)

    def batch_change(self, pid, body, *, identity_lookup=None, feedback_writer=None):
        identifier(pid)
        items = _batch_items(body)
        rid, expected = identifier(body['request_id']), revision(body['revision'])
        digest = fingerprint({'project_id': pid, **body})
        lookup = _identities if identity_lookup is None else identity_lookup
        writer = _feedback if feedback_writer is None else feedback_writer
        with self.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = self._receipt(conn, rid, pid, digest)
            if previous is not None:
                return {k: previous[k] for k in ('shelf', 'applied', 'added', 'updated', 'replayed')}
            project = self.projects.read(conn, pid)
            self.projects.check_version(project, expected)
            if project['status'] != 'active':
                raise ProjectConflict('课题已归档，请先恢复再修改文献架')
            if conn.execute('SELECT count(*) FROM project_paper_receipts WHERE project_id=?', (pid,)).fetchone()[0] >= MAX_RECEIPTS:
                raise ValueError(f'每课题最多保存 {MAX_RECEIPTS} 个文献变更回执')
            rows = {row['paper_id']: row for row in self._rows(conn, pid)}
            new = [key for key in items if key not in rows]
            if len(rows) + len(new) > MAX_PAPERS:
                raise ValueError(f'每课题最多保存 {MAX_PAPERS} 篇文献（含移出）')
            if any(rows[key]['state'] == 'removed' for key in items if key in rows):
                raise ProjectConflict('请先恢复已移出的文献，再批量编辑')
            titles = lookup(new) if new else {}
            if any(key not in titles for key in new):
                raise KeyError('至少一篇论文不在当前本机库中；本批文献未保存')
            if any(not isinstance(titles[key], str) or not titles[key].strip() or len(titles[key]) > 1000 for key in new):
                raise ProjectStorageError('原论文标题为空或超过入架容量')
            now, updated = time.time(), 0
            feedback = []
            for key, item in items.items():
                row = rows.get(key)
                old_note, old_status = (row['note'], row['reading_status']) if row else ('', 'unread')
                note = item.get('note', old_note)
                status = item.get('reading_status', old_status)
                if row is None:
                    conn.execute('INSERT INTO project_papers VALUES (?,?,?,?,?,?,?,?)',
                                 (pid, key, titles[key], note, status, 'active', now, now))
                    feedback.append((key, 'project'))
                elif (note, status) != (old_note, old_status):
                    conn.execute('UPDATE project_papers SET note=?,reading_status=?,updated_at=? WHERE project_id=? AND paper_id=?',
                                 (note, status, now, pid, key))
                    updated += 1
                if status == 'read' and old_status != 'read':
                    feedback.append((key, 'read'))
            conn.execute('UPDATE research_projects SET revision=revision+1,updated_at=? WHERE id=?', (now, pid))
            project = self.projects.read(conn, pid)
            result = dict(shelf=self._view(project, self._rows(conn, pid), False, lookup),
                          applied=len(items), added=len(new), updated=updated)
            receipt = dict(result, request_id=rid, project_id=pid, action='batch')
            conn.execute('INSERT INTO project_paper_receipts VALUES (?,?,?,?,?)',
                         (rid, pid, digest, fingerprint(receipt), json.dumps(receipt, ensure_ascii=False)))
        # 课题库与回执已提交。单条反馈失败时继续写其余反馈。
        for key, state in feedback:
            try:
                writer(key, pid, state)
            except Exception as exc:
                logger.warning('课题 %s 的论文 %s 写入 %s 反馈失败：%s', pid, key, state, exc)
        return dict(result, replayed=False)


def register_project_paper_routes(app):
    from fastapi import HTTPException

    def call(operation):
        try:
            return {'status': 'ok', **operation()}
        except ProjectConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ProjectStorageError, OSError, sqlite3.Error) as exc:
            raise HTTPException(503, '课题文献架不可用：'+str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from exc

    @app.get('/api/research-projects/{project_id}/papers')
    def list_shelf(project_id: str, include_removed: bool = False):
        return call(lambda: {'shelf': PaperShelfStore().list(project_id, include_removed)})

    @app.post('/api/research-projects/{project_id}/papers/changes')
    def change_shelf(project_id: str, body: dict):
        return call(lambda: {'receipt': PaperShelfStore().change(project_id, body)})

    @app.post('/api/research-projects/{project_id}/papers/batch')
    def batch_shelf(project_id: str, body: dict):
        return call(lambda: PaperShelfStore().batch_change(project_id, body))

    @app.get('/api/research-projects/{project_id}/papers/search')
    def search_shelf(project_id: str, q: str = '', offset: int = 0):
        return call(lambda: search_papers(project_id, q, offset))

    @app.get('/api/research-projects/{project_id}/papers/excerpts')
    def browse_excerpts(project_id: str, paper_id: str, q: str = '', offset: int = 0, chunk_id: Optional[int] = None, start: int = 0):
        from app.backend.project_excerpts import browse
        return call(lambda: {'excerpts': browse(project_id, paper_id, q, offset, chunk_id, start)})

    @app.post('/api/research-projects/{project_id}/papers/context/preview')
    def preview_materials(project_id: str, body: dict):
        from app.backend.project_materials import preview
        return call(lambda: {'material': preview(project_id, body)})

    @app.get('/api/research-projects/{project_id}/papers/requests/{request_id}')
    def read_receipt(project_id: str, request_id: str):
        return call(lambda: {'receipt': PaperShelfStore().receipt(project_id, request_id)})
