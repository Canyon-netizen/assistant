"""飞书日历同步与本机 RFC 5545 导出；失败信息不携带凭证。"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from urllib.parse import quote
import httpx
from core.quota_command_center import _data_dir
from app.backend.tasks import _deadline

_ORIGINS = {'feishu': 'https://open.feishu.cn', 'lark': 'https://open.larksuite.com'}
_PERMISSION_ERROR_CODES = {99991672, 99991663, 99991668, 99991679, 191002}


def export_todos_ics(todos, *, data_dir=None, filename=None):
    root = _data_dir(data_dir) / 'calendars'
    root.mkdir(parents=True, exist_ok=True)
    name = filename or f'today_todos_{datetime.now():%Y-%m-%d}.ics'
    if Path(name).name != name or not name.endswith('.ics'):
        raise ValueError('日历文件名须为 .ics 文件')
    path = root / name
    def stamp(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    def escape(s):
        return str(s).replace('\\', '\\\\').replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\\n').replace(';', '\\;').replace(',', '\\,')
    lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//ResearchAssistant//Today Todos//ZH', 'CALSCALE:GREGORIAN']
    for todo in todos:
        end = _deadline(todo['due_at'])
        lines += ['BEGIN:VEVENT', f'UID:{todo.get("id") or uuid4().hex}@researchassistant.local', 'DTSTAMP:' + stamp(datetime.now().timestamp()), 'DTSTART:' + stamp(end-1800), 'DTEND:' + stamp(end), 'SUMMARY:' + escape(todo['title']), 'DESCRIPTION:' + escape(todo.get('reason') or '由 ResearchAssistant 今日待办同步'), 'BEGIN:VALARM', 'ACTION:DISPLAY', 'DESCRIPTION:待办提醒', f'TRIGGER:-PT{int(todo.get("remind_before_minutes", 60))}M', 'END:VALARM', 'END:VEVENT']
    lines += ['END:VCALENDAR']
    # RFC 5545 每行最多 75 字节，续行以空格开头。
    folded = []
    for line in lines:
        part = ''
        for char in line:
            if len((part + char).encode('utf-8')) > 75:
                folded.append(part)
                part = ' '
            part += char
        folded.append(part)
    temporary = path.with_name('.' + uuid4().hex + '.tmp')
    try:
        temporary.write_bytes(('\r\n'.join(folded) + '\r\n').encode('utf-8'))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _permission(payload):
    return payload.get('code') in _PERMISSION_ERROR_CODES or any(s in str(payload.get('msg', '')).lower() for s in ('scope', 'permission', '权限', 'calendar:calendar'))


def sync_todos_to_feishu_calendar(todos, *, open_id='', data_dir=None, timeout=12.0, http_post=None, http_get=None):
    result = dict(status='empty', synced=[], failed=[], ics_path='', detail='没有需要同步到飞书日历的待办事项。')
    if not todos:
        return result
    try:
        result['ics_path'] = str(export_todos_ics(todos, data_dir=data_dir))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    summaries = [dict(title=t.get('title', ''), task_id=t.get('id', '')) for t in todos]
    result['failed'] = summaries.copy()
    def fail(status, detail):
        result.update(status=status, detail=detail)
        if status == 'permission_missing':
            result['required_scopes'] = ['calendar:calendar', 'calendar:calendar.event:create']
        return result
    def denied():
        return fail('permission_missing', '飞书应用尚未开通日历权限（需在飞书开放平台添加 calendar:calendar / calendar:calendar.event:create 权限并发布版本）。待办已保存在本机今日待办列表。' + ('同时已生成 .ics 日历文件。' if result['ics_path'] else '本机日历文件导出失败。'))
    try:
        cfg = json.loads((_data_dir(data_dir) / 'im_bot_config.json').read_text(encoding='utf-8')).get('feishu', {})
    except (OSError, ValueError):
        cfg = {}
    if cfg.get('enabled') is False or not cfg.get('app_id') or not cfg.get('app_secret'):
        return fail('unconfigured', '尚未配置飞书应用凭证，无法直连飞书日历。' + ('已生成本机 .ics 日历文件。' if result['ics_path'] else '本机日历文件导出失败。'))
    origin = _ORIGINS.get(cfg.get('brand', 'feishu'), _ORIGINS['feishu'])
    post, get = http_post or httpx.post, http_get or httpx.get
    def call(method, route, **kwargs):
        response = method(origin + '/open-apis/' + route, timeout=timeout, **kwargs)
        return response if isinstance(response, dict) else response.json()
    try:
        token = call(post, 'auth/v3/tenant_access_token/internal', json=dict(app_id=cfg['app_id'], app_secret=cfg['app_secret']))
        if _permission(token):
            return denied()
        if token.get('code', 0) != 0 or not token.get('tenant_access_token'):
            return fail('error', '飞书应用认证失败。')
        headers = {'Authorization': 'Bearer ' + token['tenant_access_token']}
        primary = call(post, 'calendar/v4/calendars/primary', headers=headers, json={})
        if _permission(primary):
            return denied()
        calendars = primary.get('data', {}).get('calendars', []) if primary.get('code', 0) == 0 else []
        calendar_id = calendars[0].get('calendar', {}).get('calendar_id') if calendars else None
        if not calendar_id:
            listing = call(get, 'calendar/v4/calendars?page_size=20', headers=headers)
            if _permission(listing):
                return denied()
            calendar_id = next((c['calendar_id'] for c in listing.get('data', {}).get('calendar_list', []) if c.get('role') in ('owner', 'writer')), None) if listing.get('code', 0) == 0 else None
        if not calendar_id:
            return fail('error', '没有可写入的飞书日历。')
        route = 'calendar/v4/calendars/' + quote(calendar_id, safe='') + '/events'
        result['failed'] = []
        permission_failed = False
        for todo, summary in zip(todos, summaries):
            try:
                end = _deadline(todo['due_at'])
                payload = dict(summary='[科研待办] ' + todo['title'][:120], description=todo.get('reason') or '由 ResearchAssistant 今日待办同步', start_time=dict(timestamp=str(int(end-1800))), end_time=dict(timestamp=str(int(end))), reminders=[dict(minutes=int(todo.get('remind_before_minutes', 60)))])
                created = call(post, route, headers=headers, json=payload)
                permission_failed |= _permission(created)
                event_id = created.get('data', {}).get('event', {}).get('event_id') if created.get('code', 0) == 0 else None
                if not event_id:
                    result['failed'].append(summary)
                    continue
                added = False
                if open_id.startswith('ou_'):
                    try:
                        reply = call(post, route + '/' + quote(event_id, safe='') + '/attendees?user_id_type=open_id', headers=headers, json={'attendees': [dict(type='user', user_id=open_id)]})
                        added = reply.get('code', 0) == 0
                    except Exception:
                        pass
                result['synced'].append(dict(summary, event_id=event_id, attendee_added=added))
            except Exception:
                result['failed'].append(summary)
        if result['synced']:
            return fail('partial' if result['failed'] else 'synced', f"已创建 {len(result['synced'])} 条飞书日程。")
        return denied() if permission_failed else fail('error', '飞书日程创建失败。')
    except Exception:
        return fail('unavailable', '飞书日历暂不可用，请使用本机日历文件。')
