"""实际手动复核HTTP/来源选择/数值守卫/保存导出，模型为受控建议。"""
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat,claim_review,session

QUOTE='Accuracy was 12% on the held-out dataset.'

def setup_case(tmp_path,monkeypatch,text='准确率为12% [1,3]。',sources=None):
 store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];store.append_message(sid,'user','实验结果是什么？')
 data=sources if sources is not None else [dict(n=n,paper_id='paper',chunk_id=n,snippet=QUOTE,title='Study') for n in (1,3)]
 saved=store.append_message(sid,'assistant',text,sources=data);message=saved['messages'][-1];body=dict(session_id=sid,index=1,expected=session.message_snapshot(message));calls=[]
 class Model:
  model='controlled fixture'
  def chat_full(self,**kw):
   payload=json.loads(kw['user'].split('输入：',1)[1]);calls.append(payload)
   return dict(text=json.dumps(dict(items=[dict(id=c['id'],verdict='supported',reason='受控模型声明支持，程序仍需检查原字和数值',evidence=[dict(n=n,quote=QUOTE) for n in c['citations']],parts=[dict(text=c['text'],verdict='supported',reason='受控模型建议',evidence=list(range(1,len(c['citations'])+1)))]) for c in payload['claims']]),ensure_ascii=False))
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Model(),''));monkeypatch.setattr(claim_review,'get_store',lambda:store)
 api=FastAPI();claim_review.register_claim_review_routes(api)
 return TestClient(api),store,body,calls,message

@pytest.mark.parametrize('marker',['[1,3]','[1，3]','[1、3]','[ 1, 3 ]','[1,1]','[1][3]'])
def test_grouped_actual_http_review_calls_model_with_all_and_only_original_sources(tmp_path,monkeypatch,marker):
 text='😀 准确率为12% '+marker+'。';client,store,body,calls,message=setup_case(tmp_path,monkeypatch,text)
 assert client.post('/api/chat/claim-review/status',json=body).json()['report'] is None and not calls
 result=client.post('/api/chat/claim-review/run',json=body).json();assert result['status']=='ok';report=result['report']
 assert len(calls)==1 and calls[0]['claims'][0]['text']==text
 expected=[1] if marker=='[1,1]' else [1,3]
 assert calls[0]['claims'][0]['citations']==expected and sorted(s['n'] for s in calls[0]['sources'])==expected
 entry=report['entries'][0];assert entry['text']==text and entry['verdict']=='supported'
 assert entry['number_check']['state']=='values_found' and [v['raw'] for v in entry['number_check']['values']]==['12%']
 a,b=entry['number_check']['values'][0]['span'];assert text[a:b]=='12%'
 assert report['model_reviewed']==1 and '未认证' in report['scope']
 saved=session.SessionStore(store.dir).load(body['session_id'])['messages'][-1];assert saved['content']==text and saved['sources']==message['sources'] and saved['claim_review']==report
 exported=client.post('/api/chat/claim-review/export',json=dict(body,report_id=report['report_id']));assert exported.status_code==200 and QUOTE in exported.text and text in exported.text

@pytest.mark.parametrize('marker',['[1,,3]','[1-3]','[0,1]','[1,2,3,4,5,6,7,8,9]'])
def test_bad_groups_do_not_call_model_or_invent_partial_sources(tmp_path,monkeypatch,marker):
 client,_,body,calls,_=setup_case(tmp_path,monkeypatch,'准确率为12% '+marker+'。')
 report=client.post('/api/chat/claim-review/run',json=body).json()['report']
 assert not calls and report['model_reviewed']==0 and report['entries'][0]['verdict']=='unknown'
 assert report['entries'][0]['citations']==[] and report['entries'][0]['reason']

@pytest.mark.parametrize('data',[[dict(n=1,paper_id='p',snippet=QUOTE)],[dict(n=1,paper_id='p',snippet=QUOTE),dict(n=3,paper_id='p',snippet='')],[dict(n=1,paper_id='p',snippet=QUOTE)]*2+[dict(n=3,paper_id='p',snippet=QUOTE)]])
def test_missing_empty_or_duplicate_group_member_blocks_whole_claim(tmp_path,monkeypatch,data):
 client,_,body,calls,_=setup_case(tmp_path,monkeypatch,sources=data)
 report=client.post('/api/chat/claim-review/run',json=body).json()['report'];assert not calls and report['entries'][0]['verdict']=='unknown'

def test_grouped_citations_never_hide_actual_wrong_value(tmp_path,monkeypatch):
 client,_,body,calls,_=setup_case(tmp_path,monkeypatch,'😀 准确率为99.9% [1,3]。')
 report=client.post('/api/chat/claim-review/run',json=body).json()['report'];assert len(calls)==1
 entry=report['entries'][0];assert entry['verdict']=='insufficient' and [n['raw'] for n in entry['number_check']['missing']]==['99.9%']
 a,b=entry['number_check']['missing'][0]['span'];assert entry['text'][a:b]=='99.9%'

def test_fences_and_links_not_promoted_to_model_claims(tmp_path,monkeypatch):
 client,_,body,calls,_=setup_case(tmp_path,monkeypatch,'`准确率12% [1,3]`\n[结果 [1,3]](https://example.org)')
 report=client.post('/api/chat/claim-review/run',json=body).json()['report'];assert not calls and report['model_reviewed']==0


def test_numeric_group_in_inline_code_is_not_masked_as_real_citation(tmp_path,monkeypatch):
 text='数组`[1,3]`被声称为准确率12%的依据 [1,3]。'
 client,_,body,calls,_=setup_case(tmp_path,monkeypatch,text)
 report=client.post('/api/chat/claim-review/run',json=body).json()['report'];assert calls
 entry=report['entries'][0]
 assert entry['verdict']=='insufficient' and entry['number_check']['unparsed']==['1,3']


def test_whitespace_candidates_survive_real_http_history_and_export_with_original_text(tmp_path,monkeypatch):
 raw='😀 Accuracy was\n12% on the held-out dataset.'
 data=[dict(n=n,paper_id='p',chunk_id=n,snippet=raw) for n in (1,3)]
 client,store,body,calls,message=setup_case(tmp_path,monkeypatch,sources=data)
 result=client.post('/api/chat/claim-review/run',json=body).json();entry=result['report']['entries'][0]
 assert calls and entry['verdict']=='supported' and entry['warnings']
 for ev in entry['evidence']:
  assert ev['quote_match']=='whitespace_candidate' and ev['model_quote']==QUOTE
  a,b=ev['quote_span'];assert raw[a:b]==ev['quote'] and '\n' in ev['quote']
 saved=store.load(body['session_id'])['messages'][1];assert saved['content']==message['content'] and saved['sources']==message['sources']
 exported=client.post('/api/chat/claim-review/export',json=dict(body,report_id=result['report']['report_id']))
 assert exported.status_code==200 and '原文空白候选' in exported.text and '未逐字复制' in exported.text and 'Accuracy was\n12%' in exported.text
