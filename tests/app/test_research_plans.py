"""从目标快照到实际任务、工作流与产物；不以模型或 mock 完成标记验收。"""
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import research_plans as plans, research_projects as projects, task_workflows
from app.backend.tasks import TaskStore
from app.backend.llm_runtime import LLMTarget
from app.backend.paper_tasks import TaskSourceError
from reading.idea_validator import HISTORY
from workflows.history import RunHistory
from workflows import run_workflow
from skills.registry import SkillRegistry

PID='a'*32; RID='b'*32; OTHER='c'*32
API='/api/research-projects/'+PID+'/plans'


def draft(n=2):
    return {'rationale':'先检查真实材料；结果未知，须按证据验收。','steps':[
        {'title':f'核对材料 {i+1}','instructions':f'读取第 {i+1} 组原始记录，比较同预算准确率。',
         'output':'材料核对报告，包含原始引用','acceptance':'报告能定位原始记录，缺项明确列出','workflow':'experiment_report'} for i in range(n)]}


@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path));monkeypatch.setenv('PAPERS_DB',str(tmp_path/'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG',str(tmp_path/'arxiv.json'));monkeypatch.setenv('C8_SCHEDULER_ENABLED','0')
    app=FastAPI();projects.register_research_project_routes(app);plans.register_research_plan_routes(app)
    projects.ProjectStore().create(dict(request_id=PID,title='跨语言基线',objective='固定预算比较准确率',stage='experiment'))
    with TestClient(app) as client:yield client,tmp_path


def manual(client,content=None,rid=RID):
    r=client.post(API,json={'request_id':rid,'project_revision':1,'mode':'manual','content':content or draft()})
    assert r.status_code==201,r.text
    return r.json()['plan']


def approval(plan):
    return {'revision':plan['revision'],'project_revision':plan['project_revision'],'due_at':2000000000}


def test_manual_approval_is_atomic_pending_receipt_and_immutable_source(setup):
    client,root=setup;p=manual(client);body=approval(p)
    assert TaskStore().list()==[] and p['state']=='draft' and p['project']['objective']=='固定预算比较准确率'
    approved=client.post(API+'/'+RID+'/approve',json=body)
    assert approved.status_code==200,approved.text
    p=approved.json()['plan'];assert p['state']=='approved' and len(p['tasks'])==2
    tasks=TaskStore().list();assert len(tasks)==2 and all(t['task_status']=='pending' for t in tasks)
    assert projects.ProjectStore().get(PID)['revision']==2
    assert len(projects.ProjectStore().get(PID)['tasks'])==2
    for i,t in enumerate(p['tasks'],1):
        source=t['task']['plan_context'];assert source['step_number']==i and source['plan_revision']==1
        assert source['project_revision']==1 and source['objective']=='固定预算比较准确率'
        assert source['step']['acceptance']=='报告能定位原始记录，缺项明确列出'
        assert task_workflows.context(t['task_id'])['plan']==source
        assert t['latest_run'] is None and t['run_count']==0
    projects.ProjectStore().update(PID,dict(revision=2,objective='新版目标'))
    TaskStore().update(tasks[0]['id'],{'title':'改名','status':'completed'})
    assert task_workflows.context(tasks[0]['id'])['plan']['objective']=='固定预算比较准确率'
    replay=client.post(API+'/'+RID+'/approve',json=body)
    assert replay.status_code==200 and replay.json()['plan']['task_ids']==p['task_ids'] and len(TaskStore().list(include_completed=True))==2
    assert client.post(API+'/'+RID+'/approve',json=dict(body,due_at=2000000001)).status_code==409
    assert client.patch(API+'/'+RID,json={'revision':2,'project_revision':3,'content':draft()}).status_code==409


def test_concurrent_confirmation_creates_one_batch_and_delete_never_recreates(setup):
    client,_=setup;p=manual(client);body=approval(p)
    def confirm(_):return plans.PlanStore().approve(PID,RID,body)
    with ThreadPoolExecutor(max_workers=3) as pool:results=list(pool.map(confirm,range(3)))
    assert all(p['task_ids']==results[0]['task_ids'] for p in results) and len(TaskStore().list())==2
    tid=results[0]['task_ids'][0];TaskStore().delete(tid)
    p=plans.PlanStore().approve(PID,RID,body)
    assert p['tasks'][0]['state']=='missing' and len(TaskStore().list())==1


def test_late_transaction_failure_rolls_back_both_databases_and_events(setup):
    client,root=setup;p=manual(client);TaskStore().list()
    with sqlite3.connect(root/'research_projects.db') as conn:
        conn.execute("CREATE TRIGGER reject_plan BEFORE UPDATE ON research_plans WHEN NEW.state='approved' BEGIN SELECT RAISE(FAIL,'readonly'); END")
    assert client.post(API+'/'+RID+'/approve',json=approval(p)).status_code==503
    with sqlite3.connect(root/'tasks.db') as conn:
        for table in ('research_tasks','task_events','task_plan_sources','task_create_requests'):
            assert conn.execute('SELECT count(*) FROM '+table).fetchone()[0]==0,table
    assert projects.ProjectStore().get(PID)['revision']==1 and projects.ProjectStore().get(PID)['tasks']==[]
    assert plans.PlanStore().get(PID,RID)['state']=='draft'


def test_existing_ordinary_request_cannot_be_silently_adopted_as_plan_task(setup):
    client,_=setup;p=manual(client,content=draft(1))
    ordinary=TaskStore().create(dict(title=p['body']['steps'][0]['title'],due_at=2000000000,
                                   request_id=plans.digest({'plan':RID,'step':1})[:32]))
    assert client.post(API+'/'+RID+'/approve',json=approval(p)).status_code==409
    assert TaskStore().get(ordinary['id'])['plan_status']=='none' and len(TaskStore().list())==1
    assert projects.ProjectStore().get(PID)['tasks']==[] and projects.ProjectStore().get(PID)['revision']==1
    assert plans.PlanStore().get(PID,RID)['state']=='draft'


def test_stale_target_requires_explicit_edit_and_archive_cannot_create_or_approve(setup):
    client,_=setup;p=manual(client)
    projects.ProjectStore().update(PID,dict(revision=1,objective='重新比较计算成本'))
    assert client.get(API+'/'+RID).json()['plan']['stale']
    assert client.post(API+'/'+RID+'/approve',json=approval(p)).status_code==409 and not TaskStore().list()
    saved=client.patch(API+'/'+RID,json={'revision':1,'project_revision':2,'content':draft(1)})
    assert saved.status_code==200,saved.text
    p=saved.json()['plan'];assert p['project']['objective']=='重新比较计算成本' and p['revision']==2
    assert client.patch(API+'/'+RID,json={'revision':1,'project_revision':2,'content':draft()}).status_code==409
    projects.ProjectStore().update(PID,dict(revision=2,status='archived'))
    assert client.post(API+'/'+RID+'/approve',json={'revision':2,'project_revision':3,'due_at':2000000000}).status_code==409
    assert client.post(API,json={'request_id':OTHER,'project_revision':3,'mode':'manual','content':draft()}).status_code==409


@pytest.mark.parametrize('bad',[{'steps':[]},{'steps':draft()['steps']*4},{'rationale':''},
                               {'steps':[dict(draft(1)['steps'][0],workflow='shell')]},
                               {'steps':draft(1)['steps']*2}, {'unknown':True}])
def test_invalid_plan_no_fake_default_or_tasks(setup,bad):
    client,_=setup;c=draft();c.update(bad)
    r=client.post(API,json={'request_id':RID,'project_revision':1,'mode':'manual','content':c})
    assert r.status_code==422 and client.get(API).json()['plans']==[] and not TaskStore().list()


def test_request_receipt_cross_project_and_data_root_isolation(setup,monkeypatch):
    client,root=setup;p=manual(client)
    assert manual(client)['id']==p['id'] and len(plans.PlanStore().list(PID))==1
    assert client.post(API,json={'request_id':RID,'project_revision':1,'mode':'manual','content':draft(1)}).status_code==409
    projects.ProjectStore().create(dict(request_id=OTHER,title='另一课题',objective='其他目标'))
    assert client.get('/api/research-projects/'+OTHER+'/plans/'+RID).status_code==404
    assert client.post('/api/research-projects/'+OTHER+'/plans',json={'request_id':RID,'project_revision':1,'mode':'manual','content':draft()}).status_code==409
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(root/'another-user'))
    assert client.get(API).status_code==404


