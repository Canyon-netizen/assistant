"""明确PDF字段的原句/编号/存储归属，不能当作科学支持认证。"""
import copy,json,asyncio
import pytest
from app.backend import citation_audit,field_attribution as mod,chat,session

TEXT='依据片段 [7]（PDF 第13页，表9）及 [8] 中的坐标组织候选数据。'

def sources():
 t=dict(page=13,table=9,state='coordinate_consistent',caption='Table 9: original caption.',text='machine table',
  columns=[dict(id=1,headers=[dict(text='Accuracy')])],rows=[dict(label=dict(text='Variant'),cells=[dict(column=1,text='17.2')])])
 return [dict(n=7,paper_id='paper',snippet='original',pdf_tables=[t]),dict(n=8,paper_id='paper',snippet='adjacent numeric text')]

def test_unquoted_field_claim_does_not_borrow_nearby_source():
 before=sources();data=copy.deepcopy(before);r=citation_audit.audit_for_reply(TEXT,data)
 assert r['status']=='resolved' and r['quote_attribution']['entries']==[]
 f=r['field_attribution'];entry=next(e for e in f['entries'] if e['field']=='pdf_coordinates')
 assert entry['cited_numbers']==[8] and entry['checks'][0]['state']=='not_recorded'
 assert TEXT[slice(*entry['span'])]==entry['claim'] and f['status']=='needs_review'
 assert next(e for e in f['entries'] if e['field']=='pdf_page')['checks'][0]['state']=='recorded'
 assert data==before and f['source_fields'][0]['tables'][0]['table']==9

@pytest.mark.parametrize('text', ['[7] PDF坐标候选。','PDF坐标候选来自[7]。','PDF表标题见 [7]。','[7] PDF p.13。','[7] PDF13页。'])
def test_explicit_field_forms_only_record_presence(text):
 r=mod.audit_for_reply(text,sources())
 assert r['status']=='recorded_fields_only' and r['attention']==0
 assert '未认证' in r['scope'] and r['entries'][0]['checks'][0]['state']=='recorded'


def test_dynamic_numbers_and_changed_page_not_hardcoded():
 data=sources();data[0]['n']=24;data[1]['n']=49;data[0]['pdf_tables'][0].update(page=21,table=5)
 r=mod.audit_for_reply('[24] PDF21页，表5的坐标候选；[49] PDF标题。',data)
 assert r['entries'][0]['checks'][0]['state']=='recorded'
 assert r['entries'][-1]['checks'][0]['state']=='not_recorded'
 mismatch=mod.audit_for_reply('[24] PDF13页。',data)
 assert mismatch['entries'][0]['checks'][0]['state']=='different_recorded_location'

@pytest.mark.parametrize('text', ['[8] 没有PDF坐标候选。','[8] PDF标题未保存。','[8] 是否有坐标候选？','若 [8] 有PDF坐标候选，则需核对。','[8] 可能提供PDF坐标候选。','不要把[8]的坐标候选当作原文。'])
def test_negative_question_and_hypothesis_remain_unassessed(text):
 r=mod.audit_for_reply(text,sources());assert r['entries'] and r['entries'][0]['state']=='not_assessed'
 assert r['attention']==0 and r['status']=='not_checked'

@pytest.mark.parametrize('text',['```text\n[8] PDF坐标候选\n```','`[8] PDF坐标候选`','“[8] PDF坐标候选”','> [8] PDF坐标候选','[PDF坐标候选](https://example.test)'])
def test_code_quotation_blockquote_or_links_are_not_assertions(text):
 assert mod.audit_for_reply(text,sources())['entries']==[]


def test_uncited_or_prior_sentence_does_not_auto_assign_owner():
 r=mod.audit_for_reply('[7]说明其它信息。PDF坐标候选。',sources())
 assert r['entries'][0]['state']=='uncited' and r['entries'][0]['cited_numbers']==[]
 assert r['attention']==1
 r=mod.audit_for_reply('[7][8] PDF坐标候选。',sources())
 assert [c['state'] for c in r['entries'][0]['checks']]==['recorded','not_recorded']

@pytest.mark.parametrize('change',[
 lambda s:s.append(copy.deepcopy(s[1])),lambda s:s[1].update(paper_id=''),
 lambda s:s[1].update(pdf_tables='invalid'),lambda s:s[1].update(pdf_tables=[{}]),
])
def test_missing_bad_or_duplicate_identity_is_unknown(change):
 data=sources();change(data);r=mod.audit_for_reply('[8] PDF坐标候选。',data)
 assert r['entries'][0]['checks'][0]['state']=='unknown' and r['attention']==1


