"""科研项目连接目标、实际任务与运行；用户阶段不等于科研验收结论。"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

from core.paths import data_path

STAGES = ('literature', 'idea', 'idea_review', 'experiment', 'writing', 'paper_review', 'rebuttal', 'framing')
MAX_PROJECTS = 200
MAX_TASKS = 50


class ProjectConflict(ValueError):
    """旧界面不能覆盖另一轮编辑。"""


class ProjectStorageError(OSError):
    """已有记录损坏，不能冒充没有项目。"""


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{32}', value):
        raise ValueError('项目、任务或请求号须为 32 位小写十六进制文本')
    return value


def revision(value):
    if type(value) is not int or not 1 <= value <= 2**53 - 1:
        raise ValueError('请提供当前项目的整数 revision')
    return value


def fields(body, *, creating=False):
    allowed = {'title', 'objective', 'stage'} | ({'request_id'} if creating else {'revision', 'status'})
    if set(body) - allowed or (creating and not {'title', 'objective', 'request_id'} <= set(body)):
        raise ValueError('项目字段不完整或含不支持的字段')
    out = dict(body)
    for key, limit in (('title', 120), ('objective', 3000)):
        if key in out:
            value = out[key]
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
                raise ValueError(f'{key} 须为 1 至 {limit} 字符的文本')
            out[key] = value.strip()
    if 'stage' in out and out['stage'] not in STAGES:
        raise ValueError('未知的科研阶段')
    if 'status' in out and out['status'] not in ('active', 'archived'):
        raise ValueError('项目状态须为 active 或 archived')
    if creating:
        out['request_id'] = identifier(out['request_id'])
        out.setdefault('stage', 'literature')
    else:
        revision(out.get('revision'))
        if set(out) == {'revision'}:
            raise ValueError('没有提供项目修改内容')
    return out


def _project(row):
    data = dict(row)
    try:
        identifier(data['id']); revision(data['revision'])
        fields({k: data[k] for k in ('title', 'objective', 'stage', 'status', 'revision')})
        if any(type(data[k]) not in (int, float) or not math.isfinite(data[k]) or data[k] <= 0
               for k in ('created_at', 'updated_at')):
            raise ValueError('项目时间无法判读')
        if not isinstance(data['request_hash'], str) or not re.fullmatch(r'[a-f0-9]{64}', data['request_hash']):
            raise ValueError('创建回执损坏')
    except (ValueError, KeyError, TypeError) as exc:
        raise ProjectStorageError('项目记录无法判读') from exc
    data.pop('request_hash')
    return data


def _request_digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _fork_fields(body, paper_id, max_papers):
    if not isinstance(body, dict):
        raise ValueError('分拆请求须为对象')
    extra = {'paper_ids', 'copy_all_papers', 'direction_tags', 'copy_active_directions'}
    values = fields({k: v for k, v in body.items() if k not in extra}, creating=True)
    if 'stage' not in body:
        values.pop('stage')
    if 'paper_ids' in body:
        papers = body['paper_ids']
        if not isinstance(papers, list) or len(papers) > max_papers:
            raise ValueError(f'paper_ids 须为至多 {max_papers} 项的列表')
        values['paper_ids'] = list(dict.fromkeys(paper_id(key) for key in papers))
    copy_all = body.get('copy_all_papers', False)
    if type(copy_all) is not bool:
        raise ValueError('copy_all_papers 须为布尔值')
    values['copy_all_papers'] = copy_all
    copy_active = body.get('copy_active_directions', False)
    if type(copy_active) is not bool:
        raise ValueError('copy_active_directions 须为布尔值')
    tags = body.get('direction_tags', [])
    if (not isinstance(tags, list) or len(tags) > 8
            or any(not isinstance(tag, str) or not 1 <= len(tag.strip()) <= 40 or '/' in tag for tag in tags)):
        raise ValueError('direction_tags 须为至多 8 个合法方向标签')
    # None 表示复制全部生效方向，空列表表示不复制（沿用已有回执摘要）。
    values['direction_tags'] = None if copy_active and 'direction_tags' not in body else list(
        dict.fromkeys(tag.strip() for tag in tags))
    return values


class ProjectStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else data_path('research_projects.db')

    @contextmanager
    def connection(self):
        if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
            raise ProjectStorageError('项目库须为普通文件')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('CREATE TABLE IF NOT EXISTS research_projects (id TEXT PRIMARY KEY, title TEXT NOT NULL, objective TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, request_hash TEXT NOT NULL)')
            conn.execute('CREATE TABLE IF NOT EXISTS project_tasks (project_id TEXT NOT NULL, task_id TEXT NOT NULL, title_at_link TEXT NOT NULL, linked_at REAL NOT NULL, PRIMARY KEY(project_id,task_id))')
            conn.commit()
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def read(conn, pid):
        row = conn.execute('SELECT * FROM research_projects WHERE id=?', (pid,)).fetchone()
        if row is None:
            raise KeyError('科研项目不存在')
        return _project(row)

    @staticmethod
    def check_version(project, expected):
        if project['revision'] != revision(expected):
            raise ProjectConflict('项目已被修改，请重新读取后再保存；本次未覆盖')

    def list(self, include_archived=False):
        with self.connection() as conn:
            rows = conn.execute('SELECT * FROM research_projects ORDER BY updated_at DESC,id').fetchall()
            # 先核验再过滤：损坏状态不能把记录静默藏掉。
            projects = [_project(row) for row in rows]
            return [p for p in projects if include_archived or p['status'] == 'active']

    def get(self, pid):
        identifier(pid)
        with self.connection() as conn:
            project = self.read(conn, pid)
            rows = conn.execute('SELECT * FROM project_tasks WHERE project_id=? ORDER BY linked_at,task_id', (pid,)).fetchall()
            links = []
            for row in rows:
                try:
                    link = dict(row); identifier(link['task_id'])
                    if (not isinstance(link['title_at_link'], str) or not 1 <= len(link['title_at_link']) <= 300
                            or type(link['linked_at']) not in (int,float) or not math.isfinite(link['linked_at'])):
                        raise ValueError('关联内容无法判读')
                except (ValueError, TypeError, KeyError) as exc:
                    raise ProjectStorageError('项目的任务关联损坏') from exc
                links.append(link)
            return dict(project, tasks=links)

    def create(self, body, *, connection=None):
        values = fields(body, creating=True)
        pid = values.pop('request_id')
        digest = _request_digest(values)
        with self.connection() if connection is None else nullcontext(connection) as conn:
            if connection is None:
                conn.execute('BEGIN IMMEDIATE')
            previous = conn.execute('SELECT * FROM research_projects WHERE id=?', (pid,)).fetchone()
            if previous is not None:
                result = _project(previous)
                if previous['request_hash'] != digest:
                    raise ProjectConflict('创建请求号已绑定另一份内容；本次未另建项目')
                return dict(result, replayed=True)
            return dict(self._insert(conn, pid, values, digest), replayed=False)

    def _insert(self, conn, pid, values, digest):
        if conn.execute('SELECT count(*) FROM research_projects').fetchone()[0] >= MAX_PROJECTS:
            raise ValueError(f'最多保存 {MAX_PROJECTS} 个项目（含归档）')
        now = time.time()
        conn.execute('INSERT INTO research_projects VALUES (?,?,?,?,?,?,?,?,?)',
                     (pid, values['title'], values['objective'], values['stage'], 'active', 1, now, now, digest))
        return self.read(conn, pid)

    def fork_project(self, source_pid, body):
        from app.backend.project_directions import DirectionStore
        from app.backend.project_papers import MAX_PAPERS, PaperShelfStore, paper_id

        identifier(source_pid)
        values = _fork_fields(body, paper_id, MAX_PAPERS)
        pid = values.pop('request_id')
        digest = _request_digest({'source_project_id': source_pid, **values})
        shelf = PaperShelfStore(self.path)
        with shelf.connection() as conn:
            DirectionStore._prepare(conn)
            conn.execute('''CREATE TABLE IF NOT EXISTS project_fork_receipts (
                project_id TEXT PRIMARY KEY, payload TEXT NOT NULL, payload_hash TEXT NOT NULL)''')
            conn.execute('BEGIN IMMEDIATE')
            previous = conn.execute('SELECT request_hash FROM research_projects WHERE id=?', (pid,)).fetchone()
            if previous is not None:
                if previous['request_hash'] != digest:
                    raise ProjectConflict('请求号已绑定另一份课题请求；本次未另建项目')
                receipt = conn.execute('SELECT payload,payload_hash FROM project_fork_receipts WHERE project_id=?',
                                       (pid,)).fetchone()
                try:
                    result = json.loads(receipt['payload'])
                    if _request_digest(result) != receipt['payload_hash']:
                        raise ValueError('分拆回执摘要不符')
                except (TypeError, ValueError) as exc:
                    raise ProjectStorageError('课题分拆回执损坏') from exc
                return dict(result, replayed=True)

            source = self.read(conn, source_pid)
            values.setdefault('stage', source['stage'])
            project = self._insert(conn, pid, values, digest)
            selected = set(values.get('paper_ids', []))
            copy_all = values['copy_all_papers'] and 'paper_ids' not in values
            papers = [row for row in shelf._rows(conn, source_pid)
                      if row['state'] == 'active' and (copy_all or row['paper_id'] in selected)] if copy_all or selected else []
            conn.executemany('INSERT INTO project_papers VALUES (?,?,?,?,?,?,?,?)',
                             ((pid, row['paper_id'], row['title_at_add'], row['note'], row['reading_status'],
                               'active', row['created_at'], project['created_at']) for row in papers))
            copied_directions = self._fork_directions(conn, source_pid, project, values['direction_tags'])
            result = dict(project=dict(project, tasks=[]), source_project_id=source_pid,
                          copied_papers=len(papers), copied_directions=copied_directions)
            conn.execute('INSERT INTO project_fork_receipts VALUES (?,?,?)',
                         (pid, json.dumps(result, ensure_ascii=False), _request_digest(result)))
            return dict(result, replayed=False)

    @staticmethod
    def _fork_directions(conn, source_pid, project, tags):
        from app.backend.project_directions import _encode, _row

        if tags == []:
            return 0
        row = conn.execute("SELECT * FROM project_directions WHERE project_id=? AND status='active'",
                           (source_pid,)).fetchone()
        if row is None:
            return 0
        active = _row(row)
        selected = [item for item in active['body']['directions'] if tags is None or item['tag'] in tags]
        if selected:
            now = project['created_at']
            origin = dict(source_project_id=source_pid, source_direction_version=active['version'])
            conn.execute('INSERT INTO project_directions VALUES (?,?,?,?,?,?,?,?,?)',
                         (project['id'], 1, 'active', _encode(dict(active['body'], directions=selected)),
                          active['source'], _encode(origin), '', now, now))
        return len(selected)

    def update(self, pid, body):
        identifier(pid); values = fields(body)
        expected = values.pop('revision')
        with self.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = self.read(conn, pid); self.check_version(current, expected)
            values.update(revision=current['revision']+1, updated_at=time.time())
            conn.execute('UPDATE research_projects SET '+','.join(k+'=?' for k in values)+' WHERE id=?', (*values.values(),pid))
            return self.read(conn, pid)

    def link(self, pid, body, *, remove=False):
        identifier(pid)
        if set(body) != {'task_id', 'revision'}:
            raise ValueError('关联请求须为 task_id 和 revision')
        tid = identifier(body['task_id']); expected = revision(body['revision'])
        task = None
        if not remove:
            from app.backend.tasks import TaskStore
            task = TaskStore().get(tid)
            if task['source_status'] == 'unavailable' or task.get('plan_status') == 'unavailable':
                raise ProjectStorageError('任务的论文来源无法读取，未建立关联')
        with self.connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = self.read(conn, pid); self.check_version(current, expected)
            if current['status'] != 'active':
                raise ProjectConflict('归档项目请先恢复，再调整任务关联')
            if remove:
                changed = conn.execute('DELETE FROM project_tasks WHERE project_id=? AND task_id=?', (pid,tid)).rowcount
            else:
                exists = conn.execute('SELECT 1 FROM project_tasks WHERE project_id=? AND task_id=?', (pid,tid)).fetchone()
                if not exists and conn.execute('SELECT count(*) FROM project_tasks WHERE project_id=?', (pid,)).fetchone()[0] >= MAX_TASKS:
                    raise ValueError(f'每个项目最多关联 {MAX_TASKS} 个任务')
                changed = conn.execute('INSERT OR IGNORE INTO project_tasks VALUES (?,?,?,?)', (pid,tid,task['title'],time.time())).rowcount
            if changed:
                conn.execute('UPDATE research_projects SET revision=revision+1,updated_at=? WHERE id=?', (time.time(),pid))
            return self.read(conn, pid)


def project_detail(pid):
    from app.backend.tasks import TaskStore
    from workflows.history import RunHistory
    project = ProjectStore().get(pid)
    for item in project['tasks']:
        item.update(state='available', task=None, run_state='not_checked', latest_run=None)
        try:
            task = TaskStore().get(item['task_id'])
            if task['source_status'] == 'unavailable' or task.get('plan_status') == 'unavailable':
                raise ProjectStorageError('任务的已登记论文来源损坏')
            item['task'] = task
        except KeyError:
            item.update(state='missing', reason='原任务已不存在；保留关联时的标题，未创建替代任务。')
            continue
        except Exception as exc:
            item.update(state='unavailable', reason='任务读取失败：'+str(exc))
            continue
        try:
            page = RunHistory().for_task(item['task_id'], limit=1)
            item.update(run_state='ok', run_count=page['total'], latest_run=page['runs'][0] if page['runs'] else None)
        except Exception as exc:
            item.update(run_state='unavailable', run_reason='运行账本读取失败：'+str(exc))
    return project


def register_research_project_routes(app):
    from fastapi import HTTPException
    from fastapi.responses import JSONResponse
    from app.backend.objective_drafting import draft_objective
    from app.backend.paper_tasks import TaskSourceError

    def call(operation):
        try:
            return {'status': 'ok', **operation()}
        except ProjectConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ProjectStorageError, OSError, sqlite3.Error, TaskSourceError) as exc:
            raise HTTPException(503, '科研项目不可用：'+str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from exc

    @app.get('/api/research-projects')
    def list_projects(include_archived: bool = False):
        return call(lambda: {'projects': ProjectStore().list(include_archived), 'stages': list(STAGES)})

    @app.post('/api/research-projects', status_code=201)
    def create_project(body: dict):
        return call(lambda: {'project': ProjectStore().create(body)})

    @app.post('/api/research-projects/objective-draft')
    def generate_objective_draft(body: dict):
        return call(lambda: draft_objective(body))

    @app.post('/api/research-projects/{project_id}/fork', status_code=201, responses={200: {'description': '已保存的分拆回执'}})
    def fork_project(project_id: str, body: dict):
        result = call(lambda: ProjectStore().fork_project(project_id, body))
        return JSONResponse(result, status_code=200 if result['replayed'] else 201)

    @app.get('/api/research-projects/{project_id}')
    def read_project(project_id: str):
        return call(lambda: {'project': project_detail(project_id)})

    @app.patch('/api/research-projects/{project_id}')
    def update_project(project_id: str, body: dict):
        return call(lambda: {'project': ProjectStore().update(project_id, body)})

    @app.put('/api/research-projects/{project_id}/tasks')
    def link_task(project_id: str, body: dict):
        return call(lambda: {'project': ProjectStore().link(project_id, body)})

    @app.delete('/api/research-projects/{project_id}/tasks')
    def unlink_task(project_id: str, body: dict):
        return call(lambda: {'project': ProjectStore().link(project_id, body, remove=True)})
