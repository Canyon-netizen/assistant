"""实际 HTTP 保存与实际引擎执行共用定义，校验和编辑不调用技能。"""
import hashlib
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import workflows_api as routes
from workflows import DefinitionStore, run_workflow
from workflows.history import RunHistory

SOURCE = '''name: experiment_units
description: 实验单位归一化
params:
  value: {type: number, default: 25}
steps:
  - id: convert
    skill: unit_convert
    params: {value: "${value}", from_unit: cm, to_unit: m}
    accept: {output_contains: '"value": 0.25'}
'''


def test_canvas_http_only_converts_without_saving_or_running(client):
    c, calls, root = client
    read = c.post('/api/workflows/definitions/canvas', json={'yaml': SOURCE})
    assert read.status_code == 200 and read.json()['yaml'] == SOURCE
    spec = read.json()['spec']; spec['editor'] = {'layout': {'convert': {'x': 120, 'y': 40}}}
    edited = c.post('/api/workflows/definitions/canvas', json={'yaml': SOURCE, 'spec': spec})
    assert edited.status_code == 200 and edited.json()['yaml'].startswith(SOURCE)
    assert calls == [] and not (root / 'workflow_definitions').exists()


def test_invalid_canvas_http_does_not_run_or_save(client):
    c, calls, root = client
    spec = c.post('/api/workflows/definitions/canvas', json={'yaml': SOURCE}).json()['spec']
    spec['steps'][0]['depends_on'] = ['convert']
    assert c.post('/api/workflows/definitions/canvas', json={'yaml': SOURCE, 'spec': spec}).status_code == 422
    assert calls == [] and not (root / 'workflow_definitions').exists()


@pytest.mark.parametrize('asynchronous', [False, True])
def test_node_values_http_and_saved_history_use_actual_engine(client, asynchronous):
    import time
    c, calls, root = client
    assert c.put('/api/workflows/definitions/experiment_units', json={'yaml':SOURCE}).status_code == 200
    response = c.post('/api/workflows/experiment_units/run', json={'capture_values':True, 'async':asynchronous})
    assert response.status_code == 200
    rid = response.json()['run_id']
    for _ in range(100):
        saved = c.get('/api/workflows/runs/' + rid).json()
        if saved['status'] not in ('pending', 'running'): break
        time.sleep(.01)
    assert saved['status'] == 'ok' and len(calls) == 1
    values = saved['steps'][0]['values']
    assert values['inputs']['value']['params']['value'] == 25
    assert values['output']['value']['value'] == .25
    from workflows import RunHistory
    assert RunHistory(root).get(rid)['steps'][0]['values'] == values


@pytest.mark.parametrize('option', ['false', 1, None, {}])
def test_invalid_node_value_option_rejected_before_registration(client, option, monkeypatch):
    c, calls, root = client
    assembled = []
    monkeypatch.setattr(routes, '_registry', lambda: assembled.append(True))
    response = c.post('/api/workflows/experiment_units/run', json={'capture_values':option})
    assert response.status_code == 422
    assert calls == [] and assembled == [] and not (root / 'workflow_history.db').exists()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    builtin = Path(__file__).resolve().parents[3] / 'workflows/templates'
    old = os.environ.get('WORKFLOW_DEFINITION_ROUTES')
    if old:
        exec(compile(Path(old).read_text(), str(routes.__file__), 'exec'), routes.__dict__)
    monkeypatch.setattr(routes, '_templates_dir', lambda: builtin)
    calls = []
    class Registry:
        def call(self, skill, **params):
            from skills.math.unit_convert import run
            assert skill == 'unit_convert'
            result = run(**params); calls.append((params, result))
            return result
    monkeypatch.setattr(routes, '_registry', lambda: Registry())
    monkeypatch.setattr(routes, '_llm', lambda: None)
    monkeypatch.setattr(routes, '_hub', lambda: None)
    app = FastAPI(); routes.register_workflow_routes(app)
    with TestClient(app) as c:
        yield c, calls, tmp_path


def test_save_and_run_user_definition_via_real_engine(client):
    c, calls, root = client
    checked = c.post('/api/workflows/definitions/validate', json={'yaml': SOURCE})
    assert checked.status_code == 200 and calls == []
    saved = c.put('/api/workflows/definitions/experiment_units', json={'yaml': SOURCE})
    assert saved.status_code == 200 and calls == []
    definition = saved.json()['definition']
    assert c.get('/api/workflows/definitions/experiment_units').json()['definition'] == {k:v for k,v in definition.items() if k != 'node_count'}
    templates = c.get('/api/workflows').json()['templates']
    item = next(t for t in templates if t['name'] == 'experiment_units')
    assert item['source'] == 'custom' and item['params'][0]['type'] == 'number'
    run = c.post('/api/workflows/experiment_units/run', json={'params': {}}).json()
    assert run['status'] == 'ok' and run['result']['steps'][0]['accept'] == 'passed'
    assert calls[0][1]['value'] == 0.25
    record = RunHistory(root).get(run['run_id'])
    assert record['template_sha256'] == hashlib.sha256(SOURCE.encode()).hexdigest()


