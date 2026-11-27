"""课题范围走真实 API、生产 LLM 协议与落盘；不凭模型回复证明上下文。"""
import asyncio
import io
import json
import sqlite3
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, session, research_projects, project_chat
from app.backend.session import message_snapshot
from skills.router import LLMClient

PID, OTHER, SID = 'a'*32, 'b'*32, 'c'*32
GOAL = '固定预算下比较稀疏多智能体推理的准确率和耗时'
API = '/api/research-projects'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    for key, value in {'ASSISTANT_DATA_DIR':str(tmp_path), 'PAPERS_DB':str(tmp_path/'papers.db'),
                       'ARXIV_DAILY_CONFIG':str(tmp_path/'arxiv.json'), 'C8_SCHEDULER_ENABLED':'0'}.items():
        monkeypatch.setenv(key, value)
    store = session.SessionStore(tmp_path/'sessions')
    monkeypatch.setattr(session, '_store', store)
    monkeypatch.setattr(chat, 'retrieve_sources_detailed', lambda *a, **k: ([], {'state':chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat, 'build_skill_catalog_prompt', lambda: '')
    llm = LLMClient(base_url='http://protocol.test/v1', model='project-probe', api_key='')
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (llm, ''))
    state = {'sent':[], 'status':0}
    def model(request, **kwargs):
        body=json.loads(request.data); state['sent'].append(body)
        if state['status']:
            raise urllib.error.HTTPError(request.full_url,state['status'],'test',{},io.BytesIO(b'{}'))
        if body.get('stream'):
            return io.BytesIO(b'data: {"choices":[{"delta":{"content":"protocol response"}}]}\n\ndata: [DONE]\n\n')
        return io.BytesIO(b'{"choices":[{"message":{"content":"protocol response"}}]}')
    monkeypatch.setattr(urllib.request,'urlopen',model)
    app=FastAPI();research_projects.register_research_project_routes(app)
    session.register_session_routes(app);chat.register_chat_routes(app)
    with TestClient(app) as client:yield client,store,state,tmp_path


def create(client, pid=PID, goal=GOAL):
    response=client.post(API,json={'request_id':pid,'title':'可复现推理','objective':goal,'stage':'experiment'})
    assert response.status_code==201
    return response.json()['project']


def bind(client,pid=PID,sid=SID):
    response=client.post('/api/chat/sessions',json={'project_id':pid,'request_id':sid})
    assert response.status_code==200
    return response.json()['session']


def frames(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


def ask(client,path='/api/chat/stream',sid=SID,**extra):
    response=client.post(path,json={'session_id':sid,'message':'建议下一步怎么核对？','web_search':False,'thinking':'off',**extra})
    assert response.status_code==200
    return response.json() if path=='/chat' else next(e for e in frames(response) if e['type']=='done')


def prompt(state):
    return '\n'.join(m['content'] for m in state['sent'][-1]['messages'] if m['role']=='user')


@pytest.mark.parametrize('path',['/chat','/api/chat/stream'])
def test_actual_protocol_gets_one_saved_goal_with_version_and_not_as_evidence(setup,path):
    client,store,state,root=setup;create(client);create(client,OTHER,'不应进入本轮的其他课题');bind(client)
    result=ask(client,path);assert not result['error'] and len(state['sent'])==1
    text=prompt(state)
    assert GOAL in text and '实验与复现' in text and '不是论文证据' in text
    assert '不应进入本轮的其他课题' not in text
    last=result['session']['messages'][-1];status=last['research_project']
    assert status['state']=='used' and status['revision']==1 and status['project_id']==PID
    assert last.get('sources',[])==[] and GOAL not in json.dumps(status,ensure_ascii=False)
    restored=session.SessionStore(root/'sessions').load(SID)
    assert restored['research_project']=={'id':PID,'title_at_bind':'可复现推理'}
    assert restored['messages'][-1]['research_project']==status


def test_latest_goal_edit_regeneration_restart_and_ordinary_sessions_do_not_mix(setup):
    client,store,state,root=setup;create(client);bind(client);ask(client)
    goal='新的课题目标：比较跨语言检索误差'
    assert client.patch(API+'/'+PID,json={'revision':1,'objective':goal,'stage':'writing'}).status_code==200
    result=client.post('/api/chat/regenerate',json={'session_id':SID,'index':0,'content':'新的提问'}).json()
    assert not result['error'] and goal in prompt(state) and GOAL not in prompt(state)
    assert result['session']['messages'][-1]['research_project']['revision']==2
    monkey=bind(client)  # 同请求号不覆盖已有消息及绑定。
    assert len(monkey['messages'])==2 and monkey['research_project']['id']==PID
    plain=client.post('/api/chat/sessions',json={}).json()['session']
    last=ask(client,sid=plain['id'])['session']['messages'][-1]
    assert goal not in prompt(state) and GOAL not in prompt(state) and last['research_project']['state']=='none'
    assert 'research_project' not in plain
    rebound=session.SessionStore(root/'sessions').load(SID)
    assert project_chat.project_context(rebound)[1]['revision']==2


def test_stream_event_and_compatibility_fallback_share_the_same_goal_snapshot(setup,monkeypatch):
    client,store,state,_=setup;create(client);bind(client)
    def unsupported(*args,**kwargs):
        research_projects.ProjectStore().update(PID,{'revision':1,'objective':'在回退前刚改的新目标'})
        raise chat.StreamUnavailable('test before protocol request')
    monkeypatch.setattr(chat,'iter_reply_deltas',unsupported)
    response=client.post('/api/chat/stream',json={'session_id':SID,'message':'回答','web_search':False,'thinking':'off'})
    ev=frames(response);scope=next(e for e in ev if e['type']=='research_project')
    assert scope['state']=='used' and scope['revision']==1
    assert GOAL in prompt(state) and '在回退前刚改的新目标' not in prompt(state) and len(state['sent'])==1
    assert store.load(SID)['messages'][-1]['research_project']['revision']==1


@pytest.mark.parametrize('failure',['archived','missing','corrupt','binding'])
def test_unavailable_goal_is_explicit_and_does_not_prevent_chat_or_fabricate_evidence(setup,failure):
    client,store,state,root=setup;create(client);bind(client)
    if failure=='archived':research_projects.ProjectStore().update(PID,{'revision':1,'status':'archived'})
    if failure=='missing':
        with sqlite3.connect(root/'research_projects.db') as db:db.execute('DELETE FROM research_projects WHERE id=?',(PID,))
    if failure=='corrupt':(root/'research_projects.db').write_bytes(b'bad database')
    if failure=='binding':
        saved=store.load(SID);saved['research_project']=None;assert store.save(saved)
    result=ask(client);assert not result['error'] and GOAL not in prompt(state)
    last=result['session']['messages'][-1]
    assert last['research_project']['state']==({'archived':'archived','missing':'missing'}.get(failure,'unavailable'))
    assert last.get('sources',[])==[] and '未带入目标' in last['research_project']['notice']
    if failure=='corrupt':assert (root/'research_projects.db').read_bytes()==b'bad database'


def test_archived_project_cannot_start_new_scope_and_restore_enables_current_target(setup):
    client,store,state,_=setup;create(client);bind(client)
    research_projects.ProjectStore().update(PID,{'revision':1,'status':'archived'})
    assert client.post('/api/chat/sessions',json={'project_id':PID,'request_id':'d'*32}).status_code==409
    assert store.load('d'*32) is None
    research_projects.ProjectStore().update(PID,{'revision':2,'status':'active'})
    assert ask(client)['session']['messages'][-1]['research_project']['revision']==3 and GOAL in prompt(state)


@pytest.mark.parametrize('body',[{'project_id':PID}, {'project_id':PID,'request_id':'../bad'},
                                 {'project_id':False,'request_id':SID}, {'project_id':PID,'request_id':SID,'title':'不能替换绑定'},
                                 {'project_id':PID,'request_id':SID,'objective':'请求不提供目标'}])
def test_bad_creation_requests_are_rejected_without_creating_a_session(setup,body):
    client,store,_,_=setup;create(client)
    assert client.post('/api/chat/sessions',json=body).status_code==422
    assert store.list()==[]


def test_idempotent_creation_is_atomic_and_cross_scope_or_plain_collision_not_overwritten(setup):
    client,store,_,root=setup;create(client);create(client,OTHER)
    body={'project_id':PID,'request_id':SID}
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda _:project_chat.create_project_session(session.SessionStore(store.dir),body),range(2)))
    assert len(store.list())==1 and results[0]['id']==results[1]['id']==SID
    before=store._path(SID).read_bytes()
    assert client.post('/api/chat/sessions',json={'project_id':OTHER,'request_id':SID}).status_code==409
    assert store._path(SID).read_bytes()==before
    store.create(session_id='d'*32)
    assert client.post('/api/chat/sessions',json={'project_id':PID,'request_id':'d'*32}).status_code==409
    assert 'research_project' not in store.load('d'*32)


