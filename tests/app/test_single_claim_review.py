"""真实HTTP单句选择、原文编号、历史保持；受控输出不是模型理解成绩。"""
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat,claim_review,session

FIRST='采用采样估计，因此目标不能采样 [7]。'
SECOND='第二组正确 [9]。'
QUOTE='We estimate expectations using candidate samples. ﬁ ∞ \x00'


def setup(tmp_path,monkeypatch,mode='valid'):
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];store.append_message(sid,'user','解释方法')
    original=store.append_message(sid,'assistant',FIRST+'\n'+SECOND,sources=[dict(n=7,paper_id='fixture',snippet=QUOTE),dict(n=9,paper_id='other-fixture',snippet='Other independent result.')])['messages'][1]
    body=dict(session_id=sid,index=1,expected=session.message_snapshot(original));calls=[]
    class Model:
        model='controlled-single-catalog-not-real-inference'
        def chat_full(self,**kw):
            calls.append(kw);payload=json.loads(kw['user'].split('输入：',1)[1]);items=[]
            for c in payload['claims']:
                if 'evidence_catalog' in payload:
                    parts=[dict(text='采用采样估计，',verdict='supported',reason='原片段描述估计',evidence=['e1']),dict(text='因此目标不能采样 [7]。',verdict='insufficient',reason='估计不证明无法采样',evidence=[])]
                    if mode=='bad_id':parts[0]['evidence']=['e999']
                    if mode=='source_id':parts[0]['evidence']=[7]
                    if mode=='omitted':parts.pop()
                    if mode=='rewritten':parts[1]['text']='因此目标可以采样 [7]。'
                    if mode=='symbol_non_claim':parts[1].update(verdict='non_claim')
                    if mode=='duplicate_id':parts[0]['evidence']=['e1','e1']
                    items.append(dict(id=c['id'],verdict='supported',reason='故意错误的整句建议',parts=parts))
                else:
                    n=c['citations'][0];q=QUOTE if n==7 else 'Other independent result.'
                    items.append(dict(id=c['id'],verdict='supported',reason='旧整条受控结果',evidence=[dict(n=n,quote=q)],parts=[dict(text=c['text'],verdict='supported',reason='旧整条受控结果',evidence=[1])]))
            return dict(text=json.dumps(dict(items=items),ensure_ascii=False))
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Model(),''));monkeypatch.setattr(claim_review,'get_store',lambda:store)
    api=FastAPI();claim_review.register_claim_review_routes(api)
    return TestClient(api),store,body,calls,original


def test_only_selected_claim_and_referenced_original_catalog_are_sent(tmp_path,monkeypatch):
    client,store,body,calls,original=setup(tmp_path,monkeypatch)
    with client:
        result=client.post('/api/chat/claim-review/run',json=dict(body,claim_id=1)).json();assert result['status']=='ok'
        payload=json.loads(calls[0]['user'].split('输入：',1)[1]);assert len(payload['claims'])==1 and payload['claims'][0]['id']==1
        assert 'sources' not in payload and {r['n'] for r in payload['evidence_catalog']}=={7}
        assert ''.join(r['text'] for r in payload['evidence_catalog'])==QUOTE and len(calls)==1
        assert result['report']['entries'][0]['verdict']=='insufficient'
        assert result['report']['entries'][1]['verdict']=='unknown'
        assert '本次只核查' in result['report']['entries'][1]['reason']
        saved=session.SessionStore(store.dir).load(body['session_id'])['messages'][1];assert saved['content']==original['content'] and saved['sources']==original['sources']
        assert client.post('/api/chat/claim-review/status',json=body).json()['report']==result['report'] and len(calls)==1
        exported=client.post('/api/chat/claim-review/export',json=dict(body,report_id=result['report']['report_id']))
        assert exported.status_code==200 and QUOTE in exported.text and FIRST in exported.text
        assert '模型选择的原文片段 e1' in exported.text and 'claim_review.single' in exported.text and len(calls)==1


