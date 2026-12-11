"""真实异步 HTTP、引擎及 SQLite：等待时不能执行后续，明确决定才放行。"""
import threading
import time
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import workflows_api as c7
from workflows import run_workflow, RunHistory
from workflows.control import request_stop, control_snapshot
from workflows.compose import Plan, hold_plan
from workflows.history import TERMINAL

SOURCE = '''name: review_lab
steps:
  - id: first
    skill: unit_convert
    params: {value: 25, from_unit: cm, to_unit: m}
    accept: {output_contains: '"value": 0.25'}
  - id: review
    type: human
    prompt: '核对真实测量后继续 <img src=x onerror=alert(1)>'
    params:
      measured: "${steps.first.result.value}"
      api_key: secret-test-key
    on_error: skip
  - id: after
    skill: unit_convert
    params: {value: "${steps.first.result.value}", from_unit: m, to_unit: cm}
    accept: {output_contains: '"value": 25.0'}
'''

class Registry:
    def __init__(self): self.calls = []
    def call(self, name, **kwargs):
        from skills.math.unit_convert import run
        self.calls.append(kwargs)
        return run(**kwargs)

@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    folder = tmp_path/'templates'; folder.mkdir()
    path = folder/'review_lab.yaml'; path.write_text(SOURCE)
    registry, started = Registry(), []
    for key in ('_RUN_PROGRESS','_RUN_T0','_RUN_TASK_T0'):
        monkeypatch.setattr(c7,key,{})
    monkeypatch.setattr(c7,'_RUN_ORDER',[])
    monkeypatch.setattr(c7,'_templates_dir',lambda:folder)
    monkeypatch.setattr(c7,'_registry',lambda:registry)
    monkeypatch.setattr(c7,'_llm',lambda:None)
    monkeypatch.setattr(c7,'_hub',lambda:None)
    monkeypatch.setattr(c7,'_engine',lambda:run_workflow)
    app=FastAPI(); c7.register_workflow_routes(app)
    with TestClient(app) as client:
        try: yield client,path,registry,started
        finally:
            for rid in started: request_stop(rid)
            for rid in started: final(client,rid)

def poll(client,rid,predicate):
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        r=client.get('/api/workflows/runs/'+rid).json()
        if predicate(r): return r
        time.sleep(.01)
    pytest.fail('没有读到预期真实运行状态')

def final(client,rid): return poll(client,rid,lambda r:r['status'] in TERMINAL)

def start(setup,rid='review-run',**options):
    client,_,_,started=setup
    started.append(rid)
    r=client.post('/api/workflows/review_lab/run',json={'run_id':rid,'async':True,'interactive_human':True,**options})
    assert r.status_code==200 and r.json()['status']=='accepted'
    return poll(client,rid,lambda r:r.get('approval') is not None)

def decide(client,rid,approval,approved,**overrides):
    return client.post('/api/workflows/runs/'+rid+'/approval',json={
        'step_id':approval['step_id'],'request_id':approval['request_id'],'approved':approved,**overrides})

def test_waiting_uses_real_resolved_values_no_future_execution_and_no_default_preview_storage(setup):
    client,_,registry,_=setup; live=start(setup)
    a=live['approval']; assert live['status']=='running' and live['steps'][1]['status']=='running'
    assert [s['status'] for s in live['steps']]==['ok','running','pending']
    assert len(registry.calls)==1 and registry.calls[0]['value']==25
    assert a['preview']['value']['params']['measured']==.25
    assert a['preview']['value']['params']['api_key']=='[已打码]' and a['preview']['redacted']
    saved=RunHistory().get('review-run')
    assert saved['steps'][1]['human_decision']['state']=='waiting'
    assert all(s['values']['state']=='not_recorded' for s in saved['steps'])
    assert '核对真实测量' not in str(saved) and 'secret-test-key' not in str(live)
    response=decide(client,'review-run',a,True)
    assert response.status_code==200 and response.json()['status']=='decision_received'
    result=final(client,'review-run')
    assert result['status']=='ok' and len(registry.calls)==2 and registry.calls[1]['value']==.25
    decision=result['steps'][1]['human_decision']
    assert decision['state']=='approved' and decision['resolved_at']>=decision['requested_at']
    assert result['acceptance']['passed']==2
    assert control_snapshot('review-run') is None
    c7._RUN_PROGRESS.clear(); assert client.get('/api/workflows/runs/review-run').json()['steps']==result['steps']

