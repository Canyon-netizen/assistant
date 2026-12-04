"""模板 API、受控写入与飞书指令的离线闭环。"""
import json
import socket
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core import format_templates as templates
from core.research_harness import build_default_research_tools
from app.backend import im_bot_gateway as bot
from app.backend.format_templates_api import register_format_templates_routes


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    def forbidden(*a, **kw):
        raise AssertionError('测试禁止网络')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)


@pytest.fixture
def client():
    app = FastAPI()
    register_format_templates_routes(app)
    return TestClient(app)


BASE = '/api/format-templates'
TID = 'daily_briefing'


def test_api_roundtrip(client):
    assert len(client.get(BASE).json()['templates']) == 5
    for tid in templates.TEMPLATE_IDS:
        url = BASE + '/' + tid
        assert client.get(url).json()['preview']
        assert client.put(url, json={'style_instructions':'简洁'}).json()['template']['customized']
        pid = templates.get_template(tid)['presets'][-1]['id']
        assert client.post(url+'/preset', json={'preset_id':pid}).json()['template']['preset_id'] == pid
        assert not client.post(url+'/reset').json()['template']['customized']


def test_preview_no_write(client, tmp_path):
    before = list(tmp_path.rglob('*'))
    result = client.post(BASE+'/'+TID+'/preview', json={'style_instructions':'只写重点'})
    assert result.status_code == 200
    assert result.json()['template']['style_instructions'] == '只写重点'
    assert list(tmp_path.rglob('*')) == before
    assert client.post(BASE+'/'+TID+'/preview').status_code == 200


@pytest.mark.parametrize('method,suffix,body', [
    ('put','',{'sections':[]}), ('put','',{'unknown':1}),
    ('post','/preset',{'preset_id':123}), ('post','/preset',{'preset_id':'standard','extra':1}),
    ('post','/preview',{'sections':[]}), ('put','',{'style_instructions':123}),
])
def test_invalid(client, method, suffix, body):
    assert getattr(client, method)(BASE+'/'+TID+suffix,json=body).status_code == 422


def test_required_section(client):
    sections = templates.get_template(TID)['sections']
    sections = [s for s in sections if not s['required']]
    assert client.put(BASE+'/'+TID, json={'sections':sections}).status_code == 422


def test_unknown_and_origin(client):
    assert client.get(BASE+'/missing').status_code == 404
    assert client.post(BASE+'/missing/reset').status_code == 404
    assert client.get(BASE,headers={'origin':'https://evil.example'}).status_code == 403
    assert client.put(BASE+'/'+TID, json={}, headers={'origin':'https://evil.example'}).status_code == 403


@pytest.mark.parametrize('error,code', [(OSError('/private/secret'),503),(ValueError('/private/secret'),422)])
def test_safe_errors(client, monkeypatch, error, code):
    def fail():
        raise error
    monkeypatch.setattr(templates, 'list_templates', fail)
    response = client.get(BASE)
    assert response.status_code == code
    assert '/private' not in response.text


def test_tools(tmp_path):
    for ctx in ({}, {'allow_write':False}, {'allow_write':1}, {'allow_write':True,'scoped_paper':'x'}):
        specs = build_default_research_tools(ctx).dynamic_tool_specs()
        assert 'manage_format_templates' not in [s['name'] for s in specs]
    assert len(build_default_research_tools({}).dynamic_tool_specs()) == 6
    reg = build_default_research_tools({'allow_write':True})
    def invoke(action, **fields):
        ok, text, _ = reg.execute('manage_format_templates', dict(action=action, **fields))
        assert ok, text
        return json.loads(text)
    assert len(invoke('list')['templates']) == 5
    assert invoke('get',template_id=TID)['template']['id'] == TID
    assert invoke('update',template_id=TID,patch={'style_instructions':'短句'})['template']['customized']
    before = (tmp_path/'format_templates.json').read_bytes()
    assert invoke('preview',template_id=TID,patch={'style_instructions':'详细'})['template']['style_instructions'] == '详细'
    assert (tmp_path/'format_templates.json').read_bytes() == before
    assert invoke('apply_preset',template_id=TID,preset_id='compact_action')['template']['preset_id'] == 'compact_action'
    assert not invoke('reset',template_id=TID)['template']['customized']


def test_commands_and_card_callback(tmp_path):
    gateway = bot.IMBotGateway()
    for alias in ('/template','模板','模版','格式模板'):
        assert bot._command_parts(alias)[0] == '/template'
        assert gateway.dispatch_command('ou_test',alias,channel='feishu')['status'] == 'ok'
    assert '/template' in bot._RUNTIME_COMMANDS
    for arg in ('', '列表','查看 简报','预设 简报 compact_action','风格 简报 使用短句','恢复默认 简报'):
        assert bot._template_command(arg)[0] == 'ok'
    for alias in ('工作简报','日报','周报','汇报','组会','资料','论文','论文解读','issue','反馈'):
        assert bot._template_command('show '+alias)[0] == 'ok'
    status, body = bot._template_command('show 简报',feishu=True)
    assert status == 'ok'
    assert '↺ 恢复默认' in json.dumps(body.extra_elements,ensure_ascii=False)
    commands = [b['behaviors'][0]['value']['command'] for block in body.extra_elements for col in block['columns'] for b in col['elements']]
    for command in commands:
        payload = {'header':{'event_type':'card.action.trigger'},'event':{'operator':{'open_id':'ou_test'},'action':{'value':{'command':command}}}}
        sender, _, text, _, _ = bot._feishu_event(payload)
        assert text == command
        assert bot._is_async_im_command('feishu', payload)
        assert gateway.dispatch_command(sender,text,channel='feishu')['status'] == 'ok'
    before = (tmp_path/'format_templates.json').read_bytes()
    for arg in ('preset 简报 compact_action','style 简报 不写盘','reset 简报'):
        assert bot._template_command(arg,simulate=True)[0] == 'ok'
        assert (tmp_path/'format_templates.json').read_bytes() == before
    for arg in ('bad','show missing','style 简报','preset 简报 missing','list extra','reset 简报 extra'):
        assert bot._template_command(arg)[0] == 'invalid'


def test_dynamic_briefing(monkeypatch):
    from core.im_research_chat import _briefing_template_context
    sections = templates.get_template(TID)['sections']
    sections[0]['title'] = '我的实验进展'
    templates.update_template(TID,{'sections':sections,'style_instructions':'请用短句'})
    prompt = _briefing_template_context()
    assert '我的实验进展' in prompt and '请用短句' in prompt
    import core.briefing_format as briefing
    def fail(**kw):
        raise OSError('/private/secret')
    monkeypatch.setattr(briefing,'build_briefing_system_prompt',fail)
    prompt = _briefing_template_context()
    assert '五、重点资料与线索' in prompt and '/private' not in prompt