@pytest.mark.parametrize('damage',['snapshot_missing','snapshot_bad','receipt_flag','plan_body'])
def test_corrupt_sources_fail_closed_and_original_bytes_are_preserved(setup,damage):
    client,root=setup;p=manual(client);p=plans.PlanStore().approve(PID,RID,approval(p));tid=p['task_ids'][0]
    if damage=='plan_body':
        with sqlite3.connect(root/'research_projects.db') as conn:conn.execute("UPDATE research_plans SET body='broken'")
        assert client.get(API).status_code==503
        with sqlite3.connect(root/'research_projects.db') as conn:assert conn.execute('SELECT body FROM research_plans').fetchone()[0]=='broken'
        return
    with sqlite3.connect(root/'tasks.db') as conn:
        if damage=='snapshot_missing':conn.execute('DELETE FROM task_plan_sources WHERE task_id=?',(tid,))
        if damage=='snapshot_bad':conn.execute("UPDATE task_plan_sources SET snapshot='broken' WHERE task_id=?",(tid,))
        if damage=='receipt_flag':conn.execute('UPDATE task_create_requests SET plan_expected=0 WHERE task_id=?',(tid,))
    assert TaskStore().get(tid)['plan_status']=='unavailable'
    with pytest.raises(TaskSourceError):task_workflows.context(tid)
    assert plans.PlanStore().get(PID,RID)['tasks'][0]['state']=='unavailable'
    assert client.get('/api/research-projects/'+PID).json()['project']['tasks'][0]['state']=='unavailable'


