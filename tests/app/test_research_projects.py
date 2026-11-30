"""项目到真实任务与运行；用实际存储/产物证明接线，不以样例卡片作验收。"""
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import research_projects as projects
from app.backend.llm_runtime import LLMTarget
from app.backend.tasks import TaskStore, register_task_routes
from workflows import run_workflow
from workflows.history import RunHistory

API = '/api/research-projects'
PID = 'a' * 32


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path / 'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG', str(tmp_path / 'arxiv.json'))
    monkeypatch.setenv('C8_SCHEDULER_ENABLED', '0')
    app = FastAPI(); projects.register_research_project_routes(app); register_task_routes(app)
    with TestClient(app) as client:
        yield client, tmp_path


def create(client, pid=PID, **fields):
    return client.post(API, json=dict(title='复现跨语言推理', objective='比较同预算下的准确率与成本', request_id=pid, **fields))


def task():
    return TaskStore().create({'title': '核对真实实验材料', 'due_at': 2000000000, 'status': 'completed'})


def test_creation_receipt_restart_updates_archive_and_data_root_isolation(setup, monkeypatch):
    client, root = setup
    first = create(client); assert first.status_code == 201
    p = first.json()['project']; assert p['id'] == PID and not p['replayed']
    retried = create(client); assert retried.status_code == 201
    replay = retried.json()['project']; assert replay['replayed'] and replay['id'] == PID
    assert len(projects.ProjectStore().list()) == 1
    changed = client.post(API, json={'title': '另一课题', 'objective': '其他目标', 'request_id': PID})
    assert changed.status_code == 409 and len(projects.ProjectStore().list()) == 1
    updated = client.patch(API+'/'+PID, json={'revision': 1, 'stage': 'experiment', 'objective': '先复现基线，再比较同预算准确率'}).json()['project']
    assert updated['revision'] == 2 and projects.ProjectStore().get(PID)['objective'] == updated['objective']
    assert client.patch(API+'/'+PID, json={'revision': 1, 'objective': '旧界面覆盖'}).status_code == 409
    assert projects.ProjectStore().get(PID)['objective'] == updated['objective']
    archived = client.patch(API+'/'+PID, json={'revision': 2, 'status': 'archived'}).json()['project']
    assert client.get(API).json()['projects'] == []
    assert client.get(API+'?include_archived=true').json()['projects'][0]['id'] == PID
    assert projects.ProjectStore().get(PID)['status'] == 'archived'
    assert client.patch(API+'/'+PID, json={'revision': archived['revision'], 'status': 'active'}).status_code == 200
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(root/'other-user'))
    assert client.get(API).json()['projects'] == []
    assert (root/'research_projects.db').is_file()


def test_existing_tasks_latest_actual_run_artifact_and_unlink_do_not_claim_research_done(setup):
    client, root = setup; create(client); t = task()
    linked = client.put(API+'/'+PID+'/tasks', json={'task_id':t['id'],'revision':1})
    assert linked.status_code == 200 and linked.json()['project']['revision'] == 2
    # 重试同一个已经存在的关联不新增，也不虚增版本。
    assert client.put(API+'/'+PID+'/tasks', json={'task_id':t['id'],'revision':2}).json()['project']['revision'] == 2
    context = {'id':t['id'],'title':t['title'],'source':None}
    template = root/'local.yaml'
    template.write_text(yaml.safe_dump({'name':'local-check','steps':[{'id':'report','type':'prompt','prompt':'比较真实材料','accept':{'output_contains':'基线'}}]},allow_unicode=True))
    class Model:
        def chat(self, **kw): return '# 实验核对\n\n基线准确率 0.62。这里只是测试材料，不是科研结论。'
    record = RunHistory().start('local-check', str(template), 'project-run', task_context=context, task_request_hash='c'*64)
    run = run_workflow(str(template), llm=Model(), recorder=record, run_id='project-run')
    p = client.get(API+'/'+PID).json()['project']; item = p['tasks'][0]
    assert p['stage'] == 'literature' and p['status'] == 'active'
    assert item['task']['task_status'] == 'completed'
    assert item['latest_run'] is not None and item['latest_run']['run_id'] == 'project-run' and item['latest_run']['status'] == 'ok'
    path = item['latest_run']['steps'][0]['output_path']
    assert path == run.steps[0].output_path and '基线准确率 0.62' in __import__('pathlib').Path(path).read_text()
    later = RunHistory().start('unavailable-model', run_id='later-failed', task_context=context, task_request_hash='d'*64)
    later.update(error='模型暂时不可用')
    current = client.get(API+'/'+PID).json()['project']['tasks'][0]
    assert current['latest_run'] is not None and current['latest_run']['run_id'] == 'later-failed' and current['latest_run']['status'] == 'failed'
    assert current['run_count'] == 2 and current['task']['task_status'] == 'completed'
    removed = client.request('DELETE',API+'/'+PID+'/tasks',json={'task_id':t['id'],'revision':2})
    assert removed.status_code == 200
    assert client.get(API+'/'+PID).json()['project']['tasks'] == []
    assert TaskStore().get(t['id'])['id'] == t['id'] and RunHistory().get('project-run')['steps'][0]['output_path'] == path