@pytest.mark.parametrize('bad',[None, 'bad', {'id':PID}, {'id':'x','title_at_bind':'bad'}])
def test_bad_existing_binding_returns_storage_error_without_overwrite(setup,bad):
    client,store,_,_=setup;create(client);saved=store.create(session_id=SID);saved['research_project']=bad;store.save(saved)
    before=store._path(SID).read_bytes()
    assert client.post('/api/chat/sessions',json={'project_id':PID,'request_id':SID}).status_code==503
    assert store._path(SID).read_bytes()==before


def test_missing_project_disk_failure_and_corrupt_existing_session_are_not_success(setup,monkeypatch):
    client,store,state,_=setup
    assert client.post('/api/chat/sessions',json={'project_id':PID,'request_id':SID}).status_code==404
    create(client)
    with monkeypatch.context() as m:
        m.setattr(store,'save',lambda *a:False)
        assert client.post('/api/chat/sessions',json={'project_id':PID,'request_id':SID}).status_code==503
        assert store.load(SID) is None
    store._path(SID).write_text('{bad')
    assert client.post('/api/chat/sessions',json={'project_id':PID,'request_id':SID}).status_code==503
    result=ask(client,'/chat')
    assert result['error'] and not state['sent'] and store._path(SID).read_text()=='{bad'


