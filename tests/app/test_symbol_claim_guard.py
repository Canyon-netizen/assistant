"""纯数学项不会因错误non_claim绕过；用真实HTTP而非重写核查逻辑。"""
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat,claim_review,session

QUOTE='Samples are drawn from a proposal distribution.'


def run_case(tmp_path,monkeypatch,fragment):
    text='采用候选采样；'+fragment+' [1]。'
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];store.append_message(sid,'user','核对方法与公式')
    original=store.append_message(sid,'assistant',text,sources=[dict(n=1,paper_id='controlled-fixture',snippet=QUOTE)])['messages'][1]
    body=dict(session_id=sid,index=1,expected=session.message_snapshot(original));calls=[]
    class WrongModel:
        model='controlled-symbol-relabel-not-a-real-model'
        def chat_full(self,**kw):
            calls.append(kw);payload=json.loads(kw['user'].split('输入：',1)[1]);assert payload['claims'][0]['text']==text
            return dict(text=json.dumps(dict(items=[dict(id=1,verdict='supported',reason='故意错误的整句支持',
                evidence=[dict(n=1,quote=QUOTE)],parts=[
                    dict(text='采用候选采样；',verdict='supported',reason='片段描述采样',evidence=[1]),
                    dict(text=fragment+' [1]。',verdict='non_claim',reason='错误地将剩余项标非断言',evidence=[])])]),ensure_ascii=False))
    monkeypatch.setattr(chat,'build_llm_client',lambda:(WrongModel(),''));monkeypatch.setattr(claim_review,'get_store',lambda:store)
    api=FastAPI();claim_review.register_claim_review_routes(api)
    with TestClient(api) as client:
        result=client.post('/api/chat/claim-review/run',json=body).json();assert result['status']=='ok'
        report=result['report'];entry=report['entries'][0];assert entry['text']==text
        a,b=entry['span'];assert text[a:b]==entry['text']
        saved=session.SessionStore(store.dir).load(sid)['messages'][1]
        assert saved['content']==text and saved['sources']==original['sources'] and saved['claim_review']==report
        assert client.post('/api/chat/claim-review/status',json=body).json()['report']==report and len(calls)==1
        export=client.post('/api/chat/claim-review/export',json=dict(body,report_id=report['report_id']))
        assert export.status_code==200 and text in export.text and len(calls)==1
        return report,export.text


@pytest.mark.parametrize('fragment',['∞ ≠ ∞','∑','≥','\x00'])
def test_symbol_non_claim_is_unknown_through_http_history_and_export(tmp_path,monkeypatch,fragment):
    report,export=run_case(tmp_path,monkeypatch,fragment)
    assert report['entries'][0]['verdict']=='unknown' and report['model_reviewed']==0
    assert '未能核查' in export


@pytest.mark.parametrize('fragment',['，','；'])
def test_only_punctuation_still_allows_other_supported_part(tmp_path,monkeypatch,fragment):
    report,export=run_case(tmp_path,monkeypatch,fragment)
    assert report['entries'][0]['verdict']=='supported' and report['model_reviewed']==1
    assert report['entries'][0]['parts'][1]['verdict']=='non_claim' and '引句 1' in export