def test_missing_task_task_failure_run_failure_and_corrupt_association_are_distinct(setup, monkeypatch):
    client, root = setup; create(client); t = task()
    client.put(API+'/'+PID+'/tasks',json={'task_id':t['id'],'revision':1})
    with monkeypatch.context() as patch:
        patch.setattr(RunHistory,'for_task',lambda *a,**k: (_ for _ in ()).throw(OSError('账本损坏')))
        item=client.get(API+'/'+PID).json()['project']['tasks'][0]
        assert item['state']=='available' and item['run_state']=='unavailable' and item['latest_run'] is None
        assert '账本损坏' in item['run_reason']
    with monkeypatch.context() as patch:
        patch.setattr(TaskStore,'get',lambda *a,**k: (_ for _ in ()).throw(sqlite3.OperationalError('busy')))
        item=client.get(API+'/'+PID).json()['project']['tasks'][0]
        assert item['state']=='unavailable' and 'busy' in item['reason']
    TaskStore().delete(t['id'])
    item=client.get(API+'/'+PID).json()['project']['tasks'][0]
    assert item['state']=='missing' and item['title_at_link']==t['title']
    with sqlite3.connect(root/'research_projects.db') as conn:
        conn.execute("UPDATE project_tasks SET task_id='wrong'")
    assert client.get(API+'/'+PID).status_code==503


def test_transaction_conflicts_limit_and_rollback_leave_authoritative_state(setup, monkeypatch):
    client, root=setup;create(client)
    def save(label):
        try:return projects.ProjectStore().update(PID,{'revision':1,'title':label})['title']
        except projects.ProjectConflict:return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(save,['第一轮','第二轮']))
    assert results.count('conflict')==1 and projects.ProjectStore().get(PID)['revision']==2
    monkeypatch.setattr(projects,'MAX_PROJECTS',1)
    assert create(client,'b'*32).status_code==422 and len(projects.ProjectStore().list())==1
    t=task();monkeypatch.setattr(projects,'MAX_TASKS',1)
    assert client.put(API+'/'+PID+'/tasks',json={'task_id':t['id'],'revision':2}).status_code==200
    another=task()
    assert client.put(API+'/'+PID+'/tasks',json={'task_id':another['id'],'revision':3}).status_code==422
    assert len(client.get(API+'/'+PID).json()['project']['tasks'])==1
    with sqlite3.connect(root/'research_projects.db') as conn:
        conn.execute("CREATE TRIGGER reject_update BEFORE UPDATE ON research_projects BEGIN SELECT RAISE(FAIL,'unwritable'); END")
    assert client.request('DELETE',API+'/'+PID+'/tasks',json={'task_id':t['id'],'revision':3}).status_code==503
    assert len(client.get(API+'/'+PID).json()['project']['tasks'])==1


@pytest.mark.parametrize('bad',[{'stage':'done'}, {'title':''}, {'objective':'x'*3001}, {'request_id':False}, {'unknown':1}])
def test_input_rejection_cannot_create_records(setup,bad):
    client,_=setup;body={'title':'课题','objective':'可核对目标','request_id':PID};body.update(bad)
    assert client.post(API,json=body).status_code==422 and client.get(API).json()['projects']==[]


@pytest.mark.parametrize('bad', [1, 'true', None])
def test_fork_rejects_non_boolean_copy_active_directions(setup, bad):
    client, _ = setup
    assert create(client).status_code == 201
    response = client.post(API+'/'+PID+'/fork', json=dict(
        request_id='b'*32, title='分拆课题', objective='核对方向', copy_active_directions=bad))
    assert response.status_code == 422 and 'copy_active_directions' in response.json()['detail']
    assert [project['id'] for project in client.get(API).json()['projects']] == [PID]


def test_fork_can_request_active_directions_when_source_has_none(setup):
    client, _ = setup
    assert create(client).status_code == 201
    response = client.post(API+'/'+PID+'/fork', json=dict(
        request_id='b'*32, title='分拆课题', objective='核对方向', copy_active_directions=True))
    assert response.status_code == 201, response.text
    assert response.json()['copied_directions'] == 0


def test_fork_suggest_accepts_no_body_and_rejects_invalid_input_before_model(setup, monkeypatch):
    client, root = setup
    url = API + '/' + PID + '/fork-suggest'
    assert create(client).status_code == 201
    calls = []

    def target(settings):
        calls.append(settings)
        return LLMTarget('ollama', '', '', '', '未配置模型')

    monkeypatch.setattr(LLMTarget, 'from_settings', target)
    for body in ([], {'unknown': True}, {'hint': 42}, {'hint': 'a' * 501}):
        assert client.post(url, json=body).status_code == 422
    assert client.post(API + '/' + 'b' * 32 + '/fork-suggest').status_code == 404
    assert not calls

    before = (root / 'research_projects.db').read_bytes()
    response = client.post(url)
    assert response.status_code == 200
    result = response.json()
    assert result['status'] == 'ok' and result['mode'] == 'heuristic'
    assert result['fallback_reason'] == '未配置模型'
    suggestion = result['suggestion']
    assert suggestion['stage'] == 'idea_review'
    assert 100 <= len(suggestion['objective']) <= 1200
    assert '范围边界' in suggestion['objective']
    assert suggestion['recommended_paper_ids'] == suggestion['recommended_direction_tags'] == []
    assert len(calls) == 1 and (root / 'research_projects.db').read_bytes() == before
    assert not (root / 'assistant_state.db').exists()


