"""原文关系定位/合并、引用与身份漂移，不判理解准确率。"""
import copy
import pytest
from app.backend import method_relation_evidence as rel,export
from app.backend.citation_audit import audit_for_reply

Q='目标分布与actor update固定项如何衔接？乘子学习之后呢？'
RAW='A preceding partial clause.\n3.1\nTARGET CONSTRUCTION\nWe define the target over all conditional action densities, unrestricted by the policy family. The target combines high-value actions with proximity to the rollout policy. The critic and rollout policy stay ﬁxed within each actor update; updated controls are used to construct next target weights. The weights and entropy gaps are detached in their respective losses.'
TEXT='😀方法说明 [1]。'
def sources():return [dict(n=1,paper_id='fixture',chunk_id=10,section='Method',method_roles=['procedure'],snippet=RAW)]


def test_exact_original_definitions_and_whole_next_relation_merge_labels():
 ss=sources();before=copy.deepcopy(ss);r=rel.review_for_reply(TEXT,ss,Q,True)
 assert r['status']=='candidates' and len(r['entries'])==4 and not r['meaning_verified']
 assert r['entries'][0]['raw'].startswith('We define')
 fixed=next(e for e in r['entries'] if 'next_use' in e['kinds']);assert fixed['kinds']==['fixed_scope','next_use']
 assert 'critic and rollout' in fixed['raw'] and 'updated controls' in fixed['raw']
 for e in r['entries']:
  assert RAW[slice(*e['source_span'])]==e['raw'] and e['source_cited'] and e['citation_spans']==[[6,9]]
 assert rel.bound_report(r,TEXT,ss)==r and ss==before


@pytest.mark.parametrize('change',[
 lambda ss:ss.append(copy.deepcopy(ss[0])),lambda ss:ss[0].update(n=True),lambda ss:ss[0].update(paper_id=None),
 lambda ss:ss.append(dict(n=2,paper_id='other')),
])
def test_invalid_identity_is_unknown(change):
 ss=sources();change(ss);r=rel.review_for_reply(TEXT,ss,Q,True);assert r['status']=='unavailable' and not r['entries']


@pytest.mark.parametrize('extra',[
 dict(evidence_origin='summary_or_note'),dict(section='References'),dict(method_roles=[]),dict(snippet='`'+RAW+'`'),dict(chunk_id=0),
 dict(snippet='The target combines high-value actions with proximity to rollout'),
 dict(snippet=RAW,title=RAW),
])
def test_non_original_or_incomplete_relation_does_not_supply_quote(extra):
 ss=sources();ss[0].update(extra);assert not rel.review_for_reply(TEXT,ss,Q,True)['entries']


@pytest.mark.parametrize('change',[
 lambda r,ss:r.update(reply_chars=0),lambda r,ss:r['entries'][0].update(raw='forged'),
 lambda r,ss:r['entries'][0]['source_identity'].update(chunk_id=99),lambda r,ss:r['entries'][0].update(kinds=['next_use']),
 lambda r,ss:r['entries'][0].update(source_cited=False),lambda r,ss:ss[0].update(snippet='changed'),
 lambda r,ss:ss[0].update(method_roles=[]),lambda r,ss:r.update(meaning_verified=True),
])
def test_drift_cannot_export_bound_method_relationship(change):
 ss=sources();r=rel.review_for_reply(TEXT,ss,Q,True);change(r,ss);assert rel.bound_report(r,TEXT,ss) is None
 msg=dict(role='assistant',content=TEXT,sources=ss,citation_audit=dict(method_relation_evidence=r))
 assert '状态未知' in export.to_markdown(dict(messages=[msg]))


def test_gate_missing_independent_marker_budget_and_safe_export():
 ss=sources();assert rel.review_for_reply(TEXT,ss,'总结论文',True) is None
 assert rel.review_for_reply(TEXT,ss,Q,False) is None
 text='`[1]` [1](https://example.org)'
 r=rel.review_for_reply(text,ss,Q,True);assert all(not e['source_cited'] for e in r['entries'])
 ss[0]['snippet']=RAW.replace('We define','<img onerror=bad()> We define');r=rel.review_for_reply(TEXT,ss,Q,True)
 msg=dict(role='assistant',content=TEXT,sources=ss,citation_audit=dict(method_relation_evidence=r));html=export.to_html(dict(messages=[msg]));md=export.to_markdown(dict(messages=[msg]))
 assert '&lt;img' in html and '<img' not in html and TEXT in md
 ss[0]['snippet']='x'*6001;assert rel.review_for_reply(TEXT,ss,Q,True)['coverage']=='partial'
 assert rel.review_for_reply('x'*64001,ss,Q,True)['status']=='unavailable'


def test_live_audit_attaches_report_and_unavailable_leg_keeps_original_audit(monkeypatch):
 report=audit_for_reply(TEXT,sources(),question=Q,scoped=True);assert report['method_relation_evidence']['status']=='candidates'
 monkeypatch.setattr(rel,'review_for_reply',lambda *args:(_ for _ in ()).throw(OSError('private/path')))
 report=audit_for_reply(TEXT,sources(),question=Q,scoped=True)
 assert report['status']=='resolved' and report['method_relation_evidence']['status']=='unavailable' and 'private/path' not in str(report)


@pytest.mark.parametrize('path',['/chat','/api/chat/stream'])
@pytest.mark.parametrize('reply',[TEXT,'😀方法说明 [1,1]。'])
def test_actual_chat_api_saves_relation_card_and_reopens_same_source_report(path,reply,tmp_path,monkeypatch):
 import json,sqlite3
 from fastapi import FastAPI
 from fastapi.testclient import TestClient
 from db.indexer.paper_schema import init_db
 from app.backend import chat,session
 monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
 db=tmp_path/'papers.db';con=sqlite3.connect(db);init_db(con);con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('fixture','Fixture method'));con.commit();con.close()
 store=session.SessionStore(tmp_path/'sessions');monkeypatch.setattr(session,'_store',store);monkeypatch.setattr(chat,'get_store',lambda:store);monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
 ss=sources();monkeypatch.setattr(chat,'retrieve_sources_detailed',lambda *a,**kw:(copy.deepcopy(ss),{'state':chat.RETR_OK,'scoped':True,'method_lookup':{'state':'used'}}));monkeypatch.setattr(chat,'build_skill_catalog_prompt',lambda:'')
 calls=[]
 class Client:
  model='controlled-card-fixture'
  def chat_full(self,*a,**kw):calls.append('sync');return dict(text=reply,thinking='',truncated=False)
  def iter_chat_full(self,*a,**kw):calls.append('stream');yield dict(text=reply);yield dict(done=True,completion_observed=True,truncated=False)
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
 api=FastAPI();chat.register_chat_routes(api);session.register_session_routes(api);client=TestClient(api)
 response=client.post(path,json=dict(message=Q,paper_id='fixture',thinking='off',web_search=False));assert response.status_code==200
 data=response.json() if path=='/chat' else next(json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ') and json.loads(line[6:])['type']=='done')
 msg=data['session']['messages'][-1];assert msg['content']==reply and msg['sources']==ss and len(calls)==1
 card=msg['citation_audit']['method_relation_evidence'];assert card['status']=='candidates' and len(card['entries'])==4 and not card['meaning_verified']
 reopened=session.SessionStore(store.dir).load(data['session']['id'])['messages'][-1];assert reopened['citation_audit']==msg['citation_audit'] and reopened['content']==reply
 assert '方法关系原文回看' in export.to_markdown(dict(messages=[reopened]))
