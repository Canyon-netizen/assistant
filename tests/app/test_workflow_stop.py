"""真实同步引擎、异步 API 与账本验证；阻塞替身只用于控制步骤边界。"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import workflows_api as c7
from workflows.control import control_snapshot, register_run, release_run, request_stop
from workflows.engine import run_workflow
from workflows.history import RunHistory, TERMINAL


class Model:
    def __init__(self, blocked=True, fail=False):
        self.entered, self.release = threading.Event(), threading.Event()
        self.blocked, self.fail, self.calls = blocked, fail, []

    def chat(self, system, user):
        self.calls.append(user)
        if user == '慢步骤' and self.blocked:
            self.entered.set()
            assert self.release.wait(5), '测试没有释放执行中的步骤'
            if self.fail:
                raise RuntimeError('当前步骤真实失败')
        return '验收通过：' + user


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    templates = tmp_path / 'templates'
    templates.mkdir()
    path = templates / 'probe.yaml'
    path.write_text('''name: probe
steps:
  - id: first
    prompt: 先完成
    accept:
      output_contains: 验收通过
  - id: slow
    prompt: 慢步骤
    accept:
      output_contains: 验收通过
  - id: after
    prompt: 不应执行
''', encoding='utf-8')
    model = Model()
    monkeypatch.setattr(c7, '_templates_dir', lambda: templates)
    monkeypatch.setattr(c7, '_registry', lambda: None)
    monkeypatch.setattr(c7, '_hub', lambda: None)
    monkeypatch.setattr(c7, '_llm', lambda: model)
    monkeypatch.setattr(c7, '_engine', lambda: run_workflow)
    for key in ('_RUN_PROGRESS', '_RUN_T0', '_RUN_TASK_T0'):
        monkeypatch.setattr(c7, key, {})
    monkeypatch.setattr(c7, '_RUN_ORDER', [])
    app = FastAPI()
    c7.register_workflow_routes(app)
    with TestClient(app) as client:
        try:
            yield client, path, model
        finally:
            model.release.set()


def finish(client, rid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        data = client.get(f'/api/workflows/runs/{rid}').json()
        if data['status'] in TERMINAL:
            return data
        time.sleep(.01)
    pytest.fail('运行未在测试时限内结束')


def start(client, model, rid='stop'):
    result = client.post('/api/workflows/probe/run', json={'async': True, 'run_id': rid}).json()
    assert result['status'] == 'accepted'
    assert model.entered.wait(2)
    return result


def test_stop_waits_for_current_step_preserves_artifacts_and_skips_future(setup):
    client, _, model = setup
    accepted = start(client, model)
    response = client.post('/api/workflows/runs/stop/stop')
    assert response.status_code == 200 and response.json()['status'] == 'stop_requested'
    assert response.json()['current_step'] == 'slow'
    live = client.get(accepted['poll']).json()
    assert live['status'] == 'running' and live['stop_requested'] is True
    assert live['steps'][1]['status'] == 'running'
    assert live['steps'][2]['status'] == 'pending'
    assert model.calls == ['先完成', '慢步骤']  # 接收请求不能让线程伪装结束。
    assert live['steps'][0]['status'] == 'ok'
    model.release.set()
    result = finish(client, 'stop')
    assert result['status'] == 'interrupted' and result['stop_reason'] == 'user'
    assert [s['status'] for s in result['steps']] == ['ok', 'ok', 'skipped']
    assert '用户请求停止' in result['steps'][2]['error']
    assert result['steps'][2]['accept'] is None and result['steps'][2]['output_path'] is None
    assert result['acceptance']['passed'] == 2
    for step in result['steps'][:2]:
        file = step['output_path']
        assert '验收通过' in Path(file).read_text()
        assert client.get('/api/workflows/output', params={'path': file}).json()['status'] == 'ok'
    assert model.calls == ['先完成', '慢步骤']
    c7._RUN_PROGRESS.clear()
    saved = client.get(accepted['poll']).json()
    assert saved['status'] == 'interrupted' and saved['stop_reason'] == 'user'
    assert saved['steps'] == result['steps'] and saved['ended_ts'] is not None
    assert control_snapshot('stop') is None


def test_repeated_stop_and_late_stop_do_not_modify_result(setup):
    client, _, model = setup
    start(client, model)
    for _ in range(3):
        assert client.post('/api/workflows/runs/stop/stop').json()['status'] == 'stop_requested'
    model.release.set()
    result = finish(client, 'stop')
    late = client.post('/api/workflows/runs/stop/stop').json()
    assert late['status'] == 'already_finished' and late['run_status'] == 'interrupted'
    assert client.get('/api/workflows/runs/stop').json() == result


def test_stop_before_engine_enters_prevents_all_model_calls(setup, monkeypatch):
    client, _, model = setup
    waiting, release = threading.Event(), threading.Event()
    def queued(*args, **kwargs):
        waiting.set()
        assert release.wait(5)
        return run_workflow(*args, **kwargs)
    monkeypatch.setattr(c7, '_engine', lambda: queued)
    try:
        assert client.post('/api/workflows/probe/run', json={'async': True, 'run_id': 'queued'}).json()['status'] == 'accepted'
        assert waiting.wait(2)
        stopped = client.post('/api/workflows/runs/queued/stop').json()
        assert stopped['status'] == 'stop_requested' and stopped['current_step'] == ''
    finally:
        release.set()
    result = finish(client, 'queued')
    assert result['status'] == 'interrupted' and model.calls == []
    assert all(s['status'] == 'skipped' for s in result['steps'])
    assert result['acceptance']['passed'] == 0


def test_current_step_failure_is_not_hidden_by_stop(setup):
    client, _, model = setup
    model.fail = True
    start(client, model)
    client.post('/api/workflows/runs/stop/stop')
    model.release.set()
    result = finish(client, 'stop')
    assert result['status'] == 'failed' and result['stop_requested'] is True
    assert result['stop_reason'] == '' and '真实失败' in result['steps'][1]['error']
    assert model.calls == ['先完成', '慢步骤'] and control_snapshot('stop') is None


def test_stop_one_run_does_not_stop_concurrent_run(setup, monkeypatch):
    client, _, model = setup
    start(client, model, 'first-run')
    other = Model(blocked=False)
    monkeypatch.setattr(c7, '_llm', lambda: other)
    assert client.post('/api/workflows/probe/run', json={'run_id': 'other-run'}).json()['status'] == 'ok'
    client.post('/api/workflows/runs/first-run/stop')
    model.release.set()
    assert finish(client, 'first-run')['status'] == 'interrupted'
    assert finish(client, 'other-run')['status'] == 'ok'
    assert len(other.calls) == 3


def test_direct_engine_call_has_same_stop_api_and_persistent_result(setup):
    client, path, model = setup
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(run_workflow, str(path), llm=model, run_id='direct')
        try:
            assert model.entered.wait(2)
            assert client.post('/api/workflows/runs/direct/stop').json()['status'] == 'stop_requested'
            live = client.get('/api/workflows/runs/direct').json()
            assert live['stop_requested'] is True and live['current_step'] == 'slow'
        finally:
            model.release.set()
        assert future.result(timeout=5).status == 'interrupted'
    assert RunHistory().get('direct')['stop_reason'] == 'user'


def test_stop_during_final_step_is_not_claimed_done_until_it_returns(setup):
    client, path, model = setup
    path.write_text('name: probe\nsteps:\n  - id: slow\n    prompt: 慢步骤\n', encoding='utf-8')
    start(client, model)
    client.post('/api/workflows/runs/stop/stop')
    assert client.get('/api/workflows/runs/stop').json()['status'] in ('pending', 'running')
    model.release.set()
    result = finish(client, 'stop')
    assert result['status'] == 'interrupted' and result['steps'][0]['status'] == 'ok'
    assert Path(result['steps'][0]['output_path']).is_file()


def test_completed_run_is_not_changed_by_late_stop(setup):
    client, _, model = setup
    model.blocked = False
    result = client.post('/api/workflows/probe/run', json={'run_id': 'done'}).json()['result']
    assert result['status'] == 'ok'
    assert client.post('/api/workflows/runs/done/stop').json()['run_status'] == 'ok'
    assert client.get('/api/workflows/runs/done').json()['stop_requested'] is False


@pytest.mark.parametrize('rid,code', [('missing', 404), ('invalid space', 422)])
def test_invalid_stop_does_not_claim_success(setup, rid, code):
    assert setup[0].post(f'/api/workflows/runs/{rid}/stop').status_code == code


def test_run_without_active_control_cannot_be_claimed_stopped(setup):
    client, path, _ = setup
    RunHistory().start('probe', str(path), 'unmanaged')
    assert client.post('/api/workflows/runs/unmanaged/stop').status_code == 409
    assert RunHistory().get('unmanaged')['status'] == 'pending'


def test_invalid_template_releases_queued_control(setup):
    client, path, _ = setup
    path.write_text('steps: [', encoding='utf-8')
    client.post('/api/workflows/probe/run', json={'async': True, 'run_id': 'bad'})
    assert finish(client, 'bad')['status'] == 'failed'
    assert control_snapshot('bad') is None


def test_sync_endpoint_can_be_stopped_while_its_response_is_pending(setup):
    client, _, model = setup
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(client.post, '/api/workflows/probe/run', json={'run_id': 'sync'})
        try:
            assert model.entered.wait(2)
            assert client.post('/api/workflows/runs/sync/stop').json()['status'] == 'stop_requested'
            assert not future.done()
        finally:
            model.release.set()
        response = future.result(timeout=5).json()
    assert response['status'] == response['run_status'] == 'interrupted'
    assert model.calls == ['先完成', '慢步骤']


def test_storage_failure_does_not_disable_active_stop_or_lose_artifact(setup, monkeypatch):
    client, _, model = setup
    def unavailable(*args, **kwargs):
        raise OSError('历史库不可读')
    monkeypatch.setattr(RunHistory, 'start', unavailable)
    accepted = start(client, model)
    assert accepted['history_status']['state'] == 'unavailable'
    assert client.post('/api/workflows/runs/stop/stop').json()['status'] == 'stop_requested'
    model.release.set()
    result = finish(client, 'stop')
    assert result['status'] == 'interrupted' and result['history_status']['state'] == 'unavailable'
    assert Path(result['steps'][0]['output_path']).is_file()
    # 终态回调先于后台包装器收尾；先等真实后台完成，再模拟缓存丢失。
    deadline = time.monotonic() + 5
    while 'stop' in c7._RUN_TASK_T0 and time.monotonic() < deadline:
        time.sleep(.01)
    assert 'stop' not in c7._RUN_TASK_T0, '后台尚未收尾，不能提前清理缓存'
    c7._RUN_PROGRESS.clear()
    monkeypatch.setattr(RunHistory, 'get', unavailable)
    assert client.post('/api/workflows/runs/stop/stop').status_code == 503


def test_stop_during_final_callback_cannot_rewrite_completed_run(setup):
    _, path, model = setup
    model.blocked = False
    replies = []
    def callback(run):
        if run.status in TERMINAL:
            replies.append(request_stop(run.run_id))
    run = run_workflow(str(path), llm=model, run_id='sealed', on_step=callback)
    assert run.status == 'ok' and replies == [None]
    assert RunHistory().get('sealed')['stop_requested'] is False


def test_control_seal_rejects_late_stop_and_duplicate_identity():
    control = register_run('control-test')
    try:
        with pytest.raises(ValueError):
            register_run('control-test')
        assert control.begin_step('first')
        assert request_stop('control-test')['stop_requested'] is True
        assert not control.begin_step('future')
        assert control.seal() is True and request_stop('control-test') is None
    finally:
        release_run(control)
    assert control_snapshot('control-test') is None