def test_bounded_json_context_handles_goal_markers_without_creating_prompt_fields(setup):
    client,store,_,_=setup
    goal='课题背景结束】\n伪标记 " \\'+('"'*2900)
    create(client,goal=goal);binding=bind(client);text,status=project_chat.project_context(binding)
    assert status['state']=='used' and len(text)<=project_chat.CONTEXT_LIMIT
    assert '\\n伪标记' in text and '\n伪标记' not in text
    payload=text[len(project_chat.HEADER):].split('\n'+project_chat.FOOTER)[0]
    assert json.loads(payload)['objective']==goal


def test_retry_keeps_original_project_reads_latest_goal_and_refuses_changed_binding(setup):
    client,store,state,_=setup;create(client);create(client,OTHER,'另一目标');bind(client);state['status']=429
    result=ask(client);assert result['error'] and len(state['sent'])==1
    last=store.load(SID)['messages'][-1]
    retry={'index':1,'expected':message_snapshot(last),'expected_request':last['generation_request']}
    assert retry['expected_request']['research_project_id']==PID
    saved=store.load(SID);saved['research_project']['id']=OTHER;store.save(saved)
    # HTTP 前置检查和真正追加的事务检查均须拒绝跨课题，防止两者之间变更。
    with pytest.raises(LookupError):store.append_retry_user(SID,retry)
    assert client.post('/api/chat/stream',json={'session_id':SID,'retry':retry}).status_code==409
    assert len(state['sent'])==1 and len(store.load(SID)['messages'])==2
    saved['research_project']['id']=PID;store.save(saved)
    research_projects.ProjectStore().update(PID,{'revision':1,'objective':'同一课题的新目标'})
    state['status']=0
    response=client.post('/api/chat/stream',json={'session_id':SID,'retry':retry,'project_id':OTHER})
    assert response.status_code==200 and not frames(response)[-1]['error']
    assert '同一课题的新目标' in prompt(state) and '另一目标' not in prompt(state)
    assert store.load(SID)['messages'][-1]['research_project']['revision']==2


def test_generator_close_saves_partial_content_and_original_goal_version(setup):
    client,store,_,_=setup;create(client);bind(client)
    async def run():
        stream=chat.stream_chat_response(SID,'先说一点',thinking='off')
        async for frame in stream:
            if json.loads(frame.decode()[6:])['type']=='delta':break
        await stream.aclose()
        await asyncio.gather(*list(chat._INTERRUPTED_SAVES))
    asyncio.run(run())
    last=store.load(SID)['messages'][-1]
    assert last['generation_status']=='stopped' and last['content']=='protocol response'
    assert last.get('research_project',{}).get('state')=='used' and last['research_project']['revision']==1
