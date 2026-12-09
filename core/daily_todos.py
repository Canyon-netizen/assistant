"""今日待办偏好与推荐状态；真实任务统一写入 TaskStore。"""
import json
import re
import sqlite3
from datetime import datetime, time, timedelta
from uuid import uuid4
from core.quota_command_center import _data_dir, _file_lock, _now
from core.file_io import atomic_json_write
from core.briefing_format import extract_recommended_tasks
from app.backend.research_projects import ProjectStore
from app.backend.tasks import TaskStore

DEFAULT_SETTINGS = dict(default_due_time='18:00', default_remind_before_minutes=60, ask_feishu_calendar=True,
                        feishu_calendar_authorized=False, max_recommended_tasks=3, custom_focus='')


def validate_settings_patch(patch):
    if not isinstance(patch, dict) or set(patch) - DEFAULT_SETTINGS.keys():
        raise ValueError('不支持的设置字段')
    out = dict(patch)
    for key, value in out.items():
        if key == 'default_due_time':
            if not isinstance(value, str) or not re.fullmatch(r'\d{1,2}:\d{2}', value):
                raise ValueError('时间须为 HH:MM')
            h, m = map(int, value.split(':'))
            if not 0 <= h <= 23 or not 0 <= m <= 59:
                raise ValueError('时间超出范围')
            out[key] = f'{h:02d}:{m:02d}'
        elif key in ('default_remind_before_minutes', 'max_recommended_tasks'):
            low, high = (0, 10080) if key == 'default_remind_before_minutes' else (1, 5)
            if type(value) is not int or not low <= value <= high:
                raise ValueError('整数设置超出范围')
        elif key in ('ask_feishu_calendar', 'feishu_calendar_authorized'):
            if type(value) is not bool:
                raise ValueError('设置须为布尔值')
        elif not isinstance(value, str) or len(value) > 500:
            raise ValueError('关注重点须为至多 500 字符的文本')
    return out


def _path(data_dir):
    return _data_dir(data_dir) / 'daily_briefing_state.json'


def _read(path):
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        state = {}
    state['settings'] = DEFAULT_SETTINGS | state.get('settings', {})
    state.setdefault('recommendations', [])
    return state


def get_settings(data_dir=None):
    return _read(_path(data_dir))['settings']


def update_settings(patch, *, data_dir=None):
    patch = validate_settings_patch(patch)
    path = _path(data_dir)
    with _file_lock(path.with_suffix('.lock')):
        state = _read(path)
        state['settings'].update(patch)
        atomic_json_write(path, state)
        return state['settings']


def _today_due_timestamp(due_time, *, now=None):
    hhmm = validate_settings_patch(dict(default_due_time=due_time))['default_due_time']
    return datetime.combine((now or _now()).astimezone().date(), time.fromisoformat(hhmm)).astimezone().timestamp()


def _active(state):
    recs = state['recommendations']
    date = (state.get('latest_briefing') or {}).get('date') or max((r['date'] for r in recs), default='')
    return [r for r in recs if r['date'] == date][-12:]


