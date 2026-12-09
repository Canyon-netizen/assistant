"""今日待办接入的离线授权与状态契约。"""
import json
import socket
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core import daily_todos as todos, feishu_calendar, scheduled_tasks
from core.briefing_format import BRIEFING_SECTIONS
from core.research_harness import build_default_research_tools
from app.backend import im_bot_gateway as bot
from app.backend.daily_todos_api import register_daily_todos_routes

@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    def forbidden(*a, **kw):
        raise AssertionError('测试禁止网络')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(feishu_calendar.httpx, 'post', forbidden)
    monkeypatch.setattr(feishu_calendar.httpx, 'get', forbidden)

@pytest.fixture
def briefing(monkeypatch):
    markdown = '\n'.join('**'+s+'**\n'+ ('- [1] 核查实验结果 — 对比基线（建议截止：18:00）' if i == 3 else '- 暂无记录') for i, s in enumerate(BRIEFING_SECTIONS))
    def run(**kw):
        state = todos.record_briefing_recommendations(todos.get_today_todo_state()['date'], markdown)
        return dict(status='ok', markdown=markdown, recommendations=state['pending_recommendations'])
    monkeypatch.setattr(scheduled_tasks, 'run_briefing_once', run)
    return run

def test_api(briefing):
    app = FastAPI(); register_daily_todos_routes(app)
    c = TestClient(app)
    base = '/api/daily-todos'
    assert c.get(base).json()['today_todos'] == []
    assert c.post(base, json={'title':'自定义事项','due_time':'17:00'}).status_code == 201
    assert c.post(base, json={'title':'x','unknown':1}).status_code == 422
    assert c.patch(base+'/settings', json={'max_recommended_tasks':99}).status_code == 422
    assert c.patch(base+'/settings', json={'custom_focus':'复现'}).status_code == 200
    assert c.post(base+'/briefing/generate').status_code == 200
    assert c.post(base+'/recommendations/1/accept').json()['status'] == 'ok'
    briefing()
    # 已采纳事项不会被重新生成，另造一项待忽略推荐。
    todos.record_briefing_recommendations('2099-01-01', briefing()['markdown'].replace('核查实验结果','核查新结果'))
    assert c.post(base+'/recommendations/1/dismiss').status_code == 200
    assert c.post(base+'/export-ics').json()['count'] == 2
    assert c.get(base, headers={'origin':'https://evil.example'}).status_code == 403

def test_home(monkeypatch):
    from app.backend import home_today as home
    for name in ('_must_read','_waiting','_in_progress','_blog_picks'):
        monkeypatch.setattr(home, name, lambda: dict(status='ok', reason='', items=[]))
    assert home.get_home_today()['daily_todos']['items'] == []
    def fail(): raise OSError('private path')
    monkeypatch.setattr(home, '_daily_todos', fail)
    state = home.get_home_today()
    assert state['daily_todos']['status'] == 'unavailable'
    assert state['waiting']['status'] == 'ok'

def invoke(reg, **kw):
    ok, text, _ = reg.execute('manage_today_todos', kw)
    assert ok, text
    return json.loads(text)

def test_tools(briefing, monkeypatch):
    for context in ({}, {'allow_write':1}, {'allow_write':True,'scoped_paper':'x'}):
        specs = build_default_research_tools(context).dynamic_tool_specs()
        assert 'manage_today_todos' not in [s['name'] for s in specs]
    assert len(build_default_research_tools({}).dynamic_tool_specs()) == 6
    reg = build_default_research_tools({'allow_write':True,'im_sender_id':'ou_test'})
    invoke(reg, action='add', title='任务')
    assert invoke(reg, action='list')['today_todos']
    briefing(); invoke(reg, action='accept_recommendation', rec_id='1')
    invoke(reg, action='update_settings', settings={'custom_focus':'研究'})
    calls = []
    monkeypatch.setattr(feishu_calendar, 'sync_todos_to_feishu_calendar', lambda ts, **kw: calls.append(kw) or dict(status='synced', synced=[]))
    assert invoke(reg, action='sync_feishu_calendar')['status'] == 'needs_confirmation'
    assert not calls
    assert invoke(reg, action='sync_feishu_calendar', confirm_feishu_calendar=True)['status'] == 'synced'
    assert calls == [{'open_id':'ou_test'}]