def test_original_unicode_spans_ambiguous_table_and_processing_caps(monkeypatch):
 text='𝛼 [7] PDF13页。';r=mod.audit_for_reply(text,sources());e=r['entries'][0]
 assert text[slice(*e['span'])]==e['claim']
 assert mod.audit_for_reply('[7] 表9与表4的PDF坐标候选。',sources())['entries'][0]['state']=='not_assessed'
 monkeypatch.setattr(mod,'MAX_ENTRIES',1)
 r=mod.audit_for_reply('[8] PDF坐标候选。\n[8] PDF标题。',sources())
 assert r['coverage']=='partial' and r['entries_omitted']==1
 monkeypatch.setattr(mod,'MAX_CATALOG_CHARS',1)
 r=mod.audit_for_reply('[7] PDF坐标候选。',sources())
 assert r['entries'][0]['checks'][0]['state']=='unknown' and r['coverage']=='partial'


def test_exception_keeps_other_reports_and_does_not_expose_private_paths(monkeypatch):
 monkeypatch.setattr(mod,'audit_for_reply',lambda *a:(_ for _ in ()).throw(OSError('private/path')))
 r=citation_audit.audit_for_reply('[7] PDF坐标候选。',sources())
 assert r['status']=='resolved' and r['field_attribution']['status']=='unavailable'
 assert 'private/path' not in json.dumps(r)

@pytest.mark.parametrize('mode',['send','edit','sse'])
def test_actual_generation_and_history_preserve_original_reply_and_fields(tmp_path,monkeypatch,mode):
 store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];data=sources()
 monkeypatch.setattr(chat,'get_store',lambda:store)
 monkeypatch.setattr(chat,'retrieve_sources_detailed',lambda *a,**k:(data,dict(state='ok',scoped=True)))
 class Client:
  def chat_full(self,*a,**kw):return dict(text=TEXT)
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
 if mode=='send':chat.send_message(sid,'核对表9。')
 elif mode=='edit':store.append_message(sid,'user','prior');chat.edit_and_regenerate(sid,0,'核对表9。')
 else:
  monkeypatch.setattr(chat,'iter_reply_deltas',lambda *a,**kw:iter([dict(text=TEXT)]))
  async def run():return [json.loads(e.decode()[6:]) async for e in chat.stream_chat_response(sid,'核对表9。',paper_id='paper',web_search=False)]
  assert next(e for e in asyncio.run(run()) if e['type']=='done')['error'] is None
 msg=store.load(sid)['messages'][-1]
 assert msg['content']==TEXT and msg['sources']==data and msg['citation_audit']['field_attribution']['attention']==1
 assert session.SessionStore(store.dir).load(sid)['messages'][-1]['citation_audit']==msg['citation_audit']


def test_stopped_and_failed_replies_do_not_fabricate_field_checks(tmp_path,monkeypatch):
 store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];store.append_message(sid,'user','question')
 async def run():
  chat._save_stopped_reply(store,sid,[TEXT],[],sources(),'paper',[])
  await asyncio.gather(*list(chat._INTERRUPTED_SAVES))
 asyncio.run(run());msg=store.load(sid)['messages'][-1]
 assert msg['content']==TEXT and msg['generation_status']=='stopped' and msg['citation_audit']['field_attribution']['attention']==1
 monkeypatch.setattr(chat,'get_store',lambda:store);monkeypatch.setattr(chat,'retrieve_sources_detailed',lambda *a,**kw:(sources(),dict(state='ok')))
 class Failed:
  def chat_full(self,*a,**kw):raise OSError('controlled')
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Failed(),''));chat.send_message(sid,'question')
 msg=store.load(sid)['messages'][-1]
 assert msg['content']==chat.FAILED_TEXT and msg['citation_audit']['field_attribution']['entries']==[]


@pytest.mark.parametrize('text,expected',[('[7][8] PDF坐标候选。',2),('[7][8][49] PDF坐标候选。',3),('[7][ref] PDF坐标候选。',0)])
def test_numeric_group_citations_do_not_become_markdown_reference_links(text,expected):
 r=citation_audit.audit_for_reply(text,sources())
 assert r['checked']==expected
 if expected:assert len(r['field_attribution']['entries'][0]['checks'])==expected



def test_oversized_number_group_cannot_hide_unchecked_numbers(monkeypatch):
 monkeypatch.setattr(mod,'MAX_SOURCES',1)
 r=mod.audit_for_reply('[7][8] PDF坐标候选。',sources()[:1])
 assert r['coverage']=='partial' and r['entries'][0]['state']=='not_assessed'
 assert r['entries'][0]['checks']==[] and '编号组超过预算' in r['entries'][0]['reason']


def test_cutoff_fragment_is_not_promoted_to_complete_field_statement(monkeypatch):
 monkeypatch.setattr(mod,'MAX_TEXT',14)
 text='[7] PDF坐标候选更多未完整内容'
 r=mod.audit_for_reply(text,sources())
 assert r['coverage']=='partial' and r['entries'][0]['state']=='not_assessed'
 assert '末尾可能被截断' in r['entries'][0]['reason']