def test_confirmed_chat_plan_can_still_wait_at_a_human_step(setup):
    client, _, registry, started = setup
    run_id = 'held-gate'
    started.append(run_id)
    plan_id = hold_plan(Plan(template='review_lab', template_exists=True), run_id=run_id)
    accepted = client.post('/api/workflows/confirm', json={
        'plan_id': plan_id, 'async': True, 'interactive_human': True,
    }).json()
    assert accepted['status'] == 'accepted' and accepted['run_id'] == run_id
    live = poll(client, run_id, lambda run: run.get('approval') is not None)
    assert len(registry.calls) == 1 and live['steps'][2]['status'] == 'pending'
    assert decide(client, run_id, live['approval'], False).status_code == 200
    assert final(client, run_id)['steps'][2]['status'] == 'skipped'
    assert len(registry.calls) == 1


def test_reject_cannot_be_bypassed_by_skip_policy(setup):
    client,_,registry,_=setup; a=start(setup)['approval']
    assert decide(client,'review-run',a,False).status_code==200
    r=final(client,'review-run')
    assert r['status']=='failed' and len(registry.calls)==1
    assert r['steps'][1]['status']=='failed' and r['steps'][1]['human_decision']['state']=='rejected'
    assert r['steps'][2]['status']=='skipped' and r['acceptance']['passed']==1

def test_stop_wakes_waiting_confirmation_and_preserves_first_result(setup):
    client,_,registry,_=setup; a=start(setup)['approval']
    assert client.post('/api/workflows/runs/review-run/stop').json()['status']=='stop_requested'
    r=final(client,'review-run'); assert r['status']=='interrupted' and r['stop_reason']=='user'
    assert r['steps'][0]['accept']=='passed' and len(registry.calls)==1
    assert r['steps'][1]['human_decision']['state']=='stopped' and r['steps'][1]['status']=='skipped'
    assert decide(client,'review-run',a,True).status_code==409

def test_wrong_run_node_request_duplicate_and_conflicting_decisions_do_not_release(setup):
    client,_,registry,_=setup; a=start(setup)['approval']
    for rid,override in [('missing',{}),('review-run',{'step_id':'after'}),('review-run',{'request_id':'old'})]:
        assert decide(client,rid,a,True,**override).status_code==409
    assert len(registry.calls)==1 and client.get('/api/workflows/runs/review-run').json()['approval']['state']=='waiting'
    assert decide(client,'review-run',a,False).status_code==200
    assert decide(client,'review-run',a,True).status_code==409
    assert final(client,'review-run')['status']=='failed'

def test_one_run_decision_does_not_release_another_run(setup):
    client,_,registry,_=setup; a=start(setup,'one')['approval']; b=start(setup,'two')['approval']
    assert a['request_id']!=b['request_id'] and len(registry.calls)==2
    assert decide(client,'two',a,True).status_code==409
    assert decide(client,'one',a,True).status_code==200; assert final(client,'one')['status']=='ok'
    assert client.get('/api/workflows/runs/two').json()['approval']['state']=='waiting'
    assert len(registry.calls)==3; decide(client,'two',b,False)
    assert final(client,'two')['status']=='failed'