def test_commands(briefing, monkeypatch):
    for alias in ('简报','昨日简报','今日简报'):
        assert bot._command_parts(alias)[0] == '/briefing'
    status, body = bot._briefing_command('', feishu=True)
    assert all(s in body.body for s in BRIEFING_SECTIONS)
    assert all(s in json.dumps(body.extra_elements) for s in ('cal-allow','cal-deny','adopt'))
    assert bot._todo_command('add 自定义事项 17:30')[0] == 'ok'
    assert '自定义事项' in bot._todo_command('list')[1]
    assert bot._todo_command('adopt 1')[0] == 'ok'
    assert bot._todo_command('done 1')[0] == 'ok'
    calls=[]
    monkeypatch.setattr(feishu_calendar, 'sync_todos_to_feishu_calendar', lambda ts, **kw: calls.append(kw) or dict(status='permission_missing', synced=[], detail='缺少飞书日历权限', ics_path='offline.ics'))
    assert '是否允许' in bot._todo_command('cal all')[1]
    assert not calls
    assert 'permission_missing' in bot._todo_command('cal-allow all', sender_id='ou_test')[1]
    assert calls == [{'open_id':'ou_test'}]
    bot._todo_command('cal-deny')
    assert not todos.get_settings()['ask_feishu_calendar']
    for cmd in ('/todo cal-allow all','/todo adopt all'):
        event = {'header':{'event_type':'card.action.trigger'},'event':{'operator':{'open_id':'ou_test'},'action':{'value':{'command':cmd}}}}
        assert bot._feishu_event(event)[2] == cmd


def test_push_buttons(monkeypatch):
    gateway = bot.IMBotGateway()
    manager = bot.IMConnectorManager(gateway)
    monkeypatch.setattr(gateway, '_read_config', lambda: {'feishu':dict(enabled=True, brand='feishu', app_id='x', app_secret='x')})
    monkeypatch.setattr(manager, '_push_recipients', lambda *a: (['oc_test'], ''))
    received=[]
    async def token(*a, **kw): return 'offline'
    async def send(payload_token, payload, **kw): received.append(payload); return {}
    monkeypatch.setattr(manager, '_feishu_token', token)
    monkeypatch.setattr(manager, '_feishu_send', send)
    extra=[dict(tag='markdown', content='询问授权测试')]
    assert manager.push_alert('简报','正文',channels=['feishu'],feishu_extra_elements=extra)['sent'] == 1
    assert '询问授权测试' in received[0]['content']


def test_gateway_dispatch(briefing, monkeypatch):
    gateway = bot.IMBotGateway()
    for command in ('/briefing','简报','昨日简报','/todo add 核查模型 18:00','/todo list'):
        reply = gateway.dispatch_command('ou_test', command, channel='feishu')
        assert reply['status'] == 'ok'
    for command in ('/todo adopt all','/todo cal-allow all'):
        monkeypatch.setattr(feishu_calendar, 'sync_todos_to_feishu_calendar', lambda *a, **kw: dict(status='synced',synced=[],detail='离线'))
        payload={'header':{'event_type':'card.action.trigger'}, 'event':{'operator':{'open_id':'ou_test'}, 'context':{'open_chat_id':'oc_test'}, 'action':{'value':{'command':command}}}}
        sender, _, text, _, _ = bot._feishu_event(payload)
        assert gateway.dispatch_command(sender, text, channel='feishu')['status'] == 'ok'


@pytest.mark.parametrize('patch', [{'unknown':1}, {'default_due_time':'25:00'}, {'ask_feishu_calendar':'yes'}, {'default_remind_before_minutes':-1}])
def test_invalid_settings(patch):
    app=FastAPI(); register_daily_todos_routes(app)
    assert TestClient(app).patch('/api/daily-todos/settings',json=patch).status_code == 422


@pytest.mark.parametrize('error,code', [(KeyError('private'),404),(OSError('/private/secret'),503),(ValueError('/private/secret'),422)])
def test_api_error_sanitized(monkeypatch, error, code):
    def fail(**kw): raise error
    monkeypatch.setattr(todos,'get_today_todo_state',fail)
    app=FastAPI(); register_daily_todos_routes(app)
    response=TestClient(app).get('/api/daily-todos')
    assert response.status_code == code
    assert 'private' not in response.text