def record_briefing_recommendations(
    date_str, markdown, *, mode='llm', file_path='', source='daily_work_briefing',
    max_tasks=None, data_dir=None, fallback_reason='', provider='', provider_label='',
    model='', relayed=False, primary_provider='', primary_provider_label='',
):
    path = _path(data_dir)
    with _file_lock(path.with_suffix('.lock')):
        state = _read(path)
        settings = state['settings']
        parsed = extract_recommended_tasks(markdown, max_tasks=max_tasks if max_tasks is not None else settings['max_recommended_tasks'], default_due_time=settings['default_due_time'], data_dir=data_dir)
        latest = dict(id='br_' + uuid4().hex[:10], date=date_str, generated_at=_now().isoformat(), mode=mode, fallback_reason=str(fallback_reason or '')[:200], markdown=markdown[:16000], file_path=str(file_path or ''), source=source)
        if provider:
            latest['provider'] = str(provider)[:80]
        if provider_label:
            latest['provider_label'] = str(provider_label)[:80]
        if model:
            latest['model'] = str(model)[:120]
        if relayed:
            latest['relayed'] = True
            if primary_provider:
                latest['primary_provider'] = str(primary_provider)[:80]
            if primary_provider_label:
                latest['primary_provider_label'] = str(primary_provider_label)[:80]
        retained = [r for r in state['recommendations'] if r['date'] != date_str or r['status'] == 'accepted' or r.get('task_id')]
        norm = lambda s: ''.join(s.casefold().split())
        retained_keys = {norm(r['title']) for r in retained if r['date'] == date_str}
        existing_todo_keys = {norm(t['title']) for t in list_today_todos(data_dir, include_completed=False)}
        keys = retained_keys | existing_todo_keys
        new = [dict(p, id='rec_' + uuid4().hex[:8], date=date_str, remind_before_minutes=settings['default_remind_before_minutes'], status='pending', task_id=None, calendar_synced=False, calendar_event_id=None, source=source, created_at=_now().isoformat()) for p in parsed if norm(p['title']) not in keys]
        state.update(latest_briefing=latest, recommendations=(retained + new)[-40:])
        atomic_json_write(path, state)
        return dict(latest_briefing=latest, new_recommendations=new, pending_recommendations=[r for r in _active(state) if r['status'] == 'pending'])


def _decorate(task, *, now=None):
    dt = datetime.fromtimestamp(task['due_at']).astimezone()
    ref = (now or _now()).astimezone()
    display = dt.strftime('%H:%M') if dt.date() == ref.date() else (f"{dt.month}/{dt.day} {dt.strftime('%H:%M')}" if dt.year == ref.year else dt.strftime('%Y/%m/%d %H:%M'))
    return dict(task, due_time_local=dt.strftime('%H:%M'), due_date_local=dt.strftime('%Y-%m-%d'), due_display_local=display)


def list_today_todos(data_dir=None, *, include_completed=True, now=None):
    path = _data_dir(data_dir) / 'tasks.db'
    if not path.exists():
        return []
    now = (now or _now()).astimezone()
    start = datetime.combine(now.date(), time()).astimezone().timestamp()
    end = datetime.combine(now.date() + timedelta(days=1), time()).astimezone().timestamp()
    result = []
    for task in TaskStore(path, read_only=True).list(include_completed=include_completed, now=now.timestamp()):
        today = start <= task['due_at'] < end
        if today or (task['task_status'] != 'completed' and (task['status'] == 'overdue' or task['task_status'] == 'in_progress')):
            result.append(dict(_decorate(task, now=now), is_today=today))
    return sorted(result, key=lambda t: (t['task_status'] == 'completed', t['due_at']))


def project_task_references(tasks, data_dir=None):
    store = ProjectStore(_data_dir(data_dir) / 'research_projects.db')
    try:
        return store.active_task_projects(task['id'] for task in tasks)
    except (OSError, sqlite3.Error, ValueError):
        return None


def project_task_briefing(data_dir=None):
    tasks = list_today_todos(data_dir, include_completed=True)
    references = project_task_references(tasks, data_dir)
    if references is None:
        return '## 课题待办\n\n课题关联暂不可用。'
    labels = {'pending': '待办', 'in_progress': '进行中', 'completed': '已完成'}
    rows = []
    for task in tasks:
        if projects := references.get(task['id']):
            titles = ' / '.join(' '.join(project['title'].split()) for project in projects)
            title = ' '.join(task['title'].split())
            label = labels[task['task_status']]
            rows.append(f"- {titles} · {title} · {label} · {task['due_display_local']}")
    return '## 课题待办\n\n' + '\n'.join(rows[:12]) if rows else ''