def test_targeted_update_preserves_other_bound_report_and_its_prompt(tmp_path,monkeypatch):
    client,store,body,calls,_=setup(tmp_path,monkeypatch)
    with client:
        prior=client.post('/api/chat/claim-review/run',json=body).json()['report']
        report=client.post('/api/chat/claim-review/run',json=dict(body,claim_id=1)).json()['report']
        assert report['entries'][0]['verdict']=='insufficient'
        assert report['entries'][1]==prior['entries'][1] and report['model_reviewed']==2
        assert report['entries'][0]['prompt_id']=='claim_review.single' and report['entries'][1]['prompt_id']=='claim_review.evidence'
        assert report['coverage']['selection']['claim_id']==1 and report['coverage']['selection']['model_reviewed']==1 and len(calls)==2
        ev=report['entries'][0]['evidence'][0];assert ev['quote_origin']=='catalog_selection' and ev['evidence_id']=='e1'
        a,b=ev['quote_span'];assert QUOTE[a:b]==ev['quote'] and '\x00' in ev['quote']
        stale=client.post('/api/chat/claim-review/export',json=dict(body,report_id=prior['report_id']));assert stale.status_code==409


@pytest.mark.parametrize('claim_id',[True,0,-1,17,'1',None])
def test_invalid_selected_id_never_calls_model_or_overwrites_report(tmp_path,monkeypatch,claim_id):
    client,store,body,calls,_=setup(tmp_path,monkeypatch)
    with client:
        response=client.post('/api/chat/claim-review/run',json=dict(body,claim_id=claim_id))
        assert response.status_code==400 and not calls
        assert 'claim_review' not in store.load(body['session_id'])['messages'][1]


@pytest.mark.parametrize('mode',['bad_id','source_id','omitted','rewritten','symbol_non_claim','duplicate_id'])
def test_invalid_catalog_selection_or_original_parts_remain_unknown(tmp_path,monkeypatch,mode):
    client,store,body,calls,_=setup(tmp_path,monkeypatch,mode)
    with client:
        report=client.post('/api/chat/claim-review/run',json=dict(body,claim_id=1)).json()['report']
        assert report['entries'][0]['verdict']=='unknown' and report['model_reviewed']==0 and len(calls)==1
        assert store.load(body['session_id'])['messages'][1]['content']==FIRST+'\n'+SECOND


def test_offline_selected_update_keeps_other_prior_advice(tmp_path,monkeypatch):
    client,store,body,calls,_=setup(tmp_path,monkeypatch)
    with client:
        prior=client.post('/api/chat/claim-review/run',json=body).json()['report']
        monkeypatch.setattr(chat,'build_llm_client',lambda:(None,'离线'))
        report=client.post('/api/chat/claim-review/run',json=dict(body,claim_id=1)).json()['report']
        assert report['entries'][0]['verdict']=='unknown' and report['entries'][1]==prior['entries'][1]
        assert report['model_reviewed']==1 and '本次核查支持关系未知' in report['reason'] and len(calls)==1


def test_selected_input_drift_never_calls_model(tmp_path,monkeypatch):
    client,store,body,calls,_=setup(tmp_path,monkeypatch)
    with client:
        changed=dict(body,claim_id=1,expected=dict(body['expected'],content='改写'))
        assert client.post('/api/chat/claim-review/run',json=changed).status_code==409 and not calls


def test_first_open_previews_original_candidates_without_model_or_report_write(tmp_path,monkeypatch):
    client,store,body,calls,original=setup(tmp_path,monkeypatch)
    with client:
        result=client.post('/api/chat/claim-review/status',json=body).json()
        assert result['report'] is None and 'preview' in result and not calls
        preview=result['preview'];assert preview['model_reviewed']==0
        assert [e['text'] for e in preview['entries']]==[FIRST,SECOND]
        assert all(e['verdict']=='unknown' for e in preview['entries'])
        saved=store.load(body['session_id'])['messages'][1]
        assert saved['content']==original['content'] and 'claim_review' not in saved