def test_remaining_tool_actions(briefing):
    reg=build_default_research_tools({'allow_write':True})
    task=invoke(reg,action='add',title='完成任务')
    invoke(reg,action='complete',task_id=task['id'])
    invoke(reg,action='delete',task_id=task['id'])
    briefing()
    invoke(reg,action='dismiss_recommendation',rec_id='1')
    assert not todos.get_today_todo_state()['pending_recommendations']
    assert invoke(reg,action='update_settings',settings={'feishu_calendar_authorized':True})['status'] == 'needs_confirmation'
    assert not todos.get_settings()['feishu_calendar_authorized']


def test_api_generation_metadata_and_duplicate_accept(monkeypatch):
    markdown = '**四、今日推荐事项（AI 建议，待你确认）**\n- [1] 核查结果 — 对比基线'
    rec = todos.record_briefing_recommendations('2099-01-01', markdown)['new_recommendations'][0]
    task = todos.add_today_todo('核查结果')
    monkeypatch.setattr(scheduled_tasks, 'run_briefing_once', lambda **kw: dict(summary='已归档', mode='fallback', fallback_reason='模型响应超时'))
    app = FastAPI()
    register_daily_todos_routes(app)
    c = TestClient(app)
    result = c.post('/api/daily-todos/briefing/generate').json()
    assert result['status'] == 'ok' and result['summary'] == '已归档'
    assert result['mode'] == 'fallback' and result['fallback_reason'] == '模型响应超时'
    assert result['state']['pending_recommendations'] == []
    result = c.post('/api/daily-todos/recommendations/' + rec['id'] + '/accept').json()
    assert result['status'] == 'ok' and result['accept_status'] == 'already_in_todos'
    assert result['task']['id'] == task['id'] and len(result['state']['today_todos']) == 1


def test_project_task_state_stays_consistent_in_today_details_and_briefing(monkeypatch, tmp_path):
    from app.backend.research_projects import ProjectStore, register_research_project_routes
    from app.backend.tasks import register_task_routes

    alpha, archived = 'a' * 32, 'b' * 32
    projects = ProjectStore()
    projects.create({'request_id': alpha, 'title': '同行复现实验'})
    projects.create({'request_id': archived, 'title': '已归档专题'})
    task = todos.add_today_todo('核查测量值', due_time='18:00')
    projects.link(alpha, {'task_id': task['id'], 'revision': 1})
    projects.link(archived, {'task_id': task['id'], 'revision': 1})
    projects.update(archived, {'status': 'archived', 'revision': 2})

    app = FastAPI()
    register_daily_todos_routes(app)
    register_research_project_routes(app)
    register_task_routes(app)
    client = TestClient(app)
    url = '/api/daily-todos'
    detail = f'/api/research-projects/{alpha}'
    today, = client.get(url).json()['today_todos']
    assert today['task_status'] == 'pending'
    assert today['projects'] == [{'id': alpha, 'title': '同行复现实验'}]
    assert client.get(detail).json()['project']['tasks'][0]['task']['id'] == today['id']

    completed = client.patch(f"/api/proactive/task-reminders/{task['id']}", json={'status': 'completed'})
    assert completed.status_code == 200, completed.text
    today, = client.get(url).json()['today_todos']
    saved, = client.get(detail).json()['project']['tasks']
    assert today['task_status'] == saved['task']['task_status'] == 'completed'

    original = '\n'.join('**' + section + '**\n- 暂无记录' for section in BRIEFING_SECTIONS)
    monkeypatch.setattr(scheduled_tasks, '_generate_briefing_with_llm', lambda *args, **kwargs: (original, 'llm'))
    report = client.post(url + '/briefing/generate').json()
    assert '同行复现实验 · 核查测量值 · 已完成' in report['markdown']
    assert '已归档专题' not in report['markdown']
    assert '同行复现实验 · 核查测量值 · 已完成' in client.get(url).json()['latest_briefing']['markdown']
    assert not report['recommendations']
    assert (tmp_path / 'briefings').is_dir()


def test_today_still_shows_task_when_project_database_is_unavailable(tmp_path):
    todo = todos.add_today_todo('本机科研任务', due_time='21:00')
    (tmp_path / 'research_projects.db').write_text('unavailable')
    state = todos.get_today_todo_state()
    assert state['project_links_available'] is False
    item, = state['today_todos']
    assert item['id'] == todo['id'] and item['projects'] == []
    assert '课题关联暂不可用' in todos.project_task_briefing()
