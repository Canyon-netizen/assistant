"""模型别名与换配置的端到端留档；合成响应仅验装置。"""
import io
import json
import urllib.request

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat, config, llm_runtime
from tests.app.test_chat_responsiveness import wired  # noqa: F401


# ⚠⚠ 2026-10-22（清 F811）：参数名 `wired` **必须**与 fixture 名一致
#   （pytest 按**参数名**去解析 fixture）⇒ 模块级那份 import 不能删、
#   参数名也不能改 ⇒ 保留这份遮蔽，用 noqa 抑制注释（规则 F811）记下理由。
@pytest.fixture
def model_fixture(wired, monkeypatch):  # noqa: F811
    store, _ = wired
    store.create(session_id='models')
    state = {'calls': [], 'provider': 'openai', 'finish': 'stop', 'reported': 'served-A'}
    def build():
        return llm_runtime.LLMTarget(state['provider'], 'request-A', 'http://127.0.0.1:9/v1', 'test-secret-must-not-be-saved').build_client()
    monkeypatch.setattr(chat, 'build_llm_client', build)
    def response(request, **kw):
        body = json.loads(request.data);state['calls'].append(body)
        # 请求已经固定；此时设置变化不能重写回答的归属。
        monkeypatch.setattr(config.config.llm, 'llm_model', 'after-B')
        if body.get('stream'):
            events = [{'model':state['reported'], 'choices':[{'delta':{'content':'【合成验收】只证明模型身份留档。'}}]},
                {'choices':[{'delta':{},'finish_reason':state['finish']}]}, {'choices':[], 'usage':{'completion_tokens':5}}]
            raw=''.join('data: '+json.dumps(e)+'\n\n' for e in events)+'data: [DONE]\n\n'
        elif state['provider']=='anthropic':
            raw=json.dumps({'model':state['reported'], 'content':[{'type':'text','text':'【合成验收】只证明模型身份留档。'}], 'stop_reason':'end_turn'})
        else:
            raw=json.dumps({'model':state['reported'], 'choices':[{'message':{'content':'【合成验收】只证明模型身份留档。'},'finish_reason':state['finish']}]})
        return io.BytesIO(raw.encode())
    monkeypatch.setattr(urllib.request,'urlopen',response)
    app=FastAPI();chat.register_chat_routes(app)
    return store, state, TestClient(app)


def trace_of(message):
    trace=message['generation_provenance']
    assert trace['version']==1 and len(trace['attempts'])==1
    attempt=trace['attempts'][0]
    assert attempt['provider'] in {'openai','anthropic'}
    assert attempt['requested_model']=='request-A'
    assert attempt['reported_models']==['served-A']
    assert attempt['status']=='complete'
    expected_endpoint = 'http://127.0.0.1:9' if attempt['provider']=='anthropic' else 'http://127.0.0.1:9/v1'
    assert attempt['base_url']==expected_endpoint
    assert 'test-secret' not in json.dumps(message)
    return trace


@pytest.mark.parametrize('path',['stream','sync','edit','fallback'])
def test_actual_client_model_and_reported_alias_survive_config_change_and_reload(model_fixture,path):
    store,state,client=model_fixture
    if path=='fallback':state['provider']='anthropic'
    if path in {'stream','fallback'}:
        response=client.post('/api/chat/stream',json={'session_id':'models','message':'原文的方法是什么？','thinking':'default'})
        frames=[json.loads(l[6:]) for l in response.text.splitlines() if l.startswith('data: ')]
        done=next(f for f in frames if f['type']=='done')
        assert done['error'] is None
        trace=trace_of(done['session']['messages'][-1])
        assert done['generation_provenance']==trace
    elif path=='sync':
        result=chat.send_message('models','原文的方法是什么？')
        assert result['error'] is None
        trace=trace_of(result['session']['messages'][-1])
    else:
        store.append_message('models','user','旧问题');store.append_message('models','assistant','旧回答')
        result=chat.edit_and_regenerate('models',0,'原文的方法是什么？')
        assert result['error'] is None
        trace=trace_of(result['session']['messages'][-1])
    assert len(state['calls'])==1 and state['calls'][0]['model']=='request-A'
    assert store.load('models')['messages'][-1]['generation_provenance']==trace
    assert config.config.llm.llm_model=='after-B'


def test_failed_and_truncated_requests_keep_their_own_model(model_fixture,monkeypatch):
    from core.generation_provenance import answer_model
    store,state,client=model_fixture
    state['finish']='length'
    response=client.post('/api/chat/stream',json={'session_id':'models','message':'截断验收'})
    saved=store.load('models')['messages'][-1]
    assert saved['generation_status']=='truncated'
    trace=saved['generation_provenance']
    assert trace['attempts'][-1]['requested_model']=='request-A'
    assert trace['attempts'][-1]['reported_models']==['served-A']
    assert trace['attempts'][-1]['status']=='truncated'
    assert answer_model(trace)[0] is None
    def failed(*a,**k):raise OSError('fixture failure')
    monkeypatch.setattr(urllib.request,'urlopen',failed)
    chat.send_message('models','失败验收')
    saved=store.load('models')['messages'][-1]
    assert saved['generation_status']=='failed'
    assert saved['generation_provenance']['attempts'][-1]['status']=='failed'
    assert saved['generation_provenance']['attempts'][-1]['requested_model']=='request-A'


