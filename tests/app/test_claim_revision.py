"""真实HTTP生成→复核→保存→恢复；受控输出不是科研理解成绩。"""
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat, claim_review, session

OLD = '采用采样估计，因此目标不能采样 [7]。'
NEW = '采用候选样本估计期望 [7]。'
QUOTE = 'We estimate expectations using candidate samples. ﬁ ∞ \x00'


def setup(tmp_path, monkeypatch, mode='valid'):
    store = session.SessionStore(tmp_path/'sessions'); sid = store.create()['id']
    store.append_message(sid, 'user', '理解方法')
    original = store.append_message(sid, 'assistant', OLD+'\n其它段落未核查。', scoped=True,
        sources=[dict(n=7,paper_id='fixture',chunk_id=12,snippet=QUOTE),dict(n=9,paper_id='other',snippet='Unrelated private window')])['messages'][1]
    claim = claim_review.prepare(original)[0][0]
    report = dict(report_id='review-original', fingerprint=session.message_fingerprint(original),
        scope='原文窗口模型建议',created_at='now',coverage={}, entries=[dict(claim,verdict='insufficient',reason='采样估计不证明不可采样',evidence=[])])
    assert store.set_message_review(sid,1,report['fingerprint'],report)=='saved'
    body = dict(session_id=sid,index=1,expected=session.message_snapshot(original),report_id=report['report_id'],claim_id=1)
    calls=[]
    class Model:
        model = 'controlled-output-no-real-inference'
        def chat_full(self, **kw):
            calls.append(kw); payload=json.loads(kw['user'].split('输入：',1)[1])
            if len(calls)==1:
                text = NEW
                if mode=='unbound_cite': text='新增来源 [9]。'
                if mode=='no_cite': text='未引用的修订。'
                if mode=='same': text=OLD
                if mode=='malformed': return dict(text='not-json')
                if mode=='duplicate': return dict(text='{"text":"a [7]","text":"b [7]"}')
                if mode=='truncated': return dict(text=json.dumps(dict(text=text)),truncated=True)
                if mode=='offline_generate': raise ConnectionError('secret-error')
                return dict(text=json.dumps(dict(text=text),ensure_ascii=False))
            c=payload['claims'][0]
            if mode in {'changed_answer','changed_report','invalid_report','deleted','edited','changed_scope','storage_error'}:
                current=store.load(sid)
                if mode=='deleted':store.delete(sid)
                elif mode=='edited':store.edit_user_message(sid,0,'later')
                elif mode=='storage_error':monkeypatch.setattr(store,'save',lambda x:False)
                else:
                    m=current['messages'][1]
                    if mode=='changed_answer':m['content']='用户修改的新答'
                    if mode=='changed_report':m['claim_review']['report_id']='new-report'
                    if mode=='invalid_report':m['claim_review']=['invalid']
                    if mode=='changed_scope':m['scoped']=False
                    store.save(current)
            if mode=='offline_review':raise ConnectionError('secret-error')
            refs=['e999'] if mode=='invalid_review' else ['e1']
            return dict(text=json.dumps(dict(items=[dict(id=c['id'],verdict='supported',reason='片段描述样本期望估计',
                parts=[dict(text=c['text'],verdict='supported',reason='原文支持该项',evidence=refs)])]),ensure_ascii=False))
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Model(),''));monkeypatch.setattr(claim_review,'get_store',lambda:store)
    api=FastAPI();claim_review.register_claim_review_routes(api)
    return TestClient(api),store,body,calls,original,report


def revise(client, body):
    response = client.post('/api/chat/claim-review/revise', json=body)
    assert response.status_code == 200
    return response.json()


def test_generation_review_saved_history_and_export_preserve_original(tmp_path,monkeypatch):
    client,store,body,calls,original,report=setup(tmp_path,monkeypatch)
    with client:
        result=revise(client,body)
        assert result['status']=='ok' and len(calls)==2
        draft=result['revision']; assert draft['original_text']==OLD and draft['proposed_text']==NEW
        assert draft['proposed_answer']==NEW+'\n其它段落未核查。' and draft['review']['verdict']=='supported'
        first=json.loads(calls[0]['user'].split('输入：',1)[1]);second=json.loads(calls[1]['user'].split('输入：',1)[1])
        assert first['claim']['text']==OLD and second['claims'][0]['text']==NEW
        assert first['evidence_catalog']==second['evidence_catalog'] and ''.join(r['text'] for r in first['evidence_catalog'])==QUOTE
        assert {r['n'] for r in first['evidence_catalog']}=={7} and '其它段落未核查。' not in json.dumps(first,ensure_ascii=False)
        assert 'Unrelated private window' not in calls[0]['user']+calls[1]['user']
        saved=session.SessionStore(store.dir).load(body['session_id'])['messages'][1]
        assert saved['content']==original['content'] and saved['sources']==original['sources'] and saved['claim_review']==report
        assert saved['claim_revision']==draft
        status=client.post('/api/chat/claim-review/status',json=body).json();assert status['revision']==draft and len(calls)==2
        response=client.post('/api/chat/claim-review/revision-export',json=dict(body,revision_id=draft['revision_id']))
        assert response.status_code==200 and OLD in response.text and NEW in response.text and QUOTE in response.text
        assert '其它段落未重新核查' in response.text and 'claim_review.revision' in response.text and len(calls)==2
        ev=draft['review']['evidence'][0];a,b=ev['quote_span'];assert QUOTE[a:b]==ev['quote'] and ev['source']['paper_id']=='fixture'


