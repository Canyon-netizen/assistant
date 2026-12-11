"""批准任务到生产模型协议的接线；固定软件响应不代表科研结论。"""
import io
import json
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import project_materials, project_papers, research_plans, research_projects
from app.backend import task_workflows
from app.backend import workflows_api as c7
from app.backend.tasks import TaskStore
from skills import router
from skills.registry import SkillRegistry
from workflows.history import RunHistory
from workflows.research_context import prepare

PID, PLAN = 'a'*32, 'b'*32
PAPER = 'fixture:generation/1'
RUN = '/api/workflows/context_probe/run'
REVIEW = dict(summary='此响应仅验证软件协议传递，无法据此判断任何真实论文或实验结论。',
    strengths=[dict(claim='提供了软件验证输入', evidence='仅本次输入', suggestion='须核对正文')],
    weaknesses=[dict(claim='没有真实实验数据', evidence='未收到实验数据', suggestion='补充原始证据')],
    questions=['实际正文在哪里？'], soundness=1, contribution=1, presentation=1, overall=1,
    confidence=1, recommendation='reject')


@pytest.fixture
def setup(tmp_path, monkeypatch, request):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path));monkeypatch.setenv('PAPERS_DB',str(tmp_path/'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG',str(tmp_path/'arxiv.json'));monkeypatch.setenv('C8_SCHEDULER_ENABLED','0')
    with sqlite3.connect(tmp_path/'papers.db') as con:
        con.execute('CREATE TABLE papers(id TEXT PRIMARY KEY,title TEXT,abstract TEXT,meta_json TEXT)')
        con.execute('INSERT INTO papers VALUES (?,?,?,?)',(PAPER,'Original title','Original abstract ${unchanged}','{}'))
    research_projects.ProjectStore().create(dict(request_id=PID,title='固定软件验证课题',objective='批准时目标：比较真实证据',stage='experiment'))
    project_papers.PaperShelfStore().change(PID,dict(request_id='c'*32,revision=1,action='add',paper_id=PAPER))
    material=project_materials.preview(PID,{'project_revision':2,'paper_ids':[PAPER]})
    plan=research_plans.PlanStore().create(PID,dict(request_id=PLAN,project_revision=2,mode='manual',
        literature=project_materials.selection(material),content={'rationale':'摘要不能作为实验结果','steps':[
            dict(title='核对固定材料',instructions='保留原始证据与缺项',output='材料核对清单',acceptance='能定位实际输入',workflow='manual')]}))
    plan=research_plans.PlanStore().approve(PID,PLAN,dict(revision=plan['revision'],project_revision=2,due_at=2000000000))
    tid=plan['task_ids'][0];frozen=task_workflows.context(tid)
    templates=tmp_path/'templates';templates.mkdir();template=templates/'context_probe.yaml'
    template.write_text('''name: context_probe
params:
  input:
    type: string
    default: 实际工作流参数
steps:
  - id: draft
    prompt: '模板要求：${input}'
  - id: review
    skill: paper_review
    params:
      action: generate
      text: '${input}'
      text_kind: abstract
      source_label: '参数决定的实际对象'
  - id: rule
    skill: citation_check
    params:
      text: 'https://arxiv.org/abs/1706.03762'
''')
    provider=getattr(request,'param','openai')
    cls=router.AnthropicClient if provider=='anthropic' else router.LLMClient
    llm=cls(base_url='http://protocol.test/v1',model='context-probe',api_key='software-probe')
    monkeypatch.setattr(router,'_CLIENT_FACTORY',lambda:llm)
    sent=[];entered=threading.Event();release=threading.Event();control={'block':False,'bad_review':False,'fail':False,'truncate':False}
    def protocol(req, **kwargs):
        body=json.loads(req.data);sent.append(body)
        if control['block'] and len(sent)==1:
            entered.set();assert release.wait(5)
        if control['fail']:raise OSError('软件协议故障')
        system=body.get('system') or body['messages'][0]['content']
        review='peer reviewer' in system
        text=('invalid review' if control['bad_review'] else json.dumps(REVIEW,ensure_ascii=False)) if review else '软件协议输出，不含任何科研结论。'
        if provider=='anthropic':
            payload={'content':[{'type':'text','text':text}],'stop_reason':'max_tokens' if control['truncate'] else 'end_turn'}
        else:
            payload={'choices':[{'message':{'content':text},'finish_reason':'length' if control['truncate'] else 'stop'}]}
        return io.BytesIO(json.dumps(payload).encode())
    monkeypatch.setattr(urllib.request,'urlopen',protocol)
    monkeypatch.setattr(c7,'_templates_dir',lambda:templates)
    monkeypatch.setattr(c7,'_registry',lambda:SkillRegistry.from_dir(str(Path(__file__).resolve().parents[2]/'skills')))
    monkeypatch.setattr(c7,'_llm',lambda:llm);monkeypatch.setattr(c7,'_hub',lambda:None)
    monkeypatch.setattr(c7,'_install_llm_client_hook',lambda:None);monkeypatch.setattr(c7,'_install_arxiv_rewrite_hook',lambda:None)
    for attr in ('_RUN_PROGRESS','_RUN_T0','_RUN_TASK_T0'):monkeypatch.setattr(c7,attr,{})
    monkeypatch.setattr(c7,'_RUN_ORDER',[])
    app=FastAPI();c7.register_workflow_routes(app)
    with TestClient(app) as client:
        try:yield client,tmp_path,tid,frozen,template,sent,control,entered,release
        finally:release.set()


def body(tid,rid='context-linked',**changes):
    return dict(task_id=tid,run_id=rid,params={},**{'async':True,'interactive_human':True},**changes)


def finish(client,rid='context-linked'):
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        run=client.get('/api/workflows/runs/'+rid).json()
        if run['status'] in ('ok','partial','failed','interrupted'):return run
        time.sleep(.01)
    pytest.fail('实际工作流未结束')


def user(req):
    return next(m['content'] for m in req['messages'] if m['role']=='user')


@pytest.mark.parametrize('setup',['openai','anthropic'],indirect=True)
def test_approved_snapshot_reaches_prompt_and_real_review_protocol_and_restart(setup):
    client,root,tid,frozen,template,sent,control,entered,release=setup
    control['block']=True
    response=client.post(RUN,json=body(tid));assert response.status_code==200,response.text
    assert response.json()['task_context']==frozen and entered.wait(3)
    live=client.get('/api/workflows/runs/context-linked').json()
    assert live['steps'][0]['research_context']['model_calls_attempted']==1 and live['steps'][0]['status']=='running'
    TaskStore().update(tid,{'title':'后改的任务名'})
    research_projects.ProjectStore().update(PID,dict(revision=3,objective='后改目标'))
    with sqlite3.connect(root/'papers.db') as con:con.execute('UPDATE papers SET abstract=?',('后改摘要',))
    release.set();run=finish(client)
    assert len(sent)==2 and run['task_context']==frozen
    background=prepare(frozen)
    for req in sent:
        assert user(req).startswith(background.text) and user(req).count(background.text)==1
        assert '后改' not in user(req) and 'Original abstract ${unchanged}' in user(req)
        assert '不能当作全文证据' in user(req) and '实际工作流参数' in user(req)
    assert (sent[0].get('system') or sent[0]['messages'][0]['content'])=='你是工作流执行器。'
    assert 'ONLY a JSON' in (sent[1].get('system') or sent[1]['messages'][0]['content'])
    assert '参数决定的实际对象' in user(sent[1])
    for step,count in zip(run['steps'],[1,1,0]):
        status=step['research_context'];assert status['model_calls_attempted']==count
        assert status['sha256']==background.digest and status['literature_sha256']==frozen['plan']['literature']['sha256']
        assert status['state']==('attempted' if count else 'not_used')
    assert Path(run['steps'][0]['output_path']).is_file()
    assert TaskStore().get(tid)['task_status']=='pending'
    c7._RUN_PROGRESS.clear();assert client.get('/api/workflows/runs/context-linked').json()['steps']==run['steps']
    template.unlink();TaskStore().delete(tid)
    replay=client.post(RUN,json=body(tid));assert replay.status_code==200 and replay.json()['replayed'] is True
    assert len(sent)==2 and RunHistory().list()['total']==1


def test_plain_workflow_and_standalone_review_do_not_inherit_task_background(setup):
    client,_,tid,frozen,_,sent,*_=setup
    assert client.post(RUN,json=body(tid)).status_code==200;finish(client)
    assert client.post(RUN,json={'run_id':'plain-run','params':{},'async':True}).status_code==200
    plain=finish(client,'plain-run')
    assert all('research_context' not in s for s in plain['steps'])
    assert all(PAPER not in user(req) and frozen['title'] not in user(req) for req in sent[2:])
    router.get_default_client().chat('普通 system','普通 user')
    assert user(sent[-1])=='普通 user'


def test_review_retry_reuses_one_snapshot_without_stacking_and_failed_schema_is_partial(setup):
    client,_,tid,frozen,_,sent,control,*_=setup;control['bad_review']=True
    assert client.post(RUN,json=body(tid)).status_code==200;run=finish(client)
    assert run['status'] in ('partial','failed') and len(sent)==3
    assert run['steps'][1]['status']=='failed' and run['steps'][1]['research_context']['model_calls_attempted']==2
    for req in sent:assert user(req).count(prepare(frozen).text)==1
    router.get_default_client().chat('普通 system','普通 user');assert user(sent[-1])=='普通 user'


@pytest.mark.parametrize('problem',['fail','truncate'])
def test_attempt_record_does_not_turn_failure_or_truncation_into_success(setup,problem):
    client,_,tid,_,_,sent,control,*_=setup;control[problem]=True
    assert client.post(RUN,json=body(tid)).status_code==200;run=finish(client)
    assert run['status'] in ('failed','partial')
    assert run['steps'][0]['research_context']['model_calls_attempted']==1
    assert run['steps'][0]['error'] if problem=='fail' else run['steps'][0]['warning']
    control[problem]=False;router.get_default_client().chat('普通 system','普通 user');assert user(sent[-1])=='普通 user'


def test_bad_or_oversize_source_rejects_before_execution_and_does_not_silently_drop(setup,monkeypatch):
    client,root,tid,_,_,sent,*_=setup
    import workflows.research_context as context
    with monkeypatch.context() as limits:
        limits.setattr(context, "MAX_CHARS", 80)
        response = client.post(RUN, json=body(tid))
    assert response.status_code == 503
    assert response.json()["detail"] == "科研任务生成背景超过 80 字符。未截断或丢弃材料"
    assert RunHistory().list()["total"] == 0 and sent == []

    with sqlite3.connect(root / "tasks.db") as conn:
        conn.execute("UPDATE task_plan_sources SET snapshot = ?", ("fixture-private-snapshot",))
    response = client.post(RUN, json=body(tid))
    assert response.status_code == 503
    assert response.json()["detail"] == "无法读取关联任务的来源或批准时方案。本次运行未开始。"
    assert RunHistory().list()["total"] == 0 and sent == []


def test_request_cannot_supply_its_own_generation_background(setup):
    client,_,tid,_,_,sent,*_=setup
    assert client.post(RUN,json=body(tid,task_context={'title':'伪造目标'})).status_code==422
    assert RunHistory().list()['total']==0 and sent==[]


def test_stop_during_model_call_keeps_attempt_and_does_not_start_later_review(setup):
    client,_,tid,_,_,sent,control,entered,release=setup;control['block']=True
    assert client.post(RUN,json=body(tid)).status_code==200 and entered.wait(3)
    assert client.post('/api/workflows/runs/context-linked/stop').json()['status']=='stop_requested'
    release.set();run=finish(client)
    assert run['status']=='interrupted' and len(sent)==1
    assert [s['research_context']['model_calls_attempted'] for s in run['steps']]==[1,0,0]
    router.get_default_client().chat('s','普通调用');assert user(sent[-1])=='普通调用'
