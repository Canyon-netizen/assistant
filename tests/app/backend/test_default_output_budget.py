"""配置输出上限必须出现在实际协议字节，不能只在设置或档位标签里。"""
import io,json,urllib.request
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat,config
from tests.app.test_chat_responsiveness import wired  # noqa: F401


# ⚠⚠ 2026-10-22（清 F811）：参数名 `wired` **必须**与 fixture 名一致
#   （pytest 按**参数名**去解析 fixture）⇒ 删掉模块级那份 import 会让
#   fixture 找不到；改参数名同样会让 fixture 找不到 ⇒ 只能保留这份遮蔽
#   ⇒ 用 noqa 抑制注释（规则 F811）记下理由，而不是"顺手"改坏 fixture 解析。
@pytest.fixture
def budget_client(wired,monkeypatch):  # noqa: F811
    store,_=wired;store.create(session_id='budget')
    cfg=config.config.llm
    for key,value in {'provider':'openai','llm_model':'budget-remote','ollama_model':'budget-local','llm_base_url':'http://127.0.0.1:9/v1','llm_api_key':'fixture-budget-key','max_tokens':1536,'effort_base_max_tokens':2048,'reasoning_mode':'default','context_window':32768}.items():monkeypatch.setattr(cfg,key,value)
    calls=[]
    def response(request,**kw):
        if request.data is None:return io.BytesIO(b'{"data":[]}')
        body=json.loads(request.data);calls.append(body)
        if body.get('stream'):
            events=[{'model':body['model'],'choices':[{'delta':{'content':'仅验协议预算'}}]}, {'choices':[{'delta':{},'finish_reason':'stop'}]}]
            raw=''.join('data: '+json.dumps(e)+'\n\n' for e in events)+'data: [DONE]\n\n'
        elif cfg.provider=='anthropic':raw=json.dumps({'model':body['model'],'content':[{'type':'text','text':'仅验协议预算'}],'stop_reason':'end_turn'})
        else:raw=json.dumps({'model':body['model'],'choices':[{'message':{'content':'仅验协议预算'},'finish_reason':'stop'}]})
        return io.BytesIO(raw.encode())
    monkeypatch.setattr(urllib.request,'urlopen',response)
    app=FastAPI();chat.register_chat_routes(app)
    return cfg,store,calls,TestClient(app)


@pytest.mark.parametrize('provider',['openai','ollama','anthropic'])
@pytest.mark.parametrize('path',['sync','stream','edit'])
def test_default_budget_reaches_actual_wire_for_each_provider_and_chat_path(budget_client,provider,path,monkeypatch):
    cfg,store,calls,client=budget_client;monkeypatch.setattr(cfg,'provider',provider)
    if path=='sync':result=chat.send_message('budget','输出预算验收')
    elif path=='edit':
        store.append_message('budget','user','旧问题');store.append_message('budget','assistant','旧回答')
        result=chat.edit_and_regenerate('budget',0,'新的预算验收')
    else:
        frames=client.post('/api/chat/stream',json={'session_id':'budget','message':'输出预算验收','thinking':'default'}).text.splitlines()
        result=next(json.loads(f[6:]) for f in frames if f.startswith('data: ') and json.loads(f[6:]).get('type')=='done')
    assert result['error'] is None
    assert len(calls)==1
    assert calls[0].get('max_tokens')==1536,calls[0].get('max_tokens')
    assert calls[0]['model']==('budget-local' if provider=='ollama' else 'budget-remote')
    assert store.load('budget')['messages'][-1]['content']=='仅验协议预算'


@pytest.mark.parametrize('provider',['openai','ollama','anthropic'])
def test_explicit_high_budget_keeps_existing_effort_base_and_multiplier(budget_client,provider,monkeypatch):
    cfg,store,calls,client=budget_client;monkeypatch.setattr(cfg,'provider',provider)
    reply,error,_=chat.generate_reply_full([{'role':'user','content':'高级档预算验收'}],thinking='high')
    assert error is None and reply=='仅验协议预算'
    assert len(calls)==1 and calls[0]['max_tokens']==2048*6
    assert calls[0]['reasoning_effort']=='high'


@pytest.mark.parametrize('invalid',[None,0,-1,'invalid'])
def test_invalid_default_limit_keeps_legacy_unoverridden_request_without_crashing(budget_client,invalid,monkeypatch):
    cfg,store,calls,client=budget_client;monkeypatch.setattr(cfg,'max_tokens',invalid)
    reply,error,_=chat.generate_reply_full([{'role':'user','content':'旧配置缺值验收'}])
    assert error is None and reply=='仅验协议预算'
    assert len(calls)==1 and 'max_tokens' not in calls[0]