@pytest.mark.parametrize('mode',['unbound_cite','no_cite','same','malformed','duplicate','truncated','offline_generate'])
def test_invalid_generation_never_rechecks_or_saves(tmp_path,monkeypatch,mode):
    client,store,body,calls,original,_=setup(tmp_path,monkeypatch,mode)
    with client:
        result=revise(client,body)
        assert result['status']=='invalid' and len(calls)==1 and 'secret-error' not in str(result)
        saved=store.load(body['session_id'])['messages'][1];assert saved['content']==original['content'] and 'claim_revision' not in saved


@pytest.mark.parametrize('mode',['offline_review','invalid_review'])
def test_recheck_failure_saves_explicit_unknown_draft(tmp_path,monkeypatch,mode):
    client,store,body,calls,_,_=setup(tmp_path,monkeypatch,mode)
    with client:
        data=revise(client,body)
        assert data['status']=='ok' and data['revision']['review']['verdict']=='unknown' and len(calls)==2


@pytest.mark.parametrize('mode',['changed_answer','changed_report','invalid_report','changed_scope','deleted','edited'])
def test_model_results_cannot_write_after_binding_drift(tmp_path,monkeypatch,mode):
    client,store,body,calls,_,_=setup(tmp_path,monkeypatch,mode)
    with client:
        data=revise(client,body);assert data['status']=='changed' and len(calls)==2
        messages=(store.load(body['session_id']) or {}).get('messages',[])
        assert all('claim_revision' not in m for m in messages)


def test_storage_failure_is_not_persisted_or_exportable(tmp_path,monkeypatch):
    client,store,body,calls,_,_=setup(tmp_path,monkeypatch,'storage_error')
    with client:
        data=revise(client,body);assert data['status']=='storage_error' and len(calls)==2
        assert client.post('/api/chat/claim-review/revision-export',json=dict(body,revision_id=data['revision']['revision_id'])).status_code==409


@pytest.mark.parametrize('kind',['stale_report','bool_id','unknown','supported','not_scoped','multiple_papers'])
def test_ineligible_request_never_calls_model(tmp_path,monkeypatch,kind):
    client,store,body,calls,_,_=setup(tmp_path,monkeypatch)
    current=store.load(body['session_id']); m=current['messages'][1]
    if kind=='stale_report':body['report_id']='stale'
    if kind=='bool_id':body['claim_id']=True
    if kind in {'unknown','supported'}:m['claim_review']['entries'][0]['verdict']=kind
    if kind=='not_scoped':m['scoped']=False
    if kind=='multiple_papers':
        m['content']=m['content'].replace('[7]', '[7, 9]');body['expected']=session.message_snapshot(m)
        c=claim_review.prepare(m)[0][0];m['claim_review']['entries'][0].update(c)
        m['claim_review']['fingerprint']=session.message_fingerprint(m)
    store.save(current)
    with client:
        response=client.post('/api/chat/claim-review/revise',json=body)
        assert response.status_code in {400,409} and not calls and 'claim_revision' not in store.load(body['session_id'])['messages'][1]


def test_new_report_hides_old_revision_and_rejects_download(tmp_path,monkeypatch):
    client,store,body,calls,_,_=setup(tmp_path,monkeypatch)
    with client:
        draft=revise(client,body)['revision']
        current=store.load(body['session_id']);current['messages'][1]['claim_review']['report_id']='later';store.save(current)
        assert client.post('/api/chat/claim-review/status',json=body).json()['revision'] is None
        assert client.post('/api/chat/claim-review/revision-export',json=dict(body,revision_id=draft['revision_id'])).status_code==409 and len(calls)==2


def test_shared_busy_guard_prevents_overlapping_model_calls(tmp_path,monkeypatch):
    client,store,body,calls,_,_=setup(tmp_path,monkeypatch)
    key=(str(store.dir.resolve()),body['session_id'],body['index'])
    claim_review._running.add(key)
    try:
        with client:
            assert revise(client,body)['status']=='busy' and not calls
    finally:claim_review._running.discard(key)


def test_offline_generation_leaves_original_untouched(tmp_path,monkeypatch):
    client,store,body,calls,_,_=setup(tmp_path,monkeypatch)
    monkeypatch.setattr(chat,'build_llm_client',lambda:(None,'offline'))
    with client:
        assert revise(client,body)['status']=='unavailable' and not calls
        assert 'claim_revision' not in store.load(body['session_id'])['messages'][1]
