"""批准科研方案任务到生产客户端协议与账本；响应只作软件验证。"""
import io
import json
import time
import urllib.request
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import research_projects, research_plans, task_workflows, project_papers, project_materials
from app.backend import workflows_api as c7
from app.backend.tasks import TaskStore
from skills.router import LLMClient, AnthropicClient
from workflows.research_context import prepare
from workflows.history import RunHistory

PID, PLAN = 'a'*32,'b'*32
RUN='/api/workflows/research_proposal/run'
PROPOSALS=[dict(id='transport_a',title='软件协议方案甲',content='未验证的模型建议甲'),
           dict(id='transport_b',title='软件协议方案乙',content='未验证的模型建议乙')]


@pytest.fixture
def setup(tmp_path,monkeypatch,request):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    monkeypatch.setenv('PAPERS_DB',str(tmp_path/'papers.db'))
    with sqlite3.connect(tmp_path/'papers.db') as con:
        con.execute('CREATE TABLE papers(id TEXT PRIMARY KEY,title TEXT,abstract TEXT,meta_json TEXT)')
        con.execute('INSERT INTO papers VALUES (?,?,?,?)',('fixture:proposal/1','Original proposal paper',
            'Original abstract ${keep_original}; no fulltext or experiment evidence.','{}'))
    research_projects.ProjectStore().create(dict(request_id=PID,title='软件方案课题',objective='批准时目标',stage='experiment'))
    project_papers.PaperShelfStore().change(PID,dict(request_id='c'*32,revision=1,action='add',paper_id='fixture:proposal/1'))
    material=project_materials.preview(PID,{'project_revision':2,'paper_ids':['fixture:proposal/1']})
    plan=research_plans.PlanStore().create(PID,dict(request_id=PLAN,project_revision=2,mode='manual',
        literature=project_materials.selection(material),content={
        'rationale':'先生成候选，再读真实证据','steps':[dict(title='科研方案与质疑',instructions='明确问题、数据与基线',
        output='候选及质疑报告',acceptance='人工核对原始证据，不按模型均分验收',workflow='research_proposal')]}))
    plan=research_plans.PlanStore().approve(PID,PLAN,dict(revision=plan['revision'],project_revision=2,due_at=2000000000))
    tid=plan['task_ids'][0]
    provider=getattr(request,'param','openai')
    llm=(AnthropicClient if provider=='anthropic' else LLMClient)(base_url='http://software.test/v1',model='proposal-protocol',api_key='software-probe')
    sent=[];control={'bad':False,'truncate':False}
    def protocol(req,**kwargs):
        value=json.loads(req.data);sent.append(value)
        system=value.get('system') or value['messages'][0]['content']
        text=json.dumps(PROPOSALS if '设计师' in system else dict(score=4,confidence=.2,rationale='实际方案已传递；仍需实验验证'),ensure_ascii=False)
        if control['bad'] and len(sent)>1:text='{"confidence":0.2,"rationale":"没有实际评分"}'
        if provider=='anthropic':payload={'content':[{'type':'text','text':text}],'stop_reason':'max_tokens' if control['truncate'] else 'end_turn'}
        else:payload={'choices':[{'message':{'content':text},'finish_reason':'length' if control['truncate'] else 'stop'}]}
        return io.BytesIO(json.dumps(payload).encode())
    monkeypatch.setattr(urllib.request,'urlopen',protocol)
    monkeypatch.setattr(c7,'_llm',lambda:llm);monkeypatch.setattr(c7,'_hub',lambda:None)
    monkeypatch.setattr(c7,'_install_llm_client_hook',lambda:None);monkeypatch.setattr(c7,'_install_arxiv_rewrite_hook',lambda:None)
    for attr in ('_RUN_PROGRESS','_RUN_T0','_RUN_TASK_T0'):monkeypatch.setattr(c7,attr,{})
    monkeypatch.setattr(c7,'_RUN_ORDER',[])
    app=FastAPI();c7.register_workflow_routes(app)
    with TestClient(app) as client:yield client,tmp_path,tid,sent,control


def finish(client,rid):
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        run=client.get('/api/workflows/runs/'+rid).json()
        if run['status'] in ('ok','partial','failed','interrupted'):return run
        time.sleep(.01)
    pytest.fail('真实引擎未结束')


