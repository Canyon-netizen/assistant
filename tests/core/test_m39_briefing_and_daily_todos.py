"""M39 离线契约测试，禁止真实网络访问。"""
import json
import socket
from datetime import datetime, timedelta
import pytest
from core import briefing_format as fmt, daily_todos as todos, feishu_calendar as cal, scheduled_tasks as scheduled
from app.backend.tasks import TaskStore


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*a, **kw):
        raise AssertionError('测试禁止触网')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(cal.httpx, 'post', forbidden)
    monkeypatch.setattr(cal.httpx, 'get', forbidden)


def briefing():
    return '**四、今日推荐事项（AI 建议，待你确认）**\n- [1] 核对实验 — 输出结论（建议截止：17:30）\n2. 阅读论文：记录疑问\n- 暂无记录\n- 核对实验\n**五、今日必读与线索**\n- 不应解析'


def test_format_and_parser():
    text = fmt.format_fixed_local_briefing({}, max_tasks=3, focus_prompt='', today_str='2026-12-04')
    assert all('**' + s + '**' in text for s in fmt.BRIEFING_SECTIONS)
    assert text.count('- 暂无记录') == 4
    assert '本地结构化汇总' in text
    result = fmt.extract_recommended_tasks(briefing())
    assert result == [dict(title='核对实验', reason='输出结论', suggested_time='17:30'), dict(title='阅读论文', reason='记录疑问', suggested_time='18:00')]
    assert len(fmt.extract_recommended_tasks(briefing(), max_tasks=1)) == 1
    assert fmt.extract_recommended_tasks('### 今日建议\n- ① **验证数据** (建议截止: 99:99)')[0]['suggested_time'] == '18:00'
    assert '未获用户确认' in fmt.build_briefing_system_prompt(for_im_chat=True)
    ctx = dict(tasks={'overdue': [dict(title='真实任务', due_at='12:00')]}, projects=[dict(title='课题', objective='目标')], sessions=[dict(title='对话', messages=[dict(content='进展')])], papers=[dict(title='论文')], memory=['偏好'])
    text = fmt.format_fixed_local_briefing(ctx, max_tasks=3, focus_prompt='重点', today_str='2026-12-04')
    assert all(s in text for s in ('真实任务', '课题', '对话', '论文', '偏好', '> 关注重点：重点'))


def test_cards():
    raw = json.dumps(fmt.build_feishu_briefing_action_elements([{}]), ensure_ascii=False)
    assert all(s in raw for s in ('是否允许', '/todo cal-allow all', '/todo cal-deny', '/todo adopt all', 'behaviors'))
    raw = json.dumps(fmt.build_feishu_briefing_action_elements([], calendar_authorized=True))
    assert '/todo cal all' in raw and 'cal-allow' not in raw


@pytest.mark.parametrize('patch', [{'unknown': 1}, {'default_due_time': '24:00'}, {'default_remind_before_minutes': True}, {'max_recommended_tasks': 0}, {'ask_feishu_calendar': 1}, {'custom_focus': 'a'*501}])
def test_invalid_settings(patch):
    with pytest.raises(ValueError):
        todos.validate_settings_patch(patch)


def test_todo_cycle(tmp_path):
    assert todos.list_today_todos(tmp_path) == []
    assert todos.update_settings({'default_due_time': '9:30', 'custom_focus': '实验'}, data_dir=tmp_path)['default_due_time'] == '09:30'
    now = datetime.now().astimezone().replace(hour=12)
    recorded = todos.record_briefing_recommendations(now.date().isoformat(), briefing(), data_dir=tmp_path)
    first = recorded['new_recommendations'][0]['id']
    result = todos.accept_recommendation('1', title='自定标题', due_time='16:00', data_dir=tmp_path, now=now)
    assert result['task']['title'] == '自定标题' and result['task']['due_time_local'] == '16:00'
    assert todos.accept_recommendation(first, data_dir=tmp_path)['status'] == 'already_accepted'
    second = recorded['new_recommendations'][1]['id']
    assert todos.dismiss_recommendation(second[:9], data_dir=tmp_path)['status'] == 'dismissed'
    todos.mark_calendar_synced(task_id=result['task']['id'], event_id='evt', data_dir=tmp_path)
    assert todos.get_today_todo_state(tmp_path)['recommendations'][0]['calendar_synced']
    recorded = todos.record_briefing_recommendations(now.date().isoformat(), briefing(), data_dir=tmp_path)
    assert len(recorded['new_recommendations']) == 1
    assert len(todos.accept_all_pending_recommendations(data_dir=tmp_path, now=now)) == 1
    todos.add_today_todo('手动任务', data_dir=tmp_path, now=now)
    store = TaskStore(tmp_path / 'tasks.db')
    old = store.create(dict(title='逾期', due_at=(now-timedelta(days=2)).timestamp()))
    future = store.create(dict(title='进行中', due_at=(now+timedelta(days=2)).timestamp(), status='in_progress'))
    store.create(dict(title='未来待办', due_at=(now+timedelta(days=3)).timestamp()))
    store.create(dict(title='已完成', due_at=now.timestamp(), status='completed'))
    selected = todos.list_today_todos(tmp_path, now=now)
    assert {old['id'], future['id']} <= {t['id'] for t in selected}
    assert '未来待办' not in {t['title'] for t in selected}
    assert selected[-1]['title'] == '已完成'
    assert all(t['title'] != '已完成' for t in todos.list_today_todos(tmp_path, now=now, include_completed=False))