def test_sequential_confirmation_rejects_old_button(setup):
    client,path,registry,_=setup
    path.write_text(SOURCE.replace('  - id: after','  - id: second_review\n    type: human\n  - id: after'))
    a=start(setup)['approval']; decide(client,'review-run',a,True)
    second=poll(client,'review-run',lambda r:(r.get('approval') or {}).get('step_id')=='second_review')['approval']
    assert decide(client,'review-run',a,True).status_code==409 and len(registry.calls)==1
    decide(client,'review-run',second,False); assert final(client,'review-run')['status']=='failed'

def test_expired_confirmation_is_failed_without_future_calls(setup):
    client,path,registry,_=setup; path.write_text(SOURCE.replace('    type: human','    type: human\n    approval_timeout_seconds: 1'))
    a=start(setup)['approval']; r=final(client,'review-run')
    assert r['status']=='failed' and r['steps'][1]['human_decision']['state']=='expired'
    assert len(registry.calls)==1 and decide(client,'review-run',a,True).status_code==409

@pytest.mark.parametrize('options',[{'interactive_human':'false'},{'interactive_human':1},{'interactive_human':None},
    {'interactive_human':True},{'interactive_human':True,'async':True,'auto_approve':True},
    {'auto_approve':'false'}, {'auto_approve':1}])
def test_invalid_mode_is_rejected_before_dependencies_or_history(setup,monkeypatch,options):
    client,path,registry,_=setup
    def forbidden(): pytest.fail('无效选项不得组装依赖')
    monkeypatch.setattr(c7,'_registry',forbidden)
    assert client.post('/api/workflows/review_lab/run',json=options).status_code==422
    assert not (path.parent.parent/'workflow_history.db').exists()

@pytest.mark.parametrize('approved',['false',0,None,{}])
def test_non_boolean_decision_cannot_approve(setup,approved):
    client,_,registry,_=setup; a=start(setup)['approval']
    assert decide(client,'review-run',a,approved).status_code==422
    assert len(registry.calls)==1; decide(client,'review-run',a,False)

def test_legacy_noninteractive_requests_still_require_callback_and_do_not_wait(setup):
    client,_,registry,_=setup
    r=client.post('/api/workflows/review_lab/run',json={}).json()['result']
    assert len(registry.calls)==1 and r['steps'][1]['human_decision'] is None

def test_pending_confirmation_recovered_as_interrupted_without_live_controller(setup,monkeypatch):
    client,_,registry,_=setup; a=start(setup)['approval']; original=RunHistory().get('review-run')
    # 复制真实等待的账本到新目录，模拟下次进程，不碰仍运行的原账本。
    import sqlite3
    root=Path(c7._templates_dir()).parent; target=root/'restart'; target.mkdir()
    with sqlite3.connect(root/'workflow_history.db') as src, sqlite3.connect(target/'workflow_history.db') as dst: src.backup(dst)
    monkeypatch.setattr('workflows.history.OWNER','new-process')
    store=RunHistory(target); assert store.recover_interrupted()==1
    recovered=store.get('review-run')
    assert recovered['status']=='interrupted' and recovered['steps'][1]['human_decision']['state']=='interrupted'
    assert recovered['steps'][1]['human_decision']['request_id']==a['request_id']
    assert recovered['steps'][0]==original['steps'][0] and len(registry.calls)==1

def test_actual_app_shutdown_wakes_pending_human_run_and_saves_interruption(setup,monkeypatch):
    from app.backend.server import create_app
    client,_,registry,started=setup
    monkeypatch.setenv('C8_SCHEDULER_ENABLED','0')
    with TestClient(create_app()) as app_client:
        live=start((app_client,setup[1],registry,started),'shutdown-run')
        assert live['approval']['state']=='waiting' and len(registry.calls)==1
    r=final(client,'shutdown-run')
    assert r['status']=='interrupted' and r['stop_reason']=='shutdown'
    assert r['steps'][1]['human_decision']['state']=='interrupted'
    assert r['steps'][2]['error']=='应用退出，本步骤未执行'
    assert r['steps'][0]['accept']=='passed' and len(registry.calls)==1
    assert decide(client,'shutdown-run',live['approval'],True).status_code==409
