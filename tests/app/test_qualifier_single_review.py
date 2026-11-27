"""限定提示只定位到快照中的唯一原句；点击才发该句实际引用源。"""
import copy,json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat,claim_review as review,session
from app.backend.citation_audit import audit_for_reply

TEXT='😀GRPO无价值函数，回报相同时梯度为零 [4]。另一事实 [5]。'
RAW='Without a learned value function, GRPO cannot identify earlier credit. If returns coincide, the group supplies no task gradient.'

@pytest.fixture
def setup(tmp_path,monkeypatch,request):
 text=getattr(request,'param',TEXT)
 store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id']
 sources=[dict(n=4,paper_id='fixture',chunk_id=40,method_roles=['procedure'],snippet=RAW),dict(n=5,paper_id='fixture',chunk_id=50,snippet='UNSENT_OTHER_STATEMENT')]
 audit=audit_for_reply(text,sources,question='方法如何工作？',scoped=True)
 store.append_message(sid,'user','方法如何工作？');store.append_message(sid,'assistant',text,sources=sources,scoped=True,citation_audit=audit)
 m=store.load(sid)['messages'][1];span=next(e['span'] for e in audit['qualifier_review']['entries'] if e['kind']=='task_gradient')
 body=dict(session_id=sid,index=1,expected=session.message_snapshot(m),qualifier_span=span)
 monkeypatch.setattr(review,'get_store',lambda:store);calls=[]
 class Model:
  model='controlled-single-review'
  def chat_full(self,**kw):
   calls.append(kw);p=json.loads(kw['user'].split('输入：',1)[1]);c=p['claims'][0]
   assert len(p['claims'])==1 and {e['n'] for e in p['evidence_catalog']}=={4}
   assert 'UNSENT_OTHER_STATEMENT' not in kw['user'] and '另一事实' not in kw['user']
   if 'claim_units' in p:
    i=dict(id=c['id'],unit_reviews=[dict(part_id=u['part_id'],verdict='supported',reason='受控建议',evidence=['e1']) for u in p['claim_units']])
   else:i=dict(id=c['id'],verdict='supported',reason='受控模型建议，不作科学认证',parts=[dict(text=c['text'],verdict='supported',reason='受控建议',evidence=['e1'])])
   return dict(text=json.dumps(dict(items=[i]),ensure_ascii=False))
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Model(),''));api=FastAPI();review.register_claim_review_routes(api)
 return TestClient(api),store,body,calls,m


@pytest.mark.parametrize('setup',[TEXT,'😀GRPO无学习价值函数，回报相同时无梯度 [4]。另一事实 [5]。'],indirect=True)
def test_http_click_selects_one_actual_sentence_and_keeps_original_hints(setup):
 client,store,body,calls,m=setup
 assert client.post('/api/chat/claim-review/status',json={k:v for k,v in body.items() if k!='qualifier_span'}).status_code==200 and not calls
 res=client.post('/api/chat/claim-review/qualifier-run',json=body);assert res.status_code==200
 r=res.json()['report'];assert len(calls)==1 and r['coverage']['selection']['locator']=='saved_qualifier_span'
 assert r['coverage']['selection']['qualifier_span']==body['qualifier_span']
 assert r['entries'][0]['verdict']=='unknown' and r['entries'][1]['verdict']=='unknown'
 assert r['entries'][0]['model_verdict']=='supported' and r['entries'][0]['scope_review']['state']=='pending'
 assert r['entries'][0]['parts'] and all(p['verdict']=='supported' for p in r['entries'][0]['parts'])
 saved=store.load(body['session_id'])['messages'][1];assert saved['content']==m['content'] and saved['sources']==m['sources']
 assert saved['citation_audit']['qualifier_review']==m['citation_audit']['qualifier_review'] # 模型支持建议不清除有限提示
 assert session.SessionStore(store.dir).load(body['session_id'])['messages'][1]['claim_review']==r
 status=client.post('/api/chat/claim-review/status',json=body).json();assert status['report']==r and len(calls)==1
 exported=client.post('/api/chat/claim-review/export',json=dict(body,report_id=r['report_id']))
 assert exported.status_code==200 and '限定范围仍待核实' in exported.text and RAW in exported.text and len(calls)==1


@pytest.mark.parametrize('span',[None,[],[True,4],[-1,4],[0,100000],[1,2],[2,1]])
def test_invalid_or_unstored_pointer_never_calls_model(setup,span):
 client,_,body,calls,_=setup;assert client.post('/api/chat/claim-review/qualifier-run',json=dict(body,qualifier_span=span)).status_code==400 and not calls


def test_conflicting_id_and_span_is_rejected_before_model(setup):
 client,_,body,calls,_=setup;assert client.post('/api/chat/claim-review/qualifier-run',json=dict(body,claim_id=1)).status_code==400 and not calls


