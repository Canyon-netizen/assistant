"""真实任务库、运行引擎、技能和账本的串联；不复刻受理或重试流程。"""
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import workflows_api as c7
from app.backend.proactive_api import register_proactive_routes
from app.backend import daily_papers
from app.backend.tasks import TaskStore
from skills.registry import SkillRegistry
from workflows import history

BASE='/api/proactive/task-reminders'
RUN='/api/workflows/task_probe/run'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    monkeypatch.setenv('PAPERS_DB',str(tmp_path/'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG',str(tmp_path/'arxiv_daily.json'))
    daily_papers.store_path().write_text(json.dumps({'status':'ok','papers':[{'id':'arxiv:1706.03762v7','title':'Attention Is All You Need','url':'https://arxiv.org/abs/1706.03762v7'}]}))
    task=TaskStore().create({'title':'核对原始论文链接','due_at':2000000000,'request_id':'a'*32,
        'source':{'kind':'paper_scan','scan_id':None,'paper_id':'arxiv:1706.03762v7'}})
    templates=tmp_path/'templates';templates.mkdir();template=templates/'task_probe.yaml'
    result_root=tmp_path/'recorded_sources';result_root.mkdir();(result_root/'source.md').write_text('https://arxiv.org/abs/1706.03762v7')
    template.write_text("name: task_probe\nparams:\n  text:\n    type: string\n    default: 'https://arxiv.org/abs/1706.03762v7'\n  result_root:\n    type: string\n    default: "+json.dumps(str(result_root))+"\nsteps:\n  - id: rule_check\n    skill: citation_check\n    params:\n      text: '${text}'\n    accept:\n      output_contains: stats\n  - id: report\n    skill: report_generator\n    params:\n      root: '${result_root}'\n      title: 'Attention Is All You Need 规则检查 ${text}'\n    accept:\n      output_contains: 'Attention Is All You Need'\n")
    monkeypatch.setattr(c7,'_templates_dir',lambda:templates)
    registry=SkillRegistry.from_dir(str(Path(__file__).resolve().parents[2]/'skills'))
    monkeypatch.setattr(c7,'_registry',lambda:registry)
    monkeypatch.setattr(c7,'_llm',lambda:None)
    monkeypatch.setattr(c7,'_hub',lambda:None)
    monkeypatch.setattr(c7,'_install_llm_client_hook',lambda:None)
    monkeypatch.setattr(c7,'_install_arxiv_rewrite_hook',lambda:None)
    for attr in ['_RUN_PROGRESS','_RUN_T0','_RUN_TASK_T0']:monkeypatch.setattr(c7,attr,{})
    monkeypatch.setattr(c7,'_RUN_ORDER',[])
    app=FastAPI();register_proactive_routes(app);c7.register_workflow_routes(app)
    with TestClient(app) as client:yield client,tmp_path,task,template


def body(task, **changes):
    return {'task_id':task['id'],'run_id':'task-linked-run','params':{},'async':True,'interactive_human':True,**changes}


def finish(client,rid='task-linked-run'):
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        result=client.get('/api/workflows/runs/'+rid).json()
        if result['status'] in history.TERMINAL:return result
        time.sleep(.01)
    pytest.fail('实际工作流未在测试时限内结束')


def start(client,task,**changes):
    response=client.post(RUN,json=body(task,**changes));assert response.status_code==200,response.text
    assert response.json()['status']=='accepted',response.text
    return response.json()


def test_actual_skill_artifact_link_and_restart_without_finishing_task(setup):
    client,path,task,_=setup;accepted=start(client,task);run=finish(client)
    assert run['status']=='ok' and run['acceptance']['passed']==2
    assert run.get('task_context')=={'id':task['id'],'title':task['title'],'source':task['source']}
    assert accepted['task_context']==run['task_context']
    artifact=run['steps'][1]['output_path'];assert Path(artifact).is_file()
    assert 'https://arxiv.org/abs/1706.03762v7' in client.get('/api/workflows/output',params={'path':artifact}).json()['content']
    assert client.get('/api/workflows/output/download',params={'path':artifact}).status_code==200
    c7._RUN_PROGRESS.clear()
    assert client.get('/api/workflows/runs/task-linked-run').json()['task_context']==run['task_context']
    linked=client.get(BASE+'/'+task['id']+'/runs').json()
    assert linked['total']==1 and linked['runs'][0]['run_id']==run['run_id'] and linked['next_offset'] is None
    assert client.get(BASE+'/'+task['id']).json()['task']['task_status']=='pending'
    assert not (path/'papers.db').exists()
    assert client.get('/api/proactive/paper-alerts').json()['alerts'][0]['reading']['is_read'] is False


def test_idempotent_replay_survives_template_and_task_removal(setup):
    client,path,task,template=setup;start(client,task);original=finish(client);template.unlink();client.delete(BASE+'/'+task['id']);c7._RUN_PROGRESS.clear()
    replay=start(client,task)
    assert replay['replayed'] is True and replay['run_id']==original['run_id']
    assert history.RunHistory().list()['total']==1
    assert history.RunHistory().get(original['run_id'])['task_context']['source']==task['source']
    assert client.get(BASE+'/'+task['id']+'/runs').status_code==404


@pytest.mark.parametrize('change',[{'params':{'text':'another'}},{'capture_values':True},{'task_id':'f'*32}])
def test_same_run_id_different_request_does_not_reexecute(setup,change):
    client,_,task,_=setup;start(client,task);finish(client)
    assert client.post(RUN,json=body(task,**change)).status_code==409
    assert history.RunHistory().list()['total']==1


def test_two_clients_receive_one_pending_run_and_one_execution(setup,monkeypatch):
    client,path,task,template=setup;template.write_text('name: task_probe\nsteps:\n  - id: wait\n    prompt: user text\n')
    entered,release=threading.Event(),threading.Event()
    class LLM:
        calls=0
        def chat(self,*args,**kwargs):
            self.calls+=1;entered.set();assert release.wait(4);return '实际测试输出'
    llm=LLM();monkeypatch.setattr(c7,'_llm',lambda:llm)
    gate=threading.Barrier(2)
    def send(_):gate.wait(2);return client.post(RUN,json=body(task))
    try:
        with ThreadPoolExecutor(2) as pool:responses=list(pool.map(send,range(2)))
        assert entered.wait(2)
        assert all(r.status_code==200 and r.json()['status']=='accepted' for r in responses)
        assert sum(r.json().get('replayed',False) for r in responses)==1
        assert llm.calls==1 and client.get(BASE+'/'+task['id']+'/runs').json()['runs'][0]['status']=='running'
    finally:release.set()
    finish(client)
    with sqlite3.connect(path/'workflow_history.db') as con:
        assert con.execute('SELECT COUNT(*) FROM workflow_runs').fetchone()[0]==1
        assert con.execute('SELECT COUNT(*) FROM workflow_task_links').fetchone()[0]==1


def test_link_registration_failure_rolls_back_and_never_calls_engine(setup,monkeypatch):
    client,path,task,_=setup;history.RunHistory().list()
    with sqlite3.connect(path/'workflow_history.db') as con:
        con.execute("CREATE TRIGGER deny_link BEFORE INSERT ON workflow_task_links BEGIN SELECT RAISE(ABORT,'link storage unavailable'); END")
    monkeypatch.setattr(c7,'_engine',lambda:lambda *a,**kw:pytest.fail('登记失败不能执行'))
    response=client.post(RUN,json=body(task));assert response.status_code==503,response.text
    with sqlite3.connect(path/'workflow_history.db') as con:
        assert con.execute('SELECT COUNT(*) FROM workflow_runs').fetchone()[0]==0
        assert con.execute('SELECT COUNT(*) FROM workflow_task_links').fetchone()[0]==0
    assert TaskStore().get(task['id'])['task_status']=='pending'


def test_model_unavailable_keeps_real_skill_artifact_and_partial_state(setup):
    client,_,task,template=setup
    template.write_text(template.read_text()+"  - id: analysis\n    prompt: '${steps.rule_check.result}'\n    depends_on: [rule_check]\n    on_error: skip\n")
    start(client,task);result=finish(client)
    assert result['status']=='partial' and result['steps'][0]['status']=='ok' and result['steps'][-1]['status']=='skipped'
    assert Path(result['steps'][1]['output_path']).is_file() and result['steps'][-1]['error']
    assert client.get(BASE+'/'+task['id']+'/runs').json()['runs'][0]['status']=='partial'
    assert TaskStore().get(task['id'])['task_status']=='pending'


@pytest.mark.parametrize('damage',['payload','identity','source_shape','missing_run','missing_link'])
def test_damaged_link_never_turns_into_empty_or_unrelated_history(setup,damage):
    client,path,task,_=setup;start(client,task);finish(client);c7._RUN_PROGRESS.clear()
    with sqlite3.connect(path/'workflow_history.db') as con:
        if damage=='payload':con.execute("UPDATE workflow_runs SET payload='{broken'")
        elif damage=='missing_run':con.execute('DELETE FROM workflow_runs')
        elif damage=='missing_link':con.execute('DELETE FROM workflow_task_links')
        else:
            payload=json.loads(con.execute('SELECT payload FROM workflow_runs').fetchone()[0])
            if damage=='source_shape':payload['task_context']['source']={}
            else:payload['task_context']['id']='f'*32
            con.execute('UPDATE workflow_runs SET payload=?',(json.dumps(payload),))
    assert client.get(BASE+'/'+task['id']+'/runs').status_code==503
    assert TaskStore().get(task['id'])['source']==task['source']
    assert client.post(RUN,json=body(task)).status_code==503


@pytest.mark.parametrize('change',[{'task_id':True},{'run_id':None},{'async':False},{'interactive_human':False},{'auto_approve':True},{'task_context':{'id':'forged'}}])
def test_untrusted_or_unsafe_linked_admission_rejected_before_execution(setup,change):
    client,_,task,_=setup
    assert client.post(RUN,json=body(task,**change)).status_code==422
    assert history.RunHistory().list()['total']==0


def test_task_edit_keeps_admission_snapshot_and_paging_separates_tasks(setup):
    client,_,task,_=setup;start(client,task);finish(client)
    TaskStore().update(task['id'],{'title':'后来更改任务'})
    start(client,task,run_id='second');finish(client,'second')
    first=client.get(BASE+'/'+task['id']+'/runs?limit=1').json()
    second=client.get(BASE+'/'+task['id']+'/runs?limit=1&offset=1').json()
    assert first['runs'][0]['task_context']['title']=='后来更改任务' and first['next_offset']==1
    assert second['runs'][0]['task_context']['title']==task['title'] and second['next_offset'] is None
    other=TaskStore().create({'title':'独立任务','due_at':2000000000})
    assert client.get(BASE+'/'+other['id']+'/runs').json()['total']==0
    assert client.get(BASE+'/'+task['id']+'/runs?limit=0').status_code==422


def test_restart_interruption_and_stop_keep_binding(setup,monkeypatch):
    client,_,task,template=setup
    context={'id':task['id'],'title':task['title'],'source':task['source']}
    record=history.RunHistory().start('task_probe',str(template),'abandoned',task_context=context,task_request_hash='a'*64)
    record.begin();monkeypatch.setattr(history,'OWNER','next-owner');assert history.RunHistory().recover_interrupted()==1
    saved=client.get(BASE+'/'+task['id']+'/runs').json()['runs'][0]
    assert saved['status']=='interrupted' and saved['task_context']==context
    assert client.post('/api/workflows/runs/abandoned/stop').json()['status']=='already_finished'


@pytest.mark.parametrize('decision',['approve','reject','stop'])
def test_linked_human_decision_preserves_actual_report_and_task_source(setup,decision):
    client,_,task,template=setup
    template.write_text(template.read_text()+"  - id: review\n    type: human\n    prompt: '核对已经生成的报告再继续'\n    params:\n      report: '${steps.report.result.markdown}'\n    on_error: skip\n  - id: after\n    skill: citation_check\n    params:\n      text: '${text}'\n")
    start(client,task)
    try:
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            live=client.get('/api/workflows/runs/task-linked-run').json()
            if live.get('approval'):break
            time.sleep(.01)
        else:pytest.fail('没有读到实际人工确认请求')
        assert live['task_context']['source']==task['source']
        assert live['steps'][-1]['status']=='pending' and Path(live['steps'][1]['output_path']).is_file()
        assert client.get(BASE+'/'+task['id']+'/runs').json()['runs'][0]['status']=='running'
        approval=live['approval']
        choice={'step_id':approval['step_id'],'request_id':approval['request_id'],'approved':decision=='approve'}
        assert client.post('/api/workflows/runs/task-linked-run/approval',json={**choice,'request_id':'old'}).status_code==409
        if decision=='stop':
            assert client.post('/api/workflows/runs/task-linked-run/stop').json()['status']=='stop_requested'
        else:
            assert client.post('/api/workflows/runs/task-linked-run/approval',json=choice).json()['status']=='decision_received'
        result=finish(client)
        assert result['status']=={'approve':'ok','reject':'failed','stop':'interrupted'}[decision]
        assert result['steps'][-1]['status']==('ok' if decision=='approve' else 'skipped')
        assert result['steps'][2]['human_decision']['state']=={'approve':'approved','reject':'rejected','stop':'stopped'}[decision]
        assert Path(result['steps'][1]['output_path']).is_file()
        c7._RUN_PROGRESS.clear()
        assert client.get(BASE+'/'+task['id']+'/runs').json()['runs'][0]['task_context']==result['task_context']
        assert TaskStore().get(task['id'])['task_status']=='pending'
    finally:
        client.post('/api/workflows/runs/task-linked-run/stop')
        finish(client)