def test_calendar(tmp_path):
    task = todos.add_today_todo('测试,日程\n第二行', data_dir=tmp_path)
    path = cal.export_todos_ics([task], data_dir=tmp_path)
    text = path.read_text()
    assert all(s in text for s in ('BEGIN:VCALENDAR', 'BEGIN:VEVENT', 'BEGIN:VALARM', 'DTEND:', 'SUMMARY:测试\\,日程\\n第二行'))
    assert cal.sync_todos_to_feishu_calendar([], data_dir=tmp_path)['status'] == 'empty'
    assert cal.sync_todos_to_feishu_calendar([task], data_dir=tmp_path)['status'] == 'unconfigured'
    (tmp_path / 'im_bot_config.json').write_text(json.dumps(dict(feishu=dict(app_id='app', app_secret='SECRET', enabled=True))))
    calls = []
    def post(url, **kwargs):
        calls.append((url, kwargs))
        if 'auth/v3' in url:
            return dict(code=0, tenant_access_token='TOKEN')
        if url.endswith('/primary'):
            return dict(code=0, data=dict(calendars=[dict(calendar=dict(calendar_id='primary'))]))
        if '/attendees?' in url:
            assert kwargs['json']['attendees'][0]['user_id'] == 'ou_sender'
            return dict(code=0)
        return dict(code=0, data=dict(event=dict(event_id='event')))
    result = cal.sync_todos_to_feishu_calendar([task], open_id='ou_sender', data_dir=tmp_path, http_post=post)
    assert result['status'] == 'synced' and result['synced'][0]['attendee_added']
    assert len(calls) == 4
    def denied(url, **kwargs):
        return post(url, **kwargs) if 'auth/v3' in url else dict(code=99991672, msg='SECRET TOKEN permission')
    result = cal.sync_todos_to_feishu_calendar([task], data_dir=tmp_path, http_post=denied)
    assert result['status'] == 'permission_missing' and result['required_scopes'] and result['ics_path']
    assert 'SECRET' not in str(result) and 'TOKEN' not in str(result)
    def broken(*a, **kw):
        raise OSError('SECRET TOKEN')
    assert cal.sync_todos_to_feishu_calendar([task], data_dir=tmp_path, http_post=broken)['status'] == 'unavailable'


def test_scheduled_integration(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduled, '_generate_briefing_with_llm', lambda *a, **kw: (briefing(), 'llm'))
    monkeypatch.setattr(scheduled, '_collect_briefing_context', lambda *a: {})
    pushed = []
    def push(title, body, **kwargs):
        pushed.append((body, kwargs))
        return dict(sent=1)
    monkeypatch.setattr(scheduled, '_push_to_im', push)
    result = scheduled.run_briefing_once(push_im=True, data_dir=tmp_path)
    assert result['markdown'] == briefing() == pushed[0][0]
    assert pushed[0][1]['feishu_extra_elements']
    assert result['recommendations'] and (tmp_path / 'daily_briefing_state.json').exists()
    status, summary = scheduled._run_daily_work_briefing(dict(name='简报'), dict(max_tasks=3, focus_prompt='', push_im=False, channels=[]), tmp_path)
    assert status == 'ok' and '归档' in summary


def test_incremental_suggestions():
    ctx = dict(tasks={'today': [dict(title='推进课题：测试')]}, projects=[dict(title='测试')])
    text = fmt.format_fixed_local_briefing(ctx, max_tasks=3, focus_prompt='', today_str='2026-12-04')
    section = text.split('**' + fmt.BRIEFING_SECTIONS[3] + '**')[1].split('**')[0]
    assert '推进已确认待办' not in text
    assert '推进课题' not in section and '- 暂无记录' in section