@pytest.mark.parametrize('change',[
 lambda m:m.update(scoped=False),lambda m:m['citation_audit'].pop('qualifier_review'),
 lambda m:m['citation_audit']['qualifier_review'].update(reply_chars=0),
 lambda m:m['sources'][0].update(chunk_id=99),
 lambda m:m['sources'][0].update(snippet='changed'),
 lambda m:m['citation_audit']['qualifier_review']['entries'].append(copy.deepcopy(m['citation_audit']['qualifier_review']['entries'][0])),
])
def test_changed_hint_or_source_unknown_even_with_current_snapshot(setup,change):
 client,store,body,calls,_=setup;s=store.load(body['session_id']);change(s['messages'][1]);store.save(s)
 body=dict(body,expected=session.message_snapshot(s['messages'][1]));res=client.post('/api/chat/claim-review/qualifier-run',json=body)
 assert res.status_code==400 and not calls


def test_stale_body_does_not_target_replacement_answer(setup):
 client,store,body,calls,_=setup;s=store.load(body['session_id']);s['messages'][1]['content']='替换后的回复';store.save(s)
 assert client.post('/api/chat/claim-review/qualifier-run',json=body).status_code==409 and not calls


def test_pointer_outside_prepared_budget_is_not_mapped_to_nearby_claim(setup):
 _,_,body,_,m=setup;entries,_,_=review.prepare(m)
 with pytest.raises(ValueError):review.select_claim(body,m,entries[1:])


def test_direct_manual_id_path_retains_existing_selection(setup):
 client,_,body,calls,_=setup;plain={k:v for k,v in body.items() if k!='qualifier_span'}
 res=client.post('/api/chat/claim-review/run',json=dict(plain,claim_id=1)).json()
 assert res['report']['coverage']['selection']['claim_id']==1 and 'locator' not in res['report']['coverage']['selection'] and len(calls)==1


def test_dedicated_route_never_defaults_to_whole_reply(setup):
 client,_,body,calls,_=setup;plain={k:v for k,v in body.items() if k!='qualifier_span'}
 assert client.post('/api/chat/claim-review/qualifier-run',json=plain).status_code==400 and not calls


def prepare_draft(setup,monkeypatch):
 client,store,body,calls,m=setup;r=client.post('/api/chat/claim-review/qualifier-run',json=body).json()['report'];native=[]
 class DraftModel:
  model='controlled-edit-draft-no-inference'
  callback=None
  def chat_full(self,**kw):
   native.append(kw);p=json.loads(kw['user'].split('输入：',1)[1]);assert {e['n'] for e in p['evidence_catalog']}=={4}
   if len(native)==1:
    assert len(p['patch_targets'])==2 and p['review_advice']['verdict']=='unknown'
    assert p['review_advice']['parts'] and all(part['verdict']=='supported' for part in p['review_advice']['parts'])
    if self.callback:self.callback()
    return dict(text=json.dumps(dict(replacements=[dict(target_id='t1',text='没有学得价值函数'),dict(target_id='t2',text='任务梯度为零')]),ensure_ascii=False))
   assert 'claim_units' in p
   return dict(text=json.dumps(dict(items=[dict(id=p['claims'][0]['id'],unit_reviews=[dict(part_id=u['part_id'],verdict='supported',reason='受控建议，不作科学认证',evidence=['e1']) for u in p['claim_units']])]),ensure_ascii=False))
 model=DraftModel();monkeypatch.setattr(chat,'build_llm_client',lambda:(model,''))
 return client,store,dict(body,report_id=r['report_id']),native,model,m,r

def test_user_edit_can_preserve_qualifier_after_supported_advice_without_mutating_report(setup,monkeypatch):
 client,store,body,calls,_,m,r=prepare_draft(setup,monkeypatch)
 old={k:v for k,v in body.items() if k!='qualifier_span'}
 assert client.post('/api/chat/claim-review/revise',json=dict(old,claim_id=1)).status_code==400 and not calls
 assert client.post('/api/chat/claim-review/revise',json=body).status_code==400 and not calls
 res=client.post('/api/chat/claim-review/qualifier-revise',json=body).json();assert res['status']=='ok' and len(calls)==2
 d=res['revision'];assert d['mode']=='preserve_qualifier' and d['review']['prompt_id']=='claim_review.single_indexed'
 saved=store.load(body['session_id'])['messages'][1];assert saved['content']==m['content'] and saved['citation_audit']==m['citation_audit'] and saved['claim_review']==r
 status=client.post('/api/chat/claim-review/status',json=body).json();assert status['revision']==d
 exported=client.post('/api/chat/claim-review/revision-export',json=dict(body,revision_id=d['revision_id']));assert exported.status_code==200 and '不预判原句科学错误' in exported.text
 assert session.SessionStore(store.dir).load(body['session_id'])['messages'][1]['claim_revision']==d