def test_rollback_journal_boundary_and_task_limit(setup,monkeypatch):
    client,root=setup;p=manual(client)
    monkeypatch.setattr(plans,'MAX_TASKS',1)
    assert client.post(API+'/'+RID+'/approve',json=approval(p)).status_code==422 and not TaskStore().list()
    monkeypatch.setattr(plans,'MAX_TASKS',50)
    with sqlite3.connect(root/'tasks.db') as conn:conn.execute('PRAGMA journal_mode=WAL')
    assert client.post(API+'/'+RID+'/approve',json=approval(p)).status_code==503 and not TaskStore().list()


def wait_plan(store,rid=RID):
    for _ in range(200):
        p=store.get(PID,rid)
        if p['state']!='generating':return p
        time.sleep(.01)
    raise AssertionError('真实生成线程未完成')


def install_client(monkeypatch,client):
    monkeypatch.setattr(LLMTarget,'build_client',lambda *a,**k:(client,''))


def test_live_worker_stop_discards_late_model_reply_and_allows_manual_edit(setup,monkeypatch):
    client,_=setup;entered=threading.Event();release=threading.Event()
    class Model:
        def chat_full(self,*a,**k):entered.set();assert release.wait(5);return {'text':json.dumps(draft())}
    install_client(monkeypatch,Model());store=plans.PlanStore()
    p=store.create(PID,dict(request_id=RID,project_revision=1,mode='model'));assert entered.wait(2)
    worker=plans._workers[store._key(PID)][1]
    try:
        p=store.get(PID,RID);assert p['state']=='generating' and worker.is_alive()
        stopped=store.edit(PID,RID,{'revision':p['revision']},stop=True);assert stopped['state']=='cancelled'
        saved=store.edit(PID,RID,{'revision':stopped['revision'],'project_revision':1,'content':draft(1)})
        assert saved['state']=='draft' and len(saved['body']['steps'])==1
        with pytest.raises(projects.ProjectConflict):store.create(PID,dict(request_id=OTHER,project_revision=1,mode='model'))
    finally:release.set();worker.join(3)
    assert store.get(PID,RID)['body']==draft(1) and not TaskStore().list()


@pytest.mark.parametrize('result',[{'text':'not-json'}, {'text':'{"rationale":"x","rationale":"y","steps":[]}'},
                                   {'text':'{}'}, {'text':json.dumps(draft()),'truncated':True}, {'text':''},
                                   {'error':'HTTP 401 @ token-secret-prompt'}])
def test_bad_model_replies_explicit_failure_no_default_success(setup,monkeypatch,result):
    class Model:
        def chat_full(self,*a,**k):return result
    install_client(monkeypatch,Model());store=plans.PlanStore()
    store.create(PID,dict(request_id=RID,project_revision=1,mode='model'))
    p=wait_plan(store);worker=plans._workers[store._key(PID)][1];worker.join(2)
    assert p['state']=='failed' and p['body'] is None and p['reason'] and 'token-secret-prompt' not in p['reason']
    assert not TaskStore().list()


def test_restart_dead_thread_recovery_does_not_claim_generated(setup):
    client,root=setup;manual(client)
    with sqlite3.connect(root/'research_projects.db') as conn:conn.execute("UPDATE research_plans SET state='generating',body=NULL")
    p=plans.PlanStore().get(PID,RID)
    assert p['state']=='interrupted' and p['body'] is None and not TaskStore().list()


