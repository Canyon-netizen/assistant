"""真实HTTP、会话和导出显示逐项不足，不改原论文回答。"""
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat,claim_review,session

TEXT='采用采样估计，因此目标不能采样 [1]。'
QUOTE='We estimate the action expectation using candidate samples.'


def setup_case(tmp_path,monkeypatch,mode='valid'):
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id']
    store.append_message(sid,'user','请解释方法')
    saved=store.append_message(sid,'assistant',TEXT,sources=[dict(n=1,paper_id='fixture',snippet=QUOTE)])
    body=dict(session_id=sid,index=1,expected=session.message_snapshot(saved['messages'][1]));calls=[]
    class Model:
        model='controlled-parts-fixture'
        def chat_full(self,**kw):
            calls.append(kw);payload=json.loads(kw['user'].split('输入：',1)[1]);assert payload['claims'][0]['text']==TEXT
            parts=[dict(text='采用采样估计，',verdict='supported',reason='描述估计',evidence=[1]),
                   dict(text='因此目标不能采样 [1]。',verdict='insufficient',reason='没有不可采样依据',evidence=[])]
            if mode=='omitted':parts.pop()
            if mode=='rewritten':parts[1]['text']='因此可以采样 [1]。'
            if mode=='non_claim':parts[1]['verdict']='non_claim'
            return dict(text=json.dumps(dict(items=[dict(id=1,verdict='supported',reason='错误的整句支持建议',
                evidence=[dict(n=1,quote=QUOTE)],parts=parts)]),ensure_ascii=False))
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Model(),''));monkeypatch.setattr(claim_review,'get_store',lambda:store)
    api=FastAPI();claim_review.register_claim_review_routes(api)
    return TestClient(api),store,body,calls,saved['messages'][1]


def test_partial_support_survives_actual_http_history_status_and_export(tmp_path,monkeypatch):
    client,store,body,calls,original=setup_case(tmp_path,monkeypatch)
    result=client.post('/api/chat/claim-review/run',json=body).json();report=result['report'];entry=report['entries'][0]
    assert result['status']=='ok' and entry['verdict']=='insufficient' and entry['parts'][1]['verdict']=='insufficient'
    for part in entry['parts']:
        a,b=part['span'];assert entry['text'][a:b]==part['text']
    saved=session.SessionStore(store.dir).load(body['session_id'])['messages'][1]
    assert saved['content']==TEXT and saved['sources']==original['sources'] and saved['claim_review']==report
    assert client.post('/api/chat/claim-review/status',json=body).json()['report']==report and len(calls)==1
    exported=client.post('/api/chat/claim-review/export',json=dict(body,report_id=report['report_id']))
    assert exported.status_code==200 and '逐项模型建议' in exported.text and '没有不可采样依据' in exported.text
    assert TEXT in exported.text and QUOTE in exported.text and '引句 1' in exported.text


@pytest.mark.parametrize('mode',['omitted','rewritten','non_claim'])
def test_incomplete_parts_stay_unknown_without_losing_original(tmp_path,monkeypatch,mode):
    client,store,body,calls,_=setup_case(tmp_path,monkeypatch,mode)
    report=client.post('/api/chat/claim-review/run',json=body).json()['report']
    assert report['entries'][0]['verdict']=='unknown' and report['model_reviewed']==0
    assert store.load(body['session_id'])['messages'][1]['content']==TEXT and len(calls)==1