def test_duplicate_recommendations(tmp_path):
    now = datetime.now().astimezone()
    recorded = todos.record_briefing_recommendations(now.date().isoformat(), briefing(), data_dir=tmp_path)
    rec = recorded['new_recommendations'][0]
    task = todos.add_today_todo(' 核对 实验 ', data_dir=tmp_path, now=now)
    assert rec['id'] not in {r['id'] for r in todos.get_today_todo_state(tmp_path, now=now)['pending_recommendations']}
    result = todos.accept_recommendation(rec['id'], data_dir=tmp_path, now=now)
    assert result['status'] == 'already_in_todos' and result['task']['id'] == task['id']
    assert len(todos.list_today_todos(tmp_path, now=now)) == 1
    recorded = todos.record_briefing_recommendations('2099-01-01', briefing(), data_dir=tmp_path)
    assert [r['title'] for r in recorded['new_recommendations']] == ['阅读论文']


@pytest.mark.parametrize('due,display', [(datetime(2026,12,4,9,22), '09:22'), (datetime(2026,12,21,9,22), '12/21 09:22'), (datetime(2027,1,2,9,22), '2027/01/02 09:22')])
def test_due_display(tmp_path, due, display):
    now = datetime(2026,12,4,12).astimezone()
    task = todos.add_today_todo('截止日期', due_at=due.astimezone().timestamp(), data_dir=tmp_path, now=now)
    assert task['due_display_local'] == display
    assert task['due_date_local'] == due.strftime('%Y-%m-%d')
    assert task['due_time_local'] == '09:22'


@pytest.mark.parametrize('error,reason', [
    (TimeoutError('SECRET /private/key'), '模型响应超时'),
    (RuntimeError('circuit SECRET /private/key'), '当前模型通道熔断保护中'),
    (RuntimeError('未配置 SECRET'), '尚未配置可用模型'),
    (RuntimeError('quota_exceeded SECRET'), '可用模型额度已用尽'),
    (RuntimeError('rate_limited SECRET'), '模型服务触发限流'),
    (RuntimeError('connection error SECRET'), '模型网络连接失败'),
    (RuntimeError('SECRET /private/key'), '模型暂不可用'),
])
def test_llm_fallback_reason(tmp_path, monkeypatch, caplog, error, reason):
    from app.backend import chat
    def fail(*a, **kw):
        raise error
    monkeypatch.setattr(chat, 'iter_reply_deltas', fail)
    monkeypatch.setattr(scheduled, '_collect_briefing_context', lambda *a: {})
    result = scheduled.run_briefing_once(data_dir=tmp_path)
    assert result['mode'] == 'fallback' and result['fallback_reason'] == reason
    assert reason in result['markdown'] and reason in result['summary'] and '归档' in result['summary']
    assert todos.get_today_todo_state(tmp_path)['latest_briefing']['fallback_reason'] == reason
    assert 'SECRET' not in str(result) + caplog.text and '/private/key' not in caplog.text