@pytest.mark.parametrize('change',[lambda b:b.update(report_id='stale'),lambda b:b.update(claim_id=1),lambda b:b.update(qualifier_span=[0,1])])
def test_edit_bad_locator_or_report_never_invokes_model(setup,monkeypatch,change):
 client,_,body,calls,_,_,_=prepare_draft(setup,monkeypatch);change(body);res=client.post('/api/chat/claim-review/qualifier-revise',json=body);assert res.status_code in (400,409) and not calls

def test_hint_changed_during_edit_is_rechecked_inside_revision_transaction(setup,monkeypatch):
 client,store,body,calls,model,_,_=prepare_draft(setup,monkeypatch)
 def change():
  s=store.load(body['session_id']);s['messages'][1]['citation_audit']['qualifier_review']['reply_chars']=0;store.save(s)
 model.callback=change
 res=client.post('/api/chat/claim-review/qualifier-revise',json=body).json();assert res['status']=='changed' and len(calls)==2 and 'claim_revision' not in store.load(body['session_id'])['messages'][1]



def test_targeted_draft_retains_original_context_and_bound_patch_records(setup,monkeypatch):
 client,store,body,calls,_,m,_=prepare_draft(setup,monkeypatch)
 d=client.post('/api/chat/claim-review/qualifier-revise',json=body).json()['revision']
 assert d['proposed_text']=='😀GRPO没有学得价值函数，回报相同时任务梯度为零 [4]。'
 assert d['proposed_answer']=='😀GRPO没有学得价值函数，回报相同时任务梯度为零 [4]。另一事实 [5]。'
 assert d['patch_protocol']=='v1' and [t['text'] for t in d['patch_targets']]==['无价值函数','梯度为零']
 assert len(calls)==2 and d['review']['text']==d['proposed_text']
 # 点击目标仍有效，但另一个编辑目标失效，不能显示或复活旧草稿。
 s=store.load(body['session_id']);row=next(e for e in s['messages'][1]['citation_audit']['qualifier_review']['entries'] if e['kind']=='learned_value');row['claim']='已改变';store.save(s)
 status=client.post('/api/chat/claim-review/status',json=body).json();assert not status.get('revision')


def test_other_target_changed_during_generation_rejects_save(setup,monkeypatch):
 client,store,body,calls,model,_,_=prepare_draft(setup,monkeypatch)
 def change():
  s=store.load(body['session_id']);row=next(e for e in s['messages'][1]['citation_audit']['qualifier_review']['entries'] if e['kind']=='learned_value');row['claim']='已改变';store.save(s)
 model.callback=change
 result=client.post('/api/chat/claim-review/qualifier-revise',json=body).json()
 assert result['status']=='changed' and len(calls)==2 and 'claim_revision' not in store.load(body['session_id'])['messages'][1]


@pytest.mark.parametrize('output',[dict(text='{"text":"整句 [4]。"}'),dict(text='{"replacements":[]}'),dict(text='{"replacements":[{"target_id":"t1","text":"范围 [99]"},{"target_id":"t2","text":"任务梯度为零"}]}')])
def test_invalid_patch_never_checks_or_saves_a_composed_guess(setup,monkeypatch,output):
 client,store,body,_,_,_,_=prepare_draft(setup,monkeypatch);calls=[]
 class InvalidModel:
  def chat_full(self,**kw):calls.append(kw);return output
 monkeypatch.setattr(chat,'build_llm_client',lambda:(InvalidModel(),''))
 res=client.post('/api/chat/claim-review/qualifier-revise',json=body).json()
 assert res['status']=='invalid' and len(calls)==1 and 'claim_revision' not in store.load(body['session_id'])['messages'][1]


def test_revised_sentence_with_remaining_literal_scope_is_still_pending(setup,monkeypatch):
 client,store,body,calls,model,_,_=prepare_draft(setup,monkeypatch)
 original=model.chat_full
 def keep_one(**kw):
  output=original(**kw)
  if len(calls)==1:
   payload=json.loads(output['text']);payload['replacements'][0]['text']='没有价值函数'
   output=dict(text=json.dumps(payload,ensure_ascii=False))
  return output
 model.chat_full=keep_one
 result=client.post('/api/chat/claim-review/qualifier-revise',json=body).json()
 assert result['status']=='ok' and len(calls)==2
 d=result['revision'];assert d['review']['verdict']=='unknown' and d['review']['model_verdict']=='supported'
 assert d['review']['scope_review']['state']=='pending'
 assert all(p['verdict']=='supported' for p in d['review']['parts'])
 exported=client.post('/api/chat/claim-review/revision-export',json=dict(body,revision_id=d['revision_id']))
 assert exported.status_code==200 and '限定范围仍待核实' in exported.text and RAW in exported.text
