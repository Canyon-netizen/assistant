"""真实引擎与聊天 SSE：进度、停止、断开后一次执行及确认接口。"""
import asyncio
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat
from app.backend.chat_workflow import stream_workflow, _TASKS
from app.backend import workflows_api as c7
from app.backend.session import SessionStore
from workflows.engine import run_workflow
from workflows.history import RunHistory, TERMINAL
from workflows.control import request_stop, control_snapshot
from workflows.compose import Plan, PlanStep, hold_plan, clear_pending
from workflows.auto_route import RouteDecision


@pytest.fixture
def wired(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    templates = tmp_path / 'templates'; templates.mkdir()
    path = templates / 'probe.yaml'
    path.write_text('''name: probe
params:
  topic: {default: 科研}
steps:
  - id: first
    prompt: 先完成
    accept: {output_contains: 验收}
  - id: slow
    prompt: 慢步骤
    accept: {output_contains: 验收}
  - id: after
    prompt: 后续步骤
''', encoding='utf8')
    class Model:
        def __init__(self):
            self.calls = []; self.entered = threading.Event(); self.release = threading.Event()
        def chat(self, system, user):
            self.calls.append(user)
            if user == '慢步骤':
                self.entered.set()
                assert self.release.wait(5), '测试须释放步骤'
            return '验收通过：' + user
    model = Model()
    monkeypatch.setattr(c7, '_templates_dir', lambda: templates)
    monkeypatch.setattr(c7, '_llm', lambda: model)
    monkeypatch.setattr(c7, '_registry', lambda: None)
    monkeypatch.setattr(c7, '_hub', lambda: None)
    monkeypatch.setattr(c7, '_engine', lambda: run_workflow)
    for key in ('_RUN_PROGRESS', '_RUN_T0', '_RUN_TASK_T0'):
        monkeypatch.setattr(c7, key, {})
    monkeypatch.setattr(c7, '_RUN_ORDER', [])
    store = SessionStore(tmp_path / 'sessions')
    monkeypatch.setattr(chat, 'get_store', lambda: store)
    monkeypatch.setattr(chat, '_config_reasoning_mode', lambda: 'max')
    monkeypatch.setattr(chat, '_workflow_router_llm', lambda: None)
    monkeypatch.setattr(chat, '_load_workflow_templates', lambda: [])
    monkeypatch.setattr(chat, 'retrieve_sources_detailed', lambda *a, **k: ([], {'state': chat.RETR_SKIPPED, 'reason': '桩'}))
    monkeypatch.setattr(chat, 'build_context_text', lambda *a, **k: '')
    monkeypatch.setattr(chat, 'build_skill_catalog_prompt', lambda *a, **k: '')
    monkeypatch.setattr(chat, 'iter_reply_deltas', lambda *a, **k: iter([{'text': '桩回答'}]))
    monkeypatch.setattr(chat, 'generate_reply_full', lambda *a, **k: ('桩回答', '', ''))
    def runner(name, params, **kw):
        return run_workflow(path, params, llm=model, **kw)
    monkeypatch.setattr(chat, '_run_workflow_by_name', runner)
    clear_pending()
    app = FastAPI()
    c7.register_workflow_routes(app)
    chat.register_chat_routes(app)
    try:
        with TestClient(app) as client:
            yield client, model, runner, store
    finally:
        model.release.set(); clear_pending()


def parse(raw):
    return json.loads(raw.decode().split('data:', 1)[1])


async def wait_entered(model):
    assert await asyncio.to_thread(model.entered.wait, 2)


def wait_done(client, rid):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        snapshot = client.get('/api/workflows/runs/' + rid).json()
        if snapshot['status'] in TERMINAL: return snapshot
        time.sleep(.01)
    pytest.fail('运行未结束')


def test_stream_has_live_history_handle_and_stop_before_finished(wired):
    client, model, runner, _ = wired
    async def go():
        gen = stream_workflow(runner, 'probe', {})
        event, run = await anext(gen)
        assert event['type'] == 'workflow_progress' and run is None
        rid = event['run_id']; assert rid
        await wait_entered(model)
        live = client.get('/api/workflows/runs/' + rid).json()
        assert live['status'] == 'running'
        assert live['steps'][0]['status'] == 'ok' and live['steps'][0]['accept_declared'] is True
        assert client.post(f'/api/workflows/runs/{rid}/stop').json()['status'] == 'stop_requested'
        assert control_snapshot(rid)['finished'] is False
        model.release.set()
        remaining = [item async for item in gen]
        final, run = remaining[-1]
        assert final['type'] == 'workflow_result' and final['run_id'] == rid
        assert final['status'] == 'interrupted' and final['stop_reason'] == 'user'
        assert [s['status'] for s in final['steps']] == ['ok', 'ok', 'skipped']
        assert final['acceptance']['passed'] == 2
        assert model.calls == ['先完成', '慢步骤']
        assert RunHistory().get(rid)['steps'] == final['steps']
        file = final['steps'][0]['output_path']
        assert client.get('/api/workflows/output/download', params={'path': file}).content == Path(file).read_bytes()
    asyncio.run(go())


def test_disconnect_keeps_original_execution_and_cleans_waiter(wired):
    _, model, runner, _ = wired
    async def go():
        gen = stream_workflow(runner, 'probe', {})
        event, _ = await anext(gen); rid = event['run_id']
        await wait_entered(model)
        await gen.aclose()
        assert _TASKS and RunHistory().get(rid)['status'] == 'running'
        model.release.set()
        tasks = list(_TASKS); await asyncio.gather(*tasks)
        await asyncio.sleep(0)
        assert not _TASKS
        saved = RunHistory().get(rid)
        assert saved['status'] == 'ok'
        assert model.calls == ['先完成', '慢步骤', '后续步骤']
        assert RunHistory().list()['total'] == 1
    asyncio.run(go())


def test_confirm_async_returns_before_slow_step_and_consumes_once(wired):
    client, model, _, _ = wired
    pid = hold_plan(Plan(template='probe', template_exists=True, items=[PlanStep('topic','主题','科研')]))
    accepted = client.post('/api/workflows/confirm', json={'plan_id': pid, 'run_id': 'confirmed', 'async': True}).json()
    assert accepted['status'] == 'accepted' and accepted['run_id'] == 'confirmed'
    assert model.entered.wait(2)
    assert client.get(accepted['poll']).json()['status'] == 'running'
    assert client.post('/api/workflows/confirm', json={'plan_id': pid, 'async': True}).json()['status'] == 'error'
    client.post('/api/workflows/runs/confirmed/stop'); model.release.set()
    final = wait_done(client, 'confirmed')
    assert final['status'] == 'interrupted' and model.calls == ['先完成','慢步骤']


def test_confirm_sync_compatibility_returns_full_nested_result(wired):
    client, model, _, _ = wired; model.release.set()
    pid = hold_plan(Plan(template='probe', template_exists=True))
    result = client.post('/api/workflows/confirm', json={'plan_id': pid}).json()
    assert result['status'] == 'ok' and result['result']['steps'][0]['accept'] == 'passed'
    assert result['run_id'] == result['result']['run_id'] and result['confirmed_from'] == pid


def test_actual_chat_sse_persists_run_reference_and_complete_summary(wired, monkeypatch):
    _, model, _, store = wired; model.release.set()
    monkeypatch.setattr(chat, 'route', lambda *a: RouteDecision(True,'probe',{},confidence=.99))
    import workflows.compose as compose
    monkeypatch.setattr(compose, 'build_plan', lambda *a, **k: Plan(template='probe',template_exists=True))
    async def go():
        return [parse(raw) async for raw in chat.stream_chat_response('chat', '查科研论文')]
    events = asyncio.run(go())
    final = next(e for e in events if e['type'] == 'workflow_result')
    assert final['run_id'] and final['acceptance']['passed'] == 2
    assert final['steps'][0]['output_path'] and final['history_status']['state'] == 'ok'
    assert next(e for e in events if e['type'] == 'workflow_progress')['run_id'] == final['run_id']
    saved = store.load('chat')['messages'][-1]
    assert saved['workflows'] == [{'run_id':final['run_id'], 'name':'probe'}]


@pytest.mark.parametrize("route_would_execute", [False, True])
def test_chat_hold_persists_then_runs_only_after_confirmation(wired, monkeypatch, route_would_execute):
    client, model, _, store = wired
    import workflows.compose as compose

    decision = RouteDecision(route_would_execute, 'probe' if route_would_execute else None,
                             {}, confidence=.4, tentative_name='probe')
    monkeypatch.setattr(chat, 'route', lambda *a: decision)
    item = PlanStep('topic', '研究主题', '本地证据')
    monkeypatch.setattr(compose, 'build_plan', lambda *a, **k: Plan(
        template='probe', template_exists=True, needs_confirmation=True, items=[item],
    ))
    prompt = {}

    def capture(messages, *, context_text, **kwargs):
        prompt.update(message=messages[-1]['content'], context=context_text)
        return iter([{'text': '等待人工确认'}])

    monkeypatch.setattr(chat, 'iter_reply_deltas', capture)
    response = client.post('/api/chat/stream', json={
        'session_id': 'held', 'message': '查科研论文', 'thinking': 'max', 'web_search': False,
    })
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/event-stream')
    events = [parse(line.encode()) for line in response.text.splitlines() if line.startswith('data:')]
    hold, = [event for event in events if event['type'] == 'workflow_hold']
    routing, = [event for event in events
                if event['type'] == 'workflow_routing' and event.get('awaiting_confirm')]
    ref, = store.load('held')['messages'][-1]['workflows']
    assert not any(e['type'] in ('workflow_progress', 'workflow_result') for e in events)
    assert model.calls == []
    assert '没有执行' in prompt['context'] and '研究主题=本地证据' in prompt['context']
    assert '不要编造' in prompt['message']

    model.release.set()
    accepted = client.post('/api/workflows/confirm', json={'plan_id': hold['plan_id'], 'async': True}).json()
    assert accepted['status'] == 'accepted'
    assert accepted['run_id'] == routing['run_id'] == ref['run_id']
    assert hold['run_id'] == accepted['run_id']
    assert hold['name'] == ref['name'] == 'probe'
    assert hold['plan_id'] == routing['plan_id'] == ref['plan']['plan_id']
    assert hold['items'] == routing['items'] == [item.to_dict()]
    assert client.post('/api/workflows/confirm', json={'plan_id': hold['plan_id']}).json()['status'] == 'error'
    final = wait_done(client, ref['run_id'])
    assert final['status'] == 'ok'
    assert model.calls == ['先完成', '慢步骤', '后续步骤']


def test_bad_confirmation_keeps_plan_available_for_valid_request(wired):
    client, model, _, _ = wired
    pid = hold_plan(Plan(template='probe', template_exists=True), run_id='original')
    for invalid in (
        {'run_id': 'another-run'},
        {'run_id': '../invalid'},
        {'overrides': []},
        {'auto_approve': 'false'},
        {'interactive_human': True},
    ):
        reply = client.post('/api/workflows/confirm', json={'plan_id': pid, **invalid})
        assert reply.json()['status'] == 'error', reply.json()
        assert model.calls == []
    model.release.set()
    result = client.post('/api/workflows/confirm', json={'plan_id': pid}).json()
    assert result['status'] == 'ok' and result['run_id'] == 'original'


def test_hold_failure_does_not_bypass_confirmation(wired, monkeypatch):
    _, model, _, _ = wired
    monkeypatch.setattr(chat, 'route', lambda *a: RouteDecision(True,'probe',{},confidence=.99))
    import workflows.compose as compose
    monkeypatch.setattr(compose,'build_plan',lambda *a,**k: Plan(template='probe',template_exists=True,needs_confirmation=True))
    def fail(*a, **kwargs): raise RuntimeError('确认账本不可用')
    monkeypatch.setattr(compose,'hold_plan',fail)
    async def go(): return [parse(raw) async for raw in chat.stream_chat_response('hold_fail','查科研论文')]
    events = asyncio.run(go())
    assert model.calls == []
    assert any(e.get('hold_error') and e['awaiting_confirm'] for e in events)
    assert not any(e['type'] in ('workflow_progress','workflow_result') for e in events)