def test_briefing_captures_relay_provider_and_preserves_three_tuple_unpacking(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.backend import chat

    def relayed_stream(*args, provenance=None, **kwargs):
        if provenance is not None:
            first = provenance.start(SimpleNamespace(
                _runtime_provider='minimax_code', model='minimax/MiniMax-M3.1-Flash', base_url='cli://minimax_code', api_key='',
            ))
            provenance.finish(first, 'failed')
            second = provenance.start(SimpleNamespace(
                _runtime_provider='codex_cli', model='codex-cli (本地默认)', base_url='cli://codex_cli', api_key='',
            ))
            provenance.observe(second, 'gpt-6.2-sol')
            yield {'text': briefing()}
            provenance.finish(second, 'complete')
        else:
            yield {'text': briefing()}

    monkeypatch.setattr(chat, 'iter_reply_deltas', relayed_stream)
    monkeypatch.setattr(scheduled, '_collect_briefing_context', lambda *a: {})

    generated = scheduled._generate_briefing_with_llm({}, max_tasks=3, focus_prompt='', today_str='2026-12-04')
    text, mode, reason = generated
    assert mode == 'llm' and reason == '' and '核对实验' in text
    assert generated.meta['provider'] == 'codex_cli'
    assert generated.meta['provider_label'] == 'Codex CLI'
    assert generated.meta['model'] == 'gpt-6.2-sol'
    assert generated.meta['relayed'] is True
    assert generated.meta['primary_provider_label'] == 'MiniMax Code'

    result = scheduled.run_briefing_once(data_dir=tmp_path)
    assert result['mode'] == 'llm' and result['relayed'] is True
    assert result['provider'] == 'codex_cli' and result['provider_label'] == 'Codex CLI'
    assert '已由 Codex CLI 接力' in result['summary']
    latest = todos.get_today_todo_state(tmp_path)['latest_briefing']
    assert latest['relayed'] is True
    assert latest['provider_label'] == 'Codex CLI'
    assert latest['primary_provider_label'] == 'MiniMax Code'
    assert latest['model'] == 'gpt-6.2-sol'


def test_project_reminder_replay_and_live_task_details(tmp_path, monkeypatch):
    from app.backend.im_bot_gateway import _project_task_status
    from app.backend.research_projects import ProjectStore
    from app.backend.tasks import TaskStore

    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    project_id = 'a' * 32
    projects = ProjectStore()
    projects.create({'request_id': project_id, 'title': '验证课题'})
    due = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    task = todos.add_today_todo('核对结果', due_at=due.timestamp(), data_dir=tmp_path)
    projects.link(project_id, {'task_id': task['id'], 'revision': 1})
    job = {'action_kind': 'project_task_reminders', 'action_params': {'max_reminders': 20}}
    calls = []
    ready = False

    def readiness(data_dir=None):
        assert data_dir == tmp_path
        return dict(ready=ready, channels=['feishu'] if ready else [], detail='尚未配置 IM')

    def push(title, body, **options):
        calls.append((title, body, options))
        return dict(sent=1, failed=0)

    monkeypatch.setattr(scheduled, 'im_push_readiness', readiness)
    monkeypatch.setattr(scheduled, '_push_to_im', push)
    assert scheduled._run_action(job, tmp_path) == ('skipped', '尚未配置 IM')
    assert not calls and todos.get_today_todo_state(tmp_path)['today_todos'][0]['mobile_reminder'] is None

    ready = True
    assert scheduled._run_action(job, tmp_path)[0] == 'ok'
    assert scheduled._run_action(job, tmp_path) == ('skipped', '当前课题提醒已处理')
    assert len(calls) == 1
    title, body, options = calls[0]
    assert '已逾期' in title and '验证课题 · 核对结果' in body
    assert options['channels'] == ['feishu']
    card, = options['feishu_extra_elements']
    command = card['behaviors'][0]['value']['command']
    assert command == f"/project-task {project_id} {task['id']}" and command in body
    arguments = command.removeprefix('/project-task ')
    assert '待办' in _project_task_status(arguments, '')[1]
    assert _project_task_status(arguments, 'b' * 32)[0] == 'not_found'
    assert _project_task_status(f"{project_id} {'b' * 32}", '')[0] == 'not_found'

    store = TaskStore(tmp_path / 'tasks.db')
    store.update(task['id'], {'status': 'completed'})
    assert '已完成' in _project_task_status(arguments, '')[1]
    item, = todos.get_today_todo_state(tmp_path)['today_todos']
    assert item['task_status'] == 'completed' and item['mobile_reminder']['state'] == 'delivered'
    assert item['mobile_reminder']['sent'] == 1 and item['mobile_reminder']['finished_at']
    assert scheduled._run_action(job, tmp_path)[0] == 'skipped'
    assert len(calls) == 1
    store.update(task['id'], {'status': 'pending'})
    assert scheduled._run_action(job, tmp_path)[0] == 'ok'
    assert scheduled._run_action(job, tmp_path)[0] == 'skipped'
    assert len(calls) == 2


def test_concurrent_notification_passes_and_failed_delivery_keep_single_claim(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.backend.research_projects import ProjectStore
    from app.backend.tasks import TaskStore

    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    project = ProjectStore(tmp_path / 'research_projects.db')
    project.create({'request_id': 'c' * 32, 'title': '并发验证'})
    task = todos.add_today_todo('检查一次推送', due_at=(datetime.now().astimezone() + timedelta(minutes=20)).timestamp(),
                               data_dir=tmp_path)
    project.link('c' * 32, {'task_id': task['id'], 'revision': 1})

    both = Barrier(2)
    calls = []

    def readiness(_data_dir):
        both.wait(timeout=3)
        return dict(ready=True, channels=['telegram'], detail='就绪')

    def push(*args, **kwargs):
        calls.append(args)
        return {'sent': 0, 'failed': 1}

    monkeypatch.setattr(scheduled, 'im_push_readiness', readiness)
    monkeypatch.setattr(scheduled, '_push_to_im', push)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(scheduled._send_project_task_reminders, max_reminders=20, data_dir=tmp_path)
                   for _ in range(2)]
        outcomes = [future.result(timeout=8) for future in futures]
    assert sorted(outcome[0] for outcome in outcomes) == ['error', 'skipped']
    assert len(calls) == 1
    store = TaskStore(tmp_path / 'tasks.db', read_only=True)
    row = store.latest_mobile_reminders([task['id']])[task['id']]
    assert row['state'] == 'unconfirmed' and row['sent'] == 0

    monkeypatch.setattr(scheduled, 'im_push_readiness', lambda *_: dict(ready=True, channels=['telegram'], detail='就绪'))
    assert scheduled._send_project_task_reminders(max_reminders=20, data_dir=tmp_path)[0] == 'skipped'
    assert len(calls) == 1
