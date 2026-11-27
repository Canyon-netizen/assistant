"""实际材料、生产模型协议和不可变来源；合成记录只验软件行为。"""
import io
import json
import sqlite3
import time
import urllib.request
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, session, project_chat, project_materials as materials
from app.backend import research_projects as projects, research_plans as plans, project_papers as papers, task_workflows
from app.backend.llm_runtime import LLMTarget
from app.backend.tasks import TaskStore
from app.backend.paper_tasks import TaskSourceError
from skills.router import LLMClient

PID, OTHER, SID, RID = 'a'*32, 'b'*32, 'c'*32, 'd'*32
PAPER = 'fixture:paper/1'
API = '/api/research-projects/'+PID


def content():
    return {'rationale':'L1 仅作摘要背景；正文与实验结论须另行核对。','steps':[
        {'title':'核对 L1 原始材料','instructions':'按实际论文 ID 查看正文并记录缺项。',
         'output':'材料核对清单','acceptance':'可定位原材料，缺失明确列出','workflow':'manual'}]}


@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path));monkeypatch.setenv('PAPERS_DB',str(tmp_path/'papers.db'))
    monkeypatch.setenv('C8_SCHEDULER_ENABLED','0');monkeypatch.setenv('ARXIV_DAILY_CONFIG',str(tmp_path/'arxiv.json'))
    with sqlite3.connect(tmp_path/'papers.db') as conn:
        conn.execute('CREATE TABLE papers(id TEXT PRIMARY KEY,title TEXT,abstract TEXT,meta_json TEXT)')
        conn.execute('INSERT INTO papers VALUES (?,?,?,?)',(PAPER,'Actual abstract fixture','Original abstract for software verification.',json.dumps({'title_zh':'软件验证文献','abstract_zh':'不得冒充原摘要的译文'})))
        conn.execute('INSERT INTO papers VALUES (?,?,?,?)',('fixture:paper/2','No abstract fixture',None,'{}'))
    for pid in (PID,OTHER):
        projects.ProjectStore().create({'request_id':pid,'title':'软件验证课题','objective':'核对固定材料的传递','stage':'literature'})
    store=papers.PaperShelfStore()
    for key,rid,rev in ((PAPER,'1'*32,1),('fixture:paper/2','2'*32,2)):
        store.change(PID,{'request_id':rid,'revision':rev,'action':'add','paper_id':key})
    store.change(PID,{'request_id':'3'*32,'revision':3,'action':'edit','paper_id':PAPER,'note':'仅为用户相关性备注，不是实验结论','reading_status':'read'})
    sessions=session.SessionStore(tmp_path/'sessions');monkeypatch.setattr(session,'_store',sessions)
    monkeypatch.setattr(chat,'retrieve_sources_detailed',lambda *a,**k:([],{'state':chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat,'build_skill_catalog_prompt',lambda:'')
    llm=LLMClient(base_url='http://protocol.test/v1',model='materials-probe',api_key='')
    monkeypatch.setattr(chat,'build_llm_client',lambda:(llm,''))
    monkeypatch.setattr(LLMTarget,'build_client',lambda self,**kwargs:(llm,''))
    sent=[]
    def protocol(request,**kwargs):
        body=json.loads(request.data);sent.append(body)
        if body.get('stream'):
            return io.BytesIO(b'data: {"choices":[{"delta":{"content":"software response"}}]}\n\ndata: [DONE]\n\n')
        is_plan='只输出 JSON' in body['messages'][0]['content']
        return io.BytesIO(json.dumps({'choices':[{'message':{'content':json.dumps(content(),ensure_ascii=False) if is_plan else 'software response'},'finish_reason':'stop'}]}).encode())
    monkeypatch.setattr(urllib.request,'urlopen',protocol)
    app=FastAPI();projects.register_research_project_routes(app);papers.register_project_paper_routes(app)
    plans.register_research_plan_routes(app);session.register_session_routes(app);chat.register_chat_routes(app)
    with TestClient(app) as client:yield client,tmp_path,sessions,sent
    # 只等待本 fixture 创建的真实计划线程，不保留后台工作。
    worker=plans._workers.get((str((tmp_path/'research_projects.db').resolve()),PID))
    if worker:worker[1].join(2)


def preview(client, ids=None):
    r=client.post(API+'/papers/context/preview',json={'project_revision':4,'paper_ids':ids or [PAPER]})
    assert r.status_code==200,r.text
    return r.json()['material']


def start(client,material=None,sid=SID):
    body={'project_id':PID,'request_id':sid}
    if material:body['literature']=materials.selection(material)
    return client.post('/api/chat/sessions',json=body)


def plan(client,material,mode='manual'):
    body={'request_id':RID,'project_revision':4,'mode':mode,'literature':materials.selection(material)}
    if mode=='manual':body['content']=content()
    return client.post(API+'/plans',json=body)


def test_preview_uses_actual_original_abstract_saved_note_and_order_without_generation(setup):
    client,root,_,sent=setup;m=preview(client,['fixture:paper/2',PAPER]);p=m['packet']
    assert p['papers'][0]['label']=='L1' and p['papers'][0]['abstract']==''
    assert p['papers'][1]['label']=='L2' and p['papers'][1]['paper_id']==PAPER
    assert p['papers'][1]['abstract']=='Original abstract for software verification.'
    assert p['papers'][1]['note']=='仅为用户相关性备注，不是实验结论' and p['papers'][1]['reading_status']=='read'
    assert '不得冒充原摘要的译文' not in json.dumps(m,ensure_ascii=False)
    assert materials.validate(m,PID)==m and sent==[]
    assert list((root/'sessions').glob('*.json'))==[] and plans.PlanStore().list(PID)==[]
    assert projects.ProjectStore().get(PID)['revision']==4


@pytest.mark.parametrize('ids',[[],[PAPER,PAPER],['unknown'],[True],['x']*6,[PAPER+'\n']])
def test_invalid_selection_never_creates_or_sends(setup,ids):
    client,_,_,sent=setup
    r=client.post(API+'/papers/context/preview',json={'project_revision':4,'paper_ids':ids})
    assert r.status_code in (409,422) and sent==[] and plans.PlanStore().list(PID)==[]


def test_preview_scope_cas_archive_remove_and_missing_library_are_explicit(setup):
    client,root,_,sent=setup
    assert client.post(API+'/papers/context/preview',json={'project_revision':3,'paper_ids':[PAPER]}).status_code==409
    assert client.post('/api/research-projects/'+OTHER+'/papers/context/preview',json={'project_revision':1,'paper_ids':[PAPER]}).status_code==409
    with sqlite3.connect(root/'research_projects.db') as c:c.execute("UPDATE project_papers SET state='removed' WHERE paper_id=?",(PAPER,))
    assert client.post(API+'/papers/context/preview',json={'project_revision':4,'paper_ids':[PAPER]}).status_code==409
    with sqlite3.connect(root/'research_projects.db') as c:c.execute("UPDATE project_papers SET state='active'")
    projects.ProjectStore().update(PID,{'revision':4,'status':'archived'})
    assert client.post(API+'/papers/context/preview',json={'project_revision':5,'paper_ids':[PAPER]}).status_code==409
    projects.ProjectStore().update(PID,{'revision':5,'status':'active'})
    (root/'papers.db').unlink()
    assert client.post(API+'/papers/context/preview',json={'project_revision':6,'paper_ids':[PAPER]}).status_code==503
    assert not (root/'papers.db').exists() and sent==[]


def test_abstract_truncation_is_marked_and_total_capacity_is_not_silent(setup,monkeypatch):
    client,root,_,_=setup
    with sqlite3.connect(root/'papers.db') as c:c.execute('UPDATE papers SET abstract=? WHERE id=?',('A'*1700,PAPER))
    m=preview(client);p=m['packet']['papers'][0]
    assert p['abstract']=='A'*1500 and p['abstract_truncated'] is True
    monkeypatch.setattr(materials,'MAX_CHARS',100)
    r=client.post(API+'/papers/context/preview',json={'project_revision':4,'paper_ids':[PAPER]})
    assert r.status_code==422 and '没有删减' in r.text


def test_content_change_after_preview_is_rejected_before_session_plan_or_model(setup):
    client,root,sessions,sent=setup;m=preview(client)
    with sqlite3.connect(root/'papers.db') as c:c.execute('UPDATE papers SET abstract=? WHERE id=?',('NEW abstract',PAPER))
    assert start(client,m).status_code==409 and sessions.load(SID) is None
    assert plan(client,m,'model').status_code==409 and plans.PlanStore().list(PID)==[] and sent==[]


@pytest.mark.parametrize('path',['/chat','/api/chat/stream'])
def test_actual_chat_protocol_and_saved_status_use_fixed_material_not_other_project_or_current_note(setup,path):
    client,root,sessions,sent=setup;m=preview(client);assert start(client,m).status_code==200
    with sqlite3.connect(root/'papers.db') as c:c.execute('UPDATE papers SET abstract=? WHERE id=?',('CHANGED abstract',PAPER))
    papers.PaperShelfStore().change(PID,{'request_id':'4'*32,'revision':4,'action':'edit','paper_id':PAPER,'note':'NEW note must not replace snapshot','reading_status':'unread'})
    r=client.post(path,json={'session_id':SID,'message':'根据所选背景建议下一步核对','thinking':'off','web_search':False})
    assert r.status_code==200 and len(sent)==1
    prompt='\n'.join(x['content'] for x in sent[-1]['messages'])
    assert m['packet']['papers'][0]['abstract'] in prompt and m['packet']['papers'][0]['note'] in prompt
    assert 'CHANGED abstract' not in prompt and 'NEW note' not in prompt and '摘要不等于已核对的正文' in prompt
    saved=session.SessionStore(root/'sessions').load(SID)
    assert saved['research_project']['literature']==m
    status=saved['messages'][-1]['research_project']['literature']
    assert status['sha256']==m['sha256'] and status['paper_ids']==[PAPER] and status['state']=='snapshot'
    assert saved['messages'][-1].get('sources',[])==[]
    plain=sessions.create(session_id='e'*32)
    client.post('/chat',json={'session_id':plain['id'],'message':'普通问题'})
    assert PAPER not in '\n'.join(x['content'] for x in sent[-1]['messages'])


def test_session_receipt_replays_exact_selection_after_archival_and_source_disappears(setup):
    client,root,sessions,_=setup;m=preview(client);r=start(client,m);assert r.status_code==200
    projects.ProjectStore().update(PID,{'revision':4,'status':'archived'});(root/'papers.db').unlink()
    assert start(client,m).json()['session']==r.json()['session']
    assert start(client).status_code==409
    changed=materials.selection(m);changed['sha256']='f'*64
    assert client.post('/api/chat/sessions',json={'project_id':PID,'request_id':SID,'literature':changed}).status_code==409
    text,status=project_chat.project_context(sessions.load(SID))
    assert text=='' and status['state']=='archived'


def test_manual_plan_edit_approval_task_context_and_real_run_keep_same_snapshot(setup):
    client,root,_,sent=setup;m=preview(client);r=plan(client,m);assert r.status_code==201,r.text
    p=r.json()['plan'];assert 'literature' in p['project'];assert p['project']['literature']==m and sent==[]
    edited=client.patch(API+'/plans/'+RID,json={'revision':p['revision'],'project_revision':4,'content':content()})
    assert edited.status_code==200; p=edited.json()['plan'];assert p['project']['literature']==m
    with sqlite3.connect(root/'papers.db') as c:c.execute('UPDATE papers SET abstract=? WHERE id=?',('Later library contents',PAPER))
    approved=client.post(API+'/plans/'+RID+'/approve',json={'revision':p['revision'],'project_revision':4,'due_at':2000000000})
    assert approved.status_code==200,approved.text
    p=approved.json()['plan'];tid=p['task_ids'][0];source=TaskStore().get(tid)['plan_context']
    assert source['schema']==2 and source['literature']==m and task_workflows.context(tid)['plan']==source
    from workflows.history import RunHistory
    from workflows import run_workflow
    from skills.registry import SkillRegistry
    data=root/'input';data.mkdir();(data/'notes.md').write_text('Software fixture; no scientific conclusion.')
    template=root/'report.yaml';template.write_text('name: material_report\nsteps:\n  - id: report\n    skill: report_generator\n    params:\n      action: generate\n      root: '+json.dumps(str(data))+'\n      title: 材料传递软件验收\n')
    history=RunHistory();recorder=history.start('material_report',str(template),'material-real-run',task_context=task_workflows.context(tid),task_request_hash='f'*64)
    result=run_workflow(str(template),registry=SkillRegistry.from_dir(str(Path(__file__).resolve().parents[2]/'skills')),recorder=recorder,run_id='material-real-run')
    run=history.get('material-real-run')
    assert run['task_context']['plan']['literature']==m and Path(run['steps'][0]['output_path']).is_file()
    assert TaskStore().get(tid)['task_status']=='pending' and result is not None
    with sqlite3.connect(root/'tasks.db') as c:
        raw=json.loads(c.execute('SELECT snapshot FROM task_plan_sources WHERE task_id=?',(tid,)).fetchone()[0]);raw['literature']['sha256']='0'*64
        c.execute('UPDATE task_plan_sources SET snapshot=? WHERE task_id=?',(json.dumps(raw),tid))
    assert TaskStore().get(tid)['plan_status']=='unavailable'
    with pytest.raises(TaskSourceError):task_workflows.context(tid)


def test_plan_model_protocol_contains_same_material_and_replay_never_generates_twice(setup):
    client,_,_,sent=setup;m=preview(client);r=plan(client,m,'model');assert r.status_code==201,r.text
    worker=plans._workers[(str(plans.ProjectStore().path.resolve()),PID)][1];worker.join(5);assert not worker.is_alive()
    p=client.get(API+'/plans/'+RID).json()['plan']
    assert p['state']=='draft' and p['project']['literature']==m and len(sent)==1
    user=json.loads(sent[0]['messages'][1]['content']);assert user['research_project']['literature']==m
    assert '不是全文证据' in sent[0]['messages'][0]['content']
    assert plan(client,m,'model').status_code==201 and len(sent)==1


def test_corrupt_snapshot_is_not_used_and_current_database_damage_is_explicit(setup):
    client,root,sessions,sent=setup;m=preview(client);start(client,m)
    stored=sessions.load(SID);stored['research_project']['literature']['packet']['papers'][0]['note']='changed without hash'
    sessions.save(stored);text,status=project_chat.project_context(sessions.load(SID))
    assert text=='' and status['state']=='unavailable'
    with sqlite3.connect(root/'papers.db') as c:c.execute('UPDATE papers SET meta_json=? WHERE id=?',('broken json',PAPER))
    assert client.post(API+'/papers/context/preview',json={'project_revision':4,'paper_ids':[PAPER]}).status_code==503
    assert sent==[]


@pytest.mark.parametrize('damage',['hash','order','scope','basis','schema','oversize'])
def test_invalid_material_packet_never_passes_history_validation(setup,damage):
    client,_,_,_=setup;m=preview(client)
    if damage=='hash':m['sha256']='f'*64
    elif damage=='scope':m['packet']['project_id']=OTHER
    elif damage=='schema':m['packet']['schema']=True
    elif damage=='order':m['packet']['papers'][0]['label']='L2'
    elif damage=='basis':m['packet']['papers'][0]['basis']='fulltext_verified'
    else:m['packet']['papers'][0]['abstract']='A'*1501
    with pytest.raises(ValueError):materials.validate(m,PID)


def test_goal_change_requires_new_confirmation_and_plan_snapshot_damage_is_explicit(setup):
    client,root,sessions,sent=setup;m=preview(client)
    r=plan(client,m);assert r.status_code==201
    projects.ProjectStore().update(PID,{'revision':4,'objective':'New saved objective'})
    assert start(client,m).status_code==409 and sessions.load(SID) is None and sent==[]
    with sqlite3.connect(root/'research_projects.db') as c:
        raw=json.loads(c.execute('SELECT project FROM research_plans WHERE id=?',(RID,)).fetchone()[0])
        raw['literature']['sha256']='0'*64
        c.execute('UPDATE research_plans SET project=? WHERE id=?',(json.dumps(raw),RID))
    assert client.get(API+'/plans/'+RID).status_code==503