def test_actual_openai_protocol_only_one_target_snapshot_and_fixed_retry(setup,monkeypatch):
    _, root = setup
    requests=[]
    raw=json.dumps({'choices':[{'message':{'content':json.dumps(draft())},'finish_reason':'stop'}]}).encode()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_POST(self):
            assert self.path == '/v1/chat/completions'
            requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    from app.backend.config import config
    with ExitStack() as cleanup:
        try:
            service=cleanup.enter_context(ThreadingHTTPServer(('127.0.0.1',0),Handler))
        except PermissionError:
            # 受限环境仍经过真实客户端的 HTTP 请求构造和响应解码。
            port=8080
            def exchange(request, *, timeout):
                assert request.get_method() == 'POST' and request.selector == '/v1/chat/completions'
                assert request.get_header('Authorization') == 'Bearer local-test-secret'
                requests.append(json.loads(request.data))
                return BytesIO(raw)
            monkeypatch.setattr('urllib.request.urlopen',exchange)
        else:
            port=service.server_port
            server_thread=threading.Thread(target=service.serve_forever,daemon=True)
            server_thread.start()
            cleanup.callback(server_thread.join,2)
            cleanup.callback(service.shutdown)
        monkeypatch.setattr(config,'llm',SimpleNamespace(provider='openai',llm_model='local-plan-probe',llm_base_url=f'http://127.0.0.1:{port}/v1',llm_api_key='local-test-secret'))
        title = projects.ProjectStore().get(PID)['title']
        projects.ProjectStore().create(dict(request_id=OTHER, title=title, objective='另一课题秘密'))
        with closing(sqlite3.connect(root / 'assistant_state.db')) as conn:
            report = dict(title=title, verdict='pivot', mode='llm', prior_art_count=0,
                          kill_test=dict(goal='不能进入提示词的验证目标'))
            HISTORY.save(conn, dict(report, validation_id='d' * 32))
            HISTORY.save(conn, dict(report, validation_id='e' * 32, project_id=OTHER))
        store=plans.PlanStore();body=dict(request_id=RID,project_revision=1,mode='model')
        store.create(PID,body);p=wait_plan(store);plans._workers[store._key(PID)][1].join(2)
        assert p['state']=='draft' and p['body']==draft() and p['origin']['model']=='local-plan-probe'
        assert store.create(PID,body)['id']==RID and len(requests)==1
        sent=requests[0];assert sent['model']=='local-plan-probe' and sent['max_tokens']==4096 and sent['thinking']['type']=='disabled'
        text=json.dumps(sent,ensure_ascii=False);assert '固定预算比较准确率' in text and '另一课题秘密' not in text
        assert 'workspace_evidence' not in text and 'intelligence_sources' not in p['origin']
        assert '不能进入提示词的验证目标' not in text
        assert 'local-test-secret' not in json.dumps(p) and not TaskStore().list()


def test_actual_skill_artifact_history_preserves_plan_acceptance_and_failure(setup):
    client,root=setup;p=manual(client,content=draft(1));p=plans.PlanStore().approve(PID,RID,approval(p));tid=p['task_ids'][0]
    source=root/'experiment';source.mkdir();(source/'baseline.md').write_text('原始测试材料：同预算准确率 0.62。')
    template=root/'report.yaml'
    template.write_text('name: plan_report\nsteps:\n  - id: report\n    skill: report_generator\n    params:\n      action: generate\n      root: '+json.dumps(str(source))+'\n      title: 行动计划验收材料\n    accept:\n      output_contains: 不应出现的验收词\n')
    context=task_workflows.context(tid)
    recorder=RunHistory().start('plan_report',str(template),'plan-real-run',task_context=context,task_request_hash='d'*64)
    registry=SkillRegistry.from_dir(str(Path(__file__).resolve().parents[2]/'skills'))
    result=run_workflow(str(template),registry=registry,recorder=recorder,run_id='plan-real-run')
    run=RunHistory().get('plan-real-run');step=run['steps'][0]
    assert step['output_path'] and Path(step['output_path']).is_file() and '0.62' in Path(step['output_path']).read_text()
    assert step['accept']=='failed' and run['status']=='partial'
    assert run['task_context']['plan']['step']['acceptance']==draft(1)['steps'][0]['acceptance']
    current=plans.PlanStore().get(PID,RID)
    assert current['tasks'][0]['latest_run']['run_id']=='plan-real-run' and current['tasks'][0]['task']['task_status']=='pending'
    assert current['state']=='approved' and projects.ProjectStore().get(PID)['status']=='active'
    normal=TaskStore().create({'title':'普通任务','due_at':2000000000})
    assert task_workflows.context(normal['id'])=={'id':normal['id'],'title':'普通任务','source':None}


def test_create_app_registers_real_plan_routes(setup):
    from app.backend.server import create_app
    paths={getattr(r,'path',None) for r in create_app().routes}
    assert '/api/research-projects/{project_id}/plans/{plan_id}/approve' in paths
