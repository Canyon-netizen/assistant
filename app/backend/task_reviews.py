"""C-074-8：真实科研证据的结构核对与人工验收，同库原子记录。

文件指纹只证明所读文件的身份，不替用户判断科研质量。历史决定不可改写；
当前文件变化、后续运行与人工完成标记分别报告。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import time

from app.backend.paper_tasks import TaskSourceError
from workflows.history import RunHistory, TERMINAL, artifact_path, validate_run_id

MAX_FILE = 32 * 1024 * 1024
MAX_TOTAL = 64 * 1024 * 1024
MAX_REFS = 16
DECISIONS = {'accepted': '人工验收通过', 'needs_work': '需要修改', 'insufficient_evidence': '证据不足'}


class ReviewConflict(ValueError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{32}', value):
        raise ValueError('请求号或任务号须为 32 位小写十六进制')
    return value


def migrate(conn):
    if 'review_revision' not in {row[1] for row in conn.execute('PRAGMA table_info(research_tasks)')}:
        conn.execute('ALTER TABLE research_tasks ADD COLUMN review_revision INTEGER NOT NULL DEFAULT 0')
    conn.execute('''CREATE TABLE IF NOT EXISTS task_reviews (
        request_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, sequence INTEGER NOT NULL,
        request_hash TEXT NOT NULL, payload_hash TEXT NOT NULL, payload TEXT NOT NULL,
        UNIQUE(task_id, sequence))''')


def _record(row):
    def pairs(items):
        out = {}
        for key, val in items:
            if key in out:
                raise ValueError('验收记录字段重复')
            out[key] = val
        return out
    try:
        item = json.loads(row['payload'], object_pairs_hook=pairs)
        if (digest(item) != row['payload_hash'] or item['request_id'] != row['request_id']
                or item['task_id'] != row['task_id'] or item['sequence'] != row['sequence']
                or digest(item['request']) != row['request_hash']
                or item['decision'] not in DECISIONS or item['author'] != 'human'
                or not isinstance(item['evidence'], list) or item['schema'] != 1):
            raise ValueError('验收记录身份或指纹不一致')
        return item
    except (KeyError, TypeError, ValueError) as exc:
        raise TaskSourceError('验收记录缺失或损坏，不能视为从未验收') from exc


def _records(conn, tid, revision):
    rows = conn.execute('SELECT * FROM task_reviews WHERE task_id=? ORDER BY sequence', (tid,)).fetchall()
    if type(revision) is not int or not 0 <= revision <= 200 or len(rows) != revision:
        raise TaskSourceError('任务验收序号与已存记录不一致')
    items = [_record(row) for row in rows]
    if [r['sequence'] for r in items] != list(range(1, revision + 1)):
        raise TaskSourceError('任务验收序号不连续')
    return items


def read_summary(conn, tid, revision):
    try:
        items = _records(conn, tid, revision)
        last = items[-1] if items else None
        return {'review_state': 'recorded' if last else 'none', 'review_reason': '',
            'review_summary': ({'request_id': last['request_id'], 'decision': last['decision'],
                'run_id': last['run']['run_id'], 'created_at': last['created_at'],
                'label': DECISIONS[last['decision']] + ' · 需核对当前证据'} if last else None)}
    except TaskSourceError as exc:
        return {'review_state': 'unavailable', 'review_reason': str(exc), 'review_summary': None}


def task_version(task):
    return digest({key: task.get(key) for key in ('id', 'title', 'task_status', 'due_at',
        'remind_before_minutes', 'revision', 'updated_at', 'source', 'plan_context')})


def projection(run):
    # 不复制参数、模型提示及任意输出值，防止把无关隐私带入验收记录。
    if not isinstance(run.get('steps'), list) or len(run['steps']) > 500:
        raise TaskSourceError('运行步骤无法判读或超出验收上限')
    steps = []
    for step in run['steps']:
        if not isinstance(step, dict) or not isinstance(step.get('id'), str):
            raise TaskSourceError('运行步骤身份无法判读')
        steps.append({k: step.get(k) for k in ('id', 'status', 'error', 'warning',
            'accept_declared', 'accept', 'accept_detail', 'output_path', 'bundle_path')})
    if len({s['id'] for s in steps}) != len(steps):
        raise TaskSourceError('运行步骤身份重复')
    value = {**{k: run.get(k) for k in ('run_id', 'name', 'status', 'started_ts', 'ended_ts',
        'task_context', 'task_request_hash', 'template_sha256')}, 'steps': steps}
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode()) > 262144:
        raise TaskSourceError('运行验收摘要超过 256 KiB，不能省略后冒充完整核对')
    return value


def _open_artifact(target, root):
    """逐层 dir_fd + O_NOFOLLOW，目录置换也不能把读取带出产物目录。"""
    base = (root / 'workflow_runs').resolve()
    parts = target.relative_to(base).parts
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = child
        return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)


def probe(path, root, budget):
    result = {'path': path, 'state': 'unavailable', 'reason': '', 'size': None, 'sha256': None}
    try:
        if not isinstance(path, str) or len(path) > 4096:
            raise ValueError('产物路径无法判读')
        target = artifact_path(path, root)
        # 已解析边界后仍禁用最后一段符号链接；目录置换后再验证真实路径与文件身份。
        fd = _open_artifact(target, root)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError('不是普通文件')
            result['size'] = before.st_size
            if before.st_size == 0:
                return {**result, 'state': 'empty', 'reason': '文件为空，不能用作通过依据'}
            if before.st_size > MAX_FILE or before.st_size > budget:
                return {**result, 'state': 'oversize', 'reason': '单文件最多 32 MiB，本次合计最多 64 MiB'}
            h, count = hashlib.sha256(), 0
            while True:
                chunk = os.read(fd, min(65536, before.st_size + 1 - count))
                if not chunk:
                    break
                count += len(chunk); h.update(chunk)
                if count > before.st_size:
                    break
            after = os.fstat(fd)
            current = artifact_path(path, root).stat()
            identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            if identity(before) != identity(after) or identity(after) != identity(current) or count != before.st_size:
                return {**result, 'state': 'unstable', 'reason': '读取期间文件或路径发生变化，请重新核对'}
            return {**result, 'state': 'ready', 'reason': '', 'sha256': h.hexdigest()}
        finally:
            os.close(fd)
    except FileNotFoundError:
        return {**result, 'state': 'missing', 'reason': '已登记产物不存在'}
    except (ValueError, OSError) as exc:
        return {**result, 'reason': str(exc)}


class TaskReviewStore:
    def __init__(self, tasks=None, history=None):
        from app.backend.tasks import TaskStore
        self.tasks = tasks or TaskStore()
        self.history = history or RunHistory()

    def _task(self, conn, tid):
        identifier(tid)
        row = conn.execute('SELECT * FROM research_tasks WHERE id=?', (tid,)).fetchone()
        if row is None:
            raise KeyError(tid)
        task = self.tasks._task(conn, row, time.time())
        if task['source_status'] == 'unavailable' or task['plan_status'] == 'unavailable':
            raise TaskSourceError('原任务来源不可用，不能无来源验收')
        if task['review_state'] == 'unavailable':
            raise TaskSourceError(task['review_reason'])
        return task

    def _prepare(self, task, body):
        if not isinstance(body, dict) or set(body) - {'run_id', 'criteria'} or 'run_id' not in body:
            raise ValueError('请提供实际运行号与普通任务的验收要求')
        run = self.history.get(validate_run_id(body['run_id']))
        if run['status'] not in TERMINAL or run.get('history_status', {}).get('state') != 'ok':
            raise ReviewConflict('运行尚未结束或账本未保存，不能验收')
        ctx = run.get('task_context') or {}
        if (ctx.get('id') != task['id'] or ctx.get('source') != task['source']
                or ctx.get('plan') != task['plan_context']):
            raise ReviewConflict('运行与原任务或批准时计划不一致')
        criteria = task['plan_context']['step']['acceptance'] if task['plan_context'] else body.get('criteria')
        if not isinstance(criteria, str) or not criteria.strip() or len(criteria) > 600:
            raise ValueError('请填写 1 至 600 字的验收要求')
        criteria = criteria.strip()
        if task['plan_context'] and body.get('criteria', criteria) != criteria:
            raise ReviewConflict('计划任务须使用批准时的验收要求')
        view = projection(run)
        warnings = []
        if run['status'] != 'ok':
            warnings.append('实际运行状态为 ' + run['status'])
        refs, budget = [], MAX_TOTAL
        for step in view['steps']:
            if step['status'] != 'ok': warnings.append(step['id'] + '：步骤未成功')
            if step['warning']: warnings.append(step['id'] + '：' + str(step['warning']))
            if not step['accept_declared'] or step['accept'] != 'passed':
                warnings.append(step['id'] + '：机器验收 ' + str(step['accept'] or '未声明'))
            for field, kind in (('output_path', 'output'), ('bundle_path', 'bundle')):
                if step[field] is None: continue
                key = step['id'] + ':' + kind
                if len(refs) >= MAX_REFS:
                    warnings.append('产物引用超过 16 项，本次只核对前 16 项'); continue
                item = probe(step[field], self.history.root, budget)
                item.update(key=key, step_id=step['id'], kind=kind)
                if item['state'] == 'ready': budget -= item['size']
                else: warnings.append(key + '：' + item['reason'])
                refs.append(item)
        if not refs: warnings.append('该运行没有登记可核对的产物')
        view = {'task_id': task['id'], 'task_version': task_version(task),
            'review_revision': task['review_revision'], 'criteria': criteria, 'run': view,
            'evidence': refs, 'warnings': list(dict.fromkeys(warnings)),
            'machine_scope': '仅核对任务来源、终态账本与文件身份；科研质量由用户判断'}
        view['context_digest'] = digest(view)
        return view

    def prepare(self, tid, body):
        with self.tasks._connection() as conn:
            return self._prepare(self._task(conn, tid), body)

    @staticmethod
    def _body(body):
        keys = {'request_id', 'review_revision', 'task_version', 'run_id', 'criteria',
            'context_digest', 'evidence_keys', 'decision', 'notes', 'acknowledge_limits', 'complete_task'}
        if not isinstance(body, dict) or set(body) != keys:
            raise ValueError('验收提交字段不完整或不支持')
        identifier(body['request_id']); validate_run_id(body['run_id'])
        if type(body['review_revision']) is not int or not 0 <= body['review_revision'] < 200:
            raise ValueError('验收序号须为 0 至 199，每任务最多 200 条记录')
        for field in ('task_version', 'context_digest'):
            if not isinstance(body[field], str) or not re.fullmatch(r'[a-f0-9]{64}', body[field]):
                raise ValueError('请重新准备验收摘要')
        for field, limit in (('criteria', 600), ('notes', 2000)):
            if not isinstance(body[field], str) or not body[field].strip() or len(body[field]) > limit:
                raise ValueError(field + ' 不能为空或超出长度限制')
        if not isinstance(body['decision'], str) or body['decision'] not in DECISIONS:
            raise ValueError('不支持的人工验收决定')
        if (not isinstance(body['evidence_keys'], list) or len(body['evidence_keys']) > MAX_REFS
                or any(not isinstance(k, str) or len(k) > 200 for k in body['evidence_keys'])
                or len(set(body['evidence_keys'])) != len(body['evidence_keys'])):
            raise ValueError('证据选择须为有限且不重复的已登记产物')
        if any(type(body[k]) is not bool for k in ('acknowledge_limits', 'complete_task')):
            raise ValueError('限制确认和完成任务须为明确的布尔值')
        if body['complete_task'] and body['decision'] != 'accepted':
            raise ValueError('只有人工通过且明确选择时才能完成任务')
        return body

    def submit(self, tid, body):
        identifier(tid); self._body(body)
        request_hash = digest(body)
        with self.tasks._connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            old = conn.execute('SELECT * FROM task_reviews WHERE request_id=?', (body['request_id'],)).fetchone()
            if old:
                item = _record(old)
                if old['task_id'] != tid or old['request_hash'] != request_hash:
                    raise ReviewConflict('该请求号已绑定不同验收内容；本次未再次提交')
                return {'review': item, 'replayed': True}
            task = self._task(conn, tid)
            if body['review_revision'] != task['review_revision'] or body['task_version'] != task_version(task):
                raise ReviewConflict('任务内容或验收记录已变化，请重新准备')
            prepared = self._prepare(task, {k: body[k] for k in ('run_id', 'criteria')})
            if body['context_digest'] != prepared['context_digest']:
                raise ReviewConflict('运行或产物已变化，请重新读取证据')
            evidence = {item['key']: item for item in prepared['evidence']}
            if any(key not in evidence for key in body['evidence_keys']):
                raise ValueError('只能选择本次运行登记的产物')
            selected = [evidence[k] for k in body['evidence_keys']]
            if body['decision'] == 'accepted':
                if not selected or any(item['state'] != 'ready' for item in selected):
                    raise ValueError('通过至少须选择一项可读非空产物，不能选择失效文件')
                if prepared['warnings'] and not body['acknowledge_limits']:
                    raise ValueError('请明确核对运行警告、失败或机器未通过验收的局限')
            # 文件和独立运行库不可参加 SQLite 事务；提交前再次有限核对，明确是此时快照。
            if prepared != self._prepare(task, {k: body[k] for k in ('run_id', 'criteria')}):
                raise ReviewConflict('提交核对期间证据发生变化，请重新准备')
            now, seq = time.time(), task['review_revision'] + 1
            if body['complete_task'] and task['task_status'] != 'completed':
                conn.execute("UPDATE research_tasks SET status='completed',updated_at=? WHERE id=?", (now, tid))
                row = conn.execute('SELECT * FROM research_tasks WHERE id=?', (tid,)).fetchone()
                self.tasks._event(conn, row, 'completed', now)
            conn.execute('UPDATE research_tasks SET review_revision=? WHERE id=?', (seq, tid))
            updated = self.tasks._task(conn, conn.execute('SELECT * FROM research_tasks WHERE id=?', (tid,)).fetchone(), now)
            # 此时记录还未插入，_task 的临时序号提示仅供内部使用，保存真实任务字段。
            item = {'schema': 1, 'request_id': body['request_id'], 'task_id': tid, 'sequence': seq,
                'author': 'human', 'created_at': now, 'decision': body['decision'], 'notes': body['notes'],
                'request': body, 'task': {k: task.get(k) for k in ('id', 'title', 'source', 'plan_context')},
                'task_version_after': task_version(updated), 'criteria': prepared['criteria'],
                'run': prepared['run'], 'evidence': selected, 'warnings': prepared['warnings'],
                'complete_task': body['complete_task'], 'machine_scope': prepared['machine_scope']}
            conn.execute('INSERT INTO task_reviews VALUES (?,?,?,?,?,?)', (body['request_id'], tid, seq,
                request_hash, digest(item), json.dumps(item, ensure_ascii=False, allow_nan=False)))
            return {'review': item, 'replayed': False}

    def request(self, tid, rid):
        identifier(tid); identifier(rid)
        with self.tasks._connection() as conn:
            row = conn.execute('SELECT * FROM task_reviews WHERE request_id=? AND task_id=?', (rid, tid)).fetchone()
            if row is None: raise KeyError(rid)
            return _record(row)

    def current(self, item, task=None):
        statuses = []
        budget = MAX_TOTAL
        for old in item['evidence']:
            p = probe(old['path'], self.history.root, budget)
            if p['state'] == 'ready':
                budget -= p['size']
                p['state'] = 'unchanged' if p['sha256'] == old['sha256'] else 'changed'
                p['reason'] = '' if p['state'] == 'unchanged' else '当前内容与人工验收时不同'
            statuses.append({**p, 'key': old['key']})
        state, reason, latest = 'unchanged', '', None
        try:
            run = self.history.get(item['run']['run_id'])
            if projection(run) != item['run']: state, reason = 'changed', '原运行账本与验收时不同'
            latest = self.history.for_task(item['task_id'], limit=1)['runs']
            latest = latest[0]['run_id'] if latest else None
        except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
            state, reason = 'unavailable', '运行账本不可用：' + str(exc)
        return {'checked_at': time.time(), 'evidence': statuses, 'run_state': state, 'run_reason': reason,
            'latest_run_id': latest, 'newer_run': bool(latest and latest != item['run']['run_id']),
            'task_state': 'missing' if task is None else 'unchanged' if task_version(task) == item['task_version_after'] else 'changed',
            'scope': '当前核对只覆盖所选证据；人工判断保留为历史决定'}

    def list(self, tid):
        with self.tasks._connection() as conn:
            task = self._task(conn, tid)
            items = _records(conn, tid, task['review_revision'])
        recent = list(reversed(items[-10:]))
        return {'task_id': tid, 'total': len(items), 'reviews': recent,
            'current': self.current(recent[0], task) if recent else None,
            'history_scope': '最近 10 条；可按已保存的请求号读取原始回执'}


def register_task_review_routes(app):
    from fastapi import Depends, HTTPException

    from app.backend.security import require_local_origin

    local = [Depends(require_local_origin)]

    def run(op):
        try: return {'status': 'ok', **op(TaskReviewStore())}
        except ReviewConflict as exc: raise HTTPException(409, str(exc)) from exc
        except ValueError as exc: raise HTTPException(422, str(exc)) from exc
        except KeyError as exc: raise HTTPException(404, str(exc.args[0])) from exc
        except (TaskSourceError, OSError, sqlite3.Error) as exc: raise HTTPException(503, '科研验收存储不可用：' + str(exc)) from exc
    base = '/api/proactive/task-reminders/{task_id}/reviews'
    @app.get(base, dependencies=local)
    def reviews(task_id: str): return run(lambda s: s.list(task_id))
    @app.post(base + '/prepare', dependencies=local)
    def prepare(task_id: str, body: dict): return run(lambda s: {'prepared': s.prepare(task_id, body)})
    @app.post(base, dependencies=local)
    def submit(task_id: str, body: dict): return run(lambda s: s.submit(task_id, body))
    @app.get(base + '/requests/{request_id}', dependencies=local)
    def receipt(task_id: str, request_id: str): return run(lambda s: {'review': s.request(task_id, request_id)})