@pytest.mark.parametrize('setup',['openai','anthropic'],indirect=True)
def test_task_selected_template_actual_protocol_and_restart(setup):
    client,root,tid,sent,control=setup
    listing=client.get('/api/workflows').json();assert 'research_proposal' in str(listing)
    frozen=task_workflows.context(tid);bg=prepare(frozen)
    body=dict(task_id=tid,run_id='proposal-linked',params={'question':'实际问题与资源约束'},capture_values=True,**{'async':True,'interactive_human':True})
    response=client.post(RUN,json=body);assert response.status_code==200,response.text
    run=finish(client,'proposal-linked');assert run['status']=='ok' and len(sent)==7
    assert [s['research_context']['model_calls_attempted'] for s in run['steps']]==[1,6]
    for req in sent:
        user=next(m['content'] for m in req['messages'] if m['role']=='user')
        assert user.startswith(bg.text) and user.count(bg.text)==1 and '实际问题与资源约束' in user
        assert '模型均分验收' in user and '批准时目标' in user
        assert 'Original abstract ${keep_original}' in user and 'Original proposal paper' in user
        assert '不能当作全文证据' in user and '"label":"L1"' in user
    assert run['task_context']==frozen and TaskStore().get(tid)['task_status']=='pending'
    for step in run['steps']:
        assert Path(step['output_path']).is_file() and '同一个模型' in Path(step['output_path']).read_text()
    result=run['steps'][1]['values']['output']['value']
    assert result['feedback'][0]['proposal_id']=='transport_a'
    assert result['feedback'][3]['proposal_id']=='transport_b'
    c7._RUN_PROGRESS.clear();restored=client.get('/api/workflows/runs/proposal-linked').json()
    assert restored['steps']==run['steps'] and restored['task_context']==frozen
    assert RunHistory().list()['total']==1
    replay=client.post(RUN,json=body);assert replay.status_code==200 and replay.json()['replayed']
    assert len(sent)==7


def test_missing_question_not_admitted_or_generated(setup):
    client,_,tid,sent,_=setup
    r=client.post(RUN,json={'task_id':tid,'run_id':'missing-question','params':{},'async':True,'interactive_human':True})
    assert r.status_code==422 and sent==[] and RunHistory().list()['total']==0
    assert 'question' in r.text and '必填' in r.text


def test_production_degraded_factory_marks_zero_attempts(setup,monkeypatch):
    client,_,tid,sent,_=setup
    monkeypatch.setattr(c7,'_llm',lambda:c7._DegradableLLM('未配置可用模型'))
    r=client.post(RUN,json={'task_id':tid,'run_id':'known-degraded','params':{'question':'完整研究问题'},'async':True,'interactive_human':True})
    assert r.status_code==200,r.text
    run=finish(client,'known-degraded')
    assert run['status']=='failed' and '未配置可用模型' in run['steps'][0]['error']
    assert [s['research_context']['model_calls_attempted'] for s in run['steps']]==[0,0] and sent==[]


def test_invalid_review_fails_keeps_design_and_blocks_feedback_artifact(setup):
    client,_,tid,sent,control=setup;control['bad']=True
    assert client.post(RUN,json={'task_id':tid,'run_id':'invalid-score','params':{'question':'真实问题'},'capture_values':True,'async':True,'interactive_human':True}).status_code==200
    run=finish(client,'invalid-score')
    assert run['status']=='failed' and len(sent)==2
    assert '已解析 0/6 条' in run['steps'][1]['error'] and run['steps'][1]['values']['output']['state']=='not_returned'
    assert Path(run['steps'][0]['output_path']).is_file() and not run['steps'][1]['output_path']
    assert TaskStore().get(tid)['task_status']=='pending'


@pytest.mark.parametrize('setup',['openai','anthropic'],indirect=True)
def test_real_provider_length_signal_is_failure_not_complete_proposal(setup):
    client,_,tid,sent,control=setup;control['truncate']=True
    r=client.post(RUN,json={'task_id':tid,'run_id':'truncated-proposal','params':{'question':'真实问题'},'async':True,'interactive_human':True})
    assert r.status_code==200,r.text
    run=finish(client,'truncated-proposal')
    assert run['status']=='failed' and len(sent)==1 and '截断' in run['steps'][0]['error']
    assert run['steps'][1]['status']=='skipped' and run['steps'][1]['research_context']['model_calls_attempted']==0
