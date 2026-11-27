"""逐句核查的完整数字组、句后绑定和旧报告分句身份。"""
import copy,json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat,claim_review as review,session


def message(text):
    return dict(role='assistant',content=text,sources=[dict(n=n,paper_id='fixture',chunk_id=n,snippet=f'Original evidence {n}.') for n in (1,2,3,4,9)],scoped=True)


@pytest.mark.parametrize('text,expected',[
 ('结论 [1][2,3]。',[[1,2,3]]),
 ('结论。 [1,2] 后续。 [3]',[[1,2],[3]]),
 ('Claim. [1,2][3] Next claim. [4]',[[1,2,3],[4]]),
 ('结论[1, 2][3，4]。',[[1,2,3,4]]),
 ('结论。 [1,2]\n下一句。 [3]',[[1,2],[3]]),
 ('结论。\n[1,2]',[[],[1,2]]),
])
def test_groups_remain_with_exact_claim(text,expected):
    entries,sources,cov=review.prepare(message(text))
    assert [c['citations'] for c in entries]==expected
    assert cov['claim_partition_version']==2
    assert all(c['text']==text[slice(*c['span'])] for c in entries)
    for c in entries:
        for a,b in c['citation_spans']:
            assert c['text'][a:b].startswith('[')
    assert set(sources)=={n for ns in expected for n in ns}


@pytest.mark.parametrize('literal',[
 '`[9]`', '[9](https://example.test)', '[9][ref]', '$x=[9]$', r'\(x=[9]\)',
 r'\begin{aligned}x=[9].\\y=2\end{aligned}',
])
def test_protected_regions_are_not_claim_sources(literal):
    text='公式 '+literal+' 得到结论。 [1,2]'
    entries,sources,_=review.prepare(message(text))
    assert len(entries)==1 and entries[0]['citations']==[1,2] and set(sources)=={1,2}
    assert entries[0]['text']==text


@pytest.mark.parametrize('group',['[1-2]','[1,2,3,4,5,6,7,8,9]','[0,1]','[1\\,2]'])
def test_invalid_group_is_not_partially_repaired(group):
    text='结论。 '+group
    entries,sources,_=review.prepare(message(text))
    assert len(entries)==1 and entries[0]['citations']==[] and entries[0]['reason']
    assert not sources and entries[0]['text']==text


def test_legacy_report_preserves_partition_until_whole_rerun():
    m=message('结论。 [1,2] 另一句 [3]。')
    old,_,_=review.prepare(m,partition_version=1)
    m['claim_review']=dict(fingerprint=session.message_fingerprint(m),entries=copy.deepcopy(old))
    assert review.prepare(m)[0]==old
    assert old[0]['text']=='结论。' and old[0]['citations']==[]
    assert review.prepare(m,partition_version=2)[0][0]['citations']==[1,2]
    m['claim_review']['claim_partition_version']=True
    with pytest.raises(ValueError,match='分句版本'):review.prepare(m)
    assert len(review.prepare(m,partition_version=2)[0])==2


def test_review_sends_actual_group_sources_and_persists_version(tmp_path,monkeypatch):
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id']
    m=message('结论。 [1,2][3]');store.append_message(sid,'user','请核对。')
    saved=store.append_message(sid,'assistant',m['content'],sources=m['sources'],extra={'scoped':True})
    expected=session.message_snapshot(saved['messages'][1]);calls=[]
    class Model:
        model='controlled-fixture'
        def chat_full(self,**kw):
            calls.append(kw)
            for n in (1,2,3):assert f'Original evidence {n}.' in kw['user']
            assert 'Original evidence 9.' not in kw['user'] and 'Original evidence 4.' not in kw['user']
            return dict(text='invalid controlled model response')
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Model(),''));monkeypatch.setattr(session,'_store',store)
    app=FastAPI();review.register_claim_review_routes(app);client=TestClient(app)
    body=dict(session_id=sid,index=1,expected=expected)
    preview=client.post('/api/chat/claim-review/status',json=body).json()['preview']
    assert len(preview['entries'])==1 and preview['entries'][0]['citations']==[1,2,3] and not calls
    report=client.post('/api/chat/claim-review/run',json=body).json()['report']
    assert report['claim_partition_version']==2 and len(report['entries'])==1
    assert report['entries'][0]['verdict']=='unknown' and len(calls)==1
    reopened=session.SessionStore(store.dir).load(sid)['messages'][1]
    assert reopened['content']==m['content'] and reopened['sources']==m['sources']
    assert reopened['claim_review']==report
    assert client.post('/api/chat/claim-review/status',json=body).json()['report']==report and len(calls)==1
    exported=client.post('/api/chat/claim-review/export',json=dict(body,report_id=report['report_id']))
    assert exported.status_code==200 and m['content'] in exported.text and 'claim_partition_version' in exported.text


@pytest.mark.parametrize('single',[True,False])
def test_bound_legacy_single_keeps_identity_whole_review_migrates(tmp_path,monkeypatch,single):
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];m=message('结论。 [1,2] 另一句 [3]。')
    store.append_message(sid,'user','请核查。');saved=store.append_message(sid,'assistant',m['content'],sources=m['sources'],extra={'scoped':True})
    m=saved['messages'][1];fp=session.message_fingerprint(m);old,_,cov=review.prepare(m,partition_version=1)
    prior=dict(version=1,report_id='legacy',created_at='fixture',fingerprint=fp,scope=review.SCOPE,coverage=cov,entries=[dict(c,verdict='unknown',evidence=[]) for c in old],state='unknown',model_reviewed=0)
    store.set_message_review(sid,1,fp,prior);calls=[]
    class Model:
        model='controlled-fixture'
        def chat_full(self,**kw):calls.append(kw);return dict(text='invalid controlled response')
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Model(),''));monkeypatch.setattr(session,'_store',store)
    app=FastAPI();review.register_claim_review_routes(app);client=TestClient(app)
    body=dict(session_id=sid,index=1,expected=session.message_snapshot(m))
    status=client.post('/api/chat/claim-review/status',json=body).json()
    assert status['report']==prior and not calls
    assert client.post('/api/chat/claim-review/export',json=dict(body,report_id='legacy')).status_code==200 and not calls
    if single:body['claim_id']=2
    report=client.post('/api/chat/claim-review/run',json=body).json()['report']
    assert report['claim_partition_version']==(1 if single else 2) and len(calls)==1
    if single:
        assert report['entries'][1]['text']==old[1]['text']
        assert report['entries'][1]['citations']==[1,2,3]
    else:
        assert report['entries'][0]['text']=='结论。 [1,2]' and report['entries'][0]['citations']==[1,2]
        assert report['entries'][1]['citations']==[3]
    assert session.SessionStore(store.dir).load(sid)['messages'][1]['claim_review']==report


def test_unbound_old_report_does_not_control_new_partition():
    m=message('结论。 [1,2]');m['claim_review']=dict(fingerprint='stale',claim_partition_version=999)
    entries,_,cov=review.prepare(m)
    assert cov['claim_partition_version']==2 and len(entries)==1 and entries[0]['citations']==[1,2]