def get_today_todo_state(data_dir=None, *, include_completed=True, now=None):
    state = _read(_path(data_dir))
    recs = _active(state)
    today_todos = list_today_todos(data_dir, include_completed=include_completed, now=now)
    references = project_task_references(today_todos, data_dir)
    notices = TaskStore(_data_dir(data_dir) / 'tasks.db', read_only=True).latest_mobile_reminders(
        task['id'] for task in today_todos)
    for task in today_todos:
        task['projects'] = references.get(task['id'], []) if references is not None else []
        task['mobile_reminder'] = notices.get(task['id'])
    norm = lambda title: ''.join(title.casefold().split())
    open_todo_keys = {norm(t['title']) for t in today_todos if t['task_status'] != 'completed'}
    return dict(date=(now or _now()).astimezone().date().isoformat(), settings=state['settings'], latest_briefing=state.get('latest_briefing'), recommendations=recs, pending_recommendations=[r for r in recs if r['status'] == 'pending' and norm(r['title']) not in open_todo_keys], today_todos=today_todos, project_links_available=references is not None)


def add_today_todo(title, *, due_time=None, due_at=None, remind_before_minutes=None, data_dir=None, now=None):
    settings = get_settings(data_dir)
    return _decorate(TaskStore(_data_dir(data_dir) / 'tasks.db').create(dict(title=title, due_at=due_at if due_at is not None else _today_due_timestamp(due_time or settings['default_due_time'], now=now), remind_before_minutes=settings['default_remind_before_minutes'] if remind_before_minutes is None else remind_before_minutes)), now=now)


def _resolve(state, rec_id):
    key = str(rec_id)
    pending = [r for r in _active(state) if r['status'] == 'pending']
    if key.isdigit() and 1 <= int(key) <= len(pending):
        return pending[int(key)-1]
    exact = [r for r in state['recommendations'] if r['id'] == key]
    matches = exact or [r for r in state['recommendations'] if key and r['id'].startswith(key)]
    if len(matches) != 1:
        raise ValueError('推荐项不存在或前缀不唯一')
    return matches[0]


def accept_recommendation(rec_id, *, title=None, due_time=None, remind_before_minutes=None, data_dir=None, now=None):
    path = _path(data_dir)
    with _file_lock(path.with_suffix('.lock')):
        state = _read(path)
        rec = _resolve(state, rec_id)
        if rec['status'] == 'accepted' and rec.get('task_id'):
            try:
                task = TaskStore(_data_dir(data_dir) / 'tasks.db', read_only=True).get(rec['task_id'])
                return dict(status='already_accepted', recommendation=rec, task=_decorate(task, now=now))
            except KeyError:
                pass
        norm = lambda value: ''.join(value.casefold().split())
        target_title = title if title is not None else rec['title']
        for existing in list_today_todos(data_dir, include_completed=False, now=now):
            if norm(existing['title']) == norm(target_title):
                rec.update(status='accepted', task_id=existing['id'], accepted_at=_now().isoformat())
                atomic_json_write(path, state)
                return dict(status='already_in_todos', recommendation=rec, task=existing)
        task = add_today_todo(title if title is not None else rec['title'], due_time=due_time or rec['suggested_time'], remind_before_minutes=rec['remind_before_minutes'] if remind_before_minutes is None else remind_before_minutes, data_dir=data_dir, now=now)
        rec.update(status='accepted', task_id=task['id'], accepted_at=_now().isoformat())
        atomic_json_write(path, state)
        return dict(status='accepted', recommendation=rec, task=task)


def accept_all_pending_recommendations(*, data_dir=None, now=None):
    return [accept_recommendation(r['id'], data_dir=data_dir, now=now) for r in get_today_todo_state(data_dir)['pending_recommendations']]


def dismiss_recommendation(rec_id, *, data_dir=None):
    path = _path(data_dir)
    with _file_lock(path.with_suffix('.lock')):
        state = _read(path)
        rec = _resolve(state, rec_id)
        rec['status'] = 'dismissed'
        atomic_json_write(path, state)
        return rec


def mark_calendar_synced(*, rec_id='', task_id='', event_id='', data_dir=None):
    path = _path(data_dir)
    with _file_lock(path.with_suffix('.lock')):
        state = _read(path)
        for rec in state['recommendations']:
            if (rec_id and rec['id'] == rec_id) or (task_id and rec.get('task_id') == task_id):
                rec.update(calendar_synced=True, calendar_event_id=event_id)
        atomic_json_write(path, state)