def test_unconfigured_does_not_manufacture_a_model_call(model_fixture,monkeypatch):
    store,_,_=model_fixture
    monkeypatch.setattr(chat,'build_llm_client',lambda:(None,'fixture unconfigured'))
    chat.send_message('models','未配置验收')
    assert store.load('models')['messages'][-1]['generation_provenance']=={'version':1,'attempts':[]}


def test_stopped_partial_keeps_model_record(model_fixture):
    import asyncio
    store,_,_=model_fixture
    async def stop():
        stream=chat.stream_chat_response('models','停止验收')
        async for frame in stream:
            if json.loads(frame.decode()[6:])['type']=='delta':
                await stream.aclose();break
        for _ in range(100):
            if store.load('models')['messages'][-1]['role']=='assistant':break
            await asyncio.sleep(.01)
    asyncio.run(stop())
    saved=store.load('models')['messages'][-1]
    assert saved['generation_status']=='stopped'
    attempt=saved['generation_provenance']['attempts'][-1]
    assert attempt['requested_model']=='request-A' and attempt['reported_models']==['served-A']


# ⚠⚠ 2026-10-22（清 F811）：同上 —— 参数名 `wired` 必须与 fixture 名一致
#   ⇒ 模块级那份 import 不能删、参数名也不能改 ⇒ noqa 抑制注释（规则 F811）记理由。
def test_parallel_calls_do_not_exchange_model_records(wired,monkeypatch):  # noqa: F811
    import threading
    from concurrent.futures import ThreadPoolExecutor
    store,_=wired
    for sid in ['a','b']:store.create(session_id=sid)
    local=threading.local();gate=threading.Barrier(2)
    monkeypatch.setattr(chat,'build_llm_client',lambda:llm_runtime.LLMTarget('openai',local.model,'http://127.0.0.1:9/v1','parallel-fixture-key').build_client())
    def respond(request,**kw):
        body=json.loads(request.data);gate.wait(timeout=3)
        return io.BytesIO(json.dumps({'model':'served-'+body['model'],'choices':[{'message':{'content':'合成并发验收'},'finish_reason':'stop'}]}).encode())
    monkeypatch.setattr(urllib.request,'urlopen',respond)
    def run(sid):
        local.model='request-'+sid
        return chat.send_message(sid,'并发验收')['session']['messages'][-1]
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(run,['a','b']))
    for sid,saved in zip(['a','b'],results):
        record=saved['generation_provenance']['attempts'][-1]
        assert record['requested_model']=='request-'+sid
        assert record['reported_models']==['served-request-'+sid]


def test_public_trace_strips_credentials_and_preserves_distinct_model_reports():
    from core.generation_provenance import GenerationTrace,answer_model
    from types import SimpleNamespace
    trace=GenerationTrace()
    client=SimpleNamespace(_runtime_provider='openai',model='alias',api_key='fixture-secret',
        base_url='https://user:password@example.test/v1?key=fixture-secret#token')
    i=trace.start(client);trace.observe(i,'served-a');trace.observe(i,'fixture-secret');trace.observe(i,'served-b');trace.finish(i,'complete')
    snapshot=trace.snapshot();record=snapshot['attempts'][0]
    assert record['base_url']=='https://example.test/v1'
    assert record['reported_models']==['served-a','served-b']
    assert not any(s in json.dumps(snapshot) for s in ['user','password','fixture-secret','token'])
    assert answer_model(snapshot)==(None,'ambiguous')
    snapshot['attempts'][0]['requested_model']='changed'
    assert trace.snapshot()['attempts'][0]['requested_model']=='alias'


@pytest.mark.parametrize('bad',[None,{},True,{'version':True,'attempts':[]}, {'version':1,'attempts':None},
    {'version':1,'attempts':[{}]}, {'version':1,'attempts':[{'provider':'p','requested_model':'m','base_url':'http://x','status':[],'reported_models':[]}]},
    {'version':1,'attempts':[{'provider':'p','requested_model':'m','base_url':'http://x','status':'complete','reported_models':[None]}]}])
def test_malformed_trace_cannot_supply_identity_or_crash(bad):
    from core.generation_provenance import answer_model
    assert answer_model(bad)[0] is None


def test_local_protocol_placeholder_does_not_erase_ollama_identity():
    from core.generation_provenance import GenerationTrace,answer_model
    target=llm_runtime.LLMTarget('ollama','ollama/qwen3','http://127.0.0.1:11434/v1','ollama')
    client,reason=target.build_client();assert not reason
    trace=GenerationTrace();i=trace.start(client);trace.finish(i,'complete')
    identity,status=answer_model(trace.snapshot())
    assert status=='request_only'
    assert identity['provider']=='ollama' and identity['requested_model']=='ollama/qwen3'


def test_export_preserves_per_answer_model_record_and_unknown_old_messages(model_fixture):
    from app.backend.export import to_markdown,to_html
    store,_,_=model_fixture
    store.append_message('models','assistant','旧记录，没有模型身份')
    session=chat.send_message('models','合成导出验收')['session']
    for exported in [to_markdown(session),to_html(session)]:
        assert 'request-A' in exported and 'served-A' in exported
        assert '模型身份未留档' in exported
        assert 'test-secret' not in exported
    saved=store.load('models');saved['messages'][-1]['generation_provenance']['attempts'][0]['reported_models']=['<script>alert(1)</script>']
    assert '<script>' not in to_html(saved)
    assert '&lt;script&gt;' in to_html(saved)