def test_fork_suggest_falls_back_without_model_observation_when_slots_are_full(setup, monkeypatch):
    client, _ = setup
    assert create(client).status_code == 201
    calls, observations = [], []

    class Model:
        def chat_full(self, *args, **kwargs):
            calls.append((args, kwargs))
            return {'text': ''}

    monkeypatch.setattr(LLMTarget, 'from_settings',
                        lambda settings: LLMTarget('openai', 'mock', 'https://example.test/v1', 'fake'))
    monkeypatch.setattr(LLMTarget, 'build_client', lambda *_args, **_kwargs: (Model(), ''))
    monkeypatch.setattr('app.backend.llm_runtime.record_client_result',
                        lambda *args: observations.append(args))
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(projects, '_FORK_MODEL_SLOTS', slots)
    with slots:
        response = client.post(API + '/' + PID + '/fork-suggest', json={'hint': '独立评估延迟'})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['mode'] == 'heuristic'
    assert result['fallback_reason'] == '当前模型并发繁忙，已切换规则草案'
    assert '独立评估延迟' in result['suggestion']['objective']
    assert calls == observations == []


def test_fork_suggest_falls_back_for_invalid_json_and_a_blocking_model(setup, monkeypatch):
    client, _ = setup
    assert create(client).status_code == 201
    url = API + '/' + PID + '/fork-suggest'
    started, unblock, finished = threading.Event(), threading.Event(), threading.Event()

    class InvalidModel:
        def chat_full(self, *_args, **_kwargs):
            return {'text': '{"title":"新课题","objective":"过短"}'}

    class SlowModel:
        def chat_full(self, *_args, **_kwargs):
            started.set()
            unblock.wait(2)
            finished.set()
            return {'text': '迟到内容'}

    target = LLMTarget('openai', 'mock', 'https://example.test/v1', 'fake')
    monkeypatch.setattr(LLMTarget, 'from_settings', lambda settings: target)
    monkeypatch.setattr(LLMTarget, 'build_client', lambda *_args, **_kwargs: (InvalidModel(), ''))
    invalid = client.post(url, json={'hint': '独立评估延迟'})
    assert invalid.status_code == 200 and invalid.json()['mode'] == 'heuristic'
    assert '未通过校验' in invalid.json()['fallback_reason']
    assert '独立评估延迟' in invalid.json()['suggestion']['objective']

    monkeypatch.setattr(LLMTarget, 'build_client', lambda *_args, **_kwargs: (SlowModel(), ''))
    monkeypatch.setattr(projects, '_FORK_TIMEOUT', .05)
    try:
        slow = client.post(url, json={})
        assert started.is_set() and not finished.is_set()
        assert slow.status_code == 200 and slow.json()['mode'] == 'heuristic'
        assert '超过 30 秒' in slow.json()['fallback_reason']
    finally:
        unblock.set()


@pytest.mark.parametrize('bad',[True,0,1.5,'1',None])
def test_strict_revision_rejects_wrong_types_without_change(setup,bad):
    client,_=setup;create(client)
    assert client.patch(API+'/'+PID,json={'revision':bad,'title':'不会覆盖'}).status_code==422
    assert projects.ProjectStore().get(PID)['title']=='复现跨语言推理'


def test_archived_project_keeps_links_and_invalid_storage_is_not_empty(setup):
    client,root=setup;create(client);t=task()
    client.put(API+'/'+PID+'/tasks',json={'task_id':t['id'],'revision':1})
    client.patch(API+'/'+PID,json={'revision':2,'status':'archived'})
    assert client.request('DELETE',API+'/'+PID+'/tasks',json={'task_id':t['id'],'revision':3}).status_code==409
    assert len(client.get(API+'/'+PID).json()['project']['tasks'])==1
    with sqlite3.connect(root/'research_projects.db') as conn:conn.execute("UPDATE research_projects SET stage='fabricated'")
    assert client.get(API).status_code==503 and client.get(API+'/'+PID).status_code==503


def test_unavailable_task_source_and_missing_ids_do_not_bind(setup, monkeypatch):
    client,_=setup;create(client);t=task()
    monkeypatch.setattr(TaskStore,'get',lambda *a: dict(t,source_status='unavailable'))
    assert client.put(API+'/'+PID+'/tasks',json={'task_id':t['id'],'revision':1}).status_code==503
    assert client.get(API+'/'+PID).json()['project']['tasks']==[]
    assert client.get(API+'/'+'b'*32).status_code==404 and client.get(API+'/invalid').status_code==422


def test_full_server_registers_actual_project_routes(setup):
    from app.backend.server import create_app
    paths = {getattr(route, 'path', None) for route in create_app().routes}
    assert {'/api/research-projects', '/api/research-projects/objective-draft'} <= paths