def test_builtin_read_copy_and_stale_write(client):
    c, calls, _ = client
    builtin = c.get('/api/workflows/definitions/paper_deep_read').json()['definition']
    assert builtin['editable'] is False
    assert c.put('/api/workflows/definitions/paper_deep_read', json={'yaml': builtin['yaml']}).status_code == 409
    old = c.put('/api/workflows/definitions/experiment_units', json={'yaml': SOURCE}).json()['definition']
    changed = SOURCE.replace('default: 25', 'default: 100')
    assert c.put('/api/workflows/definitions/experiment_units', json={'yaml': changed}).status_code == 409
    assert c.put('/api/workflows/definitions/experiment_units', json={'yaml': changed, 'revision': old['revision']}).status_code == 200
    assert c.put('/api/workflows/definitions/experiment_units', json={'yaml': SOURCE, 'revision': old['revision']}).status_code == 409
    assert calls == []


def test_edit_during_submission_uses_fixed_version(client, monkeypatch):
    c, calls, root = client
    saved = c.put('/api/workflows/definitions/experiment_units', json={'yaml': SOURCE}).json()['definition']
    def runner(path, *args, **kwargs):
        DefinitionStore().save('experiment_units', SOURCE.replace('default: 25', 'default: 100'), saved['revision'])
        assert Path(path).read_text() == SOURCE
        return run_workflow(path, *args, **kwargs)
    monkeypatch.setattr(routes, '_engine', lambda: runner)
    result = c.post('/api/workflows/experiment_units/run', json={'params': {}}).json()
    assert result['status'] == 'ok' and calls[0][1]['value'] == 0.25
    assert 'default: 100' in DefinitionStore().read('experiment_units')['yaml']
    assert RunHistory(root).get(result['run_id'])['template_sha256'] == hashlib.sha256(SOURCE.encode()).hexdigest()


def test_validation_failure_and_corrupt_list_are_explicit(client):
    c, calls, root = client
    assert c.put('/api/workflows/definitions/experiment_units', json={'yaml': SOURCE.replace('skill: unit_convert', 'type: branch')}).status_code == 422
    assert calls == [] and not (root / 'workflow_definitions/experiment_units.yaml').exists()
    folder = root / 'workflow_definitions'; folder.mkdir(exist_ok=True)
    (folder / 'broken.yaml').write_text('name: broken\nsteps: wrong')
    listing = c.get('/api/workflows').json()
    assert listing['definition_status']['state'] == 'partial'
    assert listing['definition_status']['errors'][0]['name'] == 'broken'
    assert any(t['name'] == 'paper_deep_read' for t in listing['templates'])


def test_storage_failure_does_not_call_skills_or_return_success(client, monkeypatch):
    c, calls, _ = client
    def fail(*args): raise OSError('disk full')
    monkeypatch.setattr(DefinitionStore, 'save', fail)
    result = c.put('/api/workflows/definitions/experiment_units', json={'yaml': SOURCE})
    assert result.status_code == 503 and calls == []


def test_all_builtin_research_templates_can_be_copied_and_validated(client):
    c, calls, _ = client
    names = [t['name'] for t in c.get('/api/workflows').json()['templates']]
    assert 'paper_deep_read' in names and 'repro_bench' in names
    for name in names:
        source = c.get('/api/workflows/definitions/' + name).json()['definition']['yaml']
        copied = source.replace('name: ' + name, 'name: my_' + name, 1)
        result = c.post('/api/workflows/definitions/validate', json={'yaml': copied})
        assert result.status_code == 200, (name, result.json())
    assert calls == []


def test_required_value_can_be_left_in_definition_but_not_execution(client):
    c, calls, root = client
    source = SOURCE.replace('value: {type: number, default: 25}', 'value: {type: number, required: true}')
    assert c.post('/api/workflows/definitions/validate', json={'yaml': source}).status_code == 200
    assert c.put('/api/workflows/definitions/experiment_units', json={'yaml': source}).status_code == 200
    rejected = c.post('/api/workflows/experiment_units/run', json={'params': {}})
    assert rejected.status_code == 422 and calls == []
    assert not (root / 'workflow_history.db').exists()
    accepted = c.post('/api/workflows/experiment_units/run', json={'params': {'value': 25}})
    assert accepted.status_code == 200 and accepted.json()['status'] == 'ok'
    assert len(calls) == 1 and calls[0][1]['value'] == .25


def test_required_declaration_still_checks_default_type(client):
    c, calls, _ = client
    source = SOURCE.replace('type: number, default: 25', 'type: number, required: true, default: invalid')
    assert c.post('/api/workflows/definitions/validate', json={'yaml': source}).status_code == 422
    assert calls == []


def test_unreadable_custom_directory_keeps_builtin_templates(client, monkeypatch):
    c, calls, root = client
    folder = root / 'workflow_definitions'; folder.mkdir()
    original = Path.iterdir
    def fail(path):
        if path == folder: raise PermissionError('not readable')
        return original(path)
    monkeypatch.setattr(Path, 'iterdir', fail)
    result = c.get('/api/workflows').json()
    assert result['definition_status']['state'] == 'degraded'
    assert any(t['name'] == 'paper_deep_read' for t in result['templates'])
    assert calls == []
