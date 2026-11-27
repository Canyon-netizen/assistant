"""实际SQLite聊天路径验证方法正文、作用域及原文字面投递，不判模型语义。"""
import asyncio
import hashlib
import json
import sqlite3
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever

Q='这篇论文的方法如何工作？关键步骤中怎样处理输入？哪些组件训练或固定，有哪些适用条件？'

@pytest.fixture
def library(tmp_path,monkeypatch):
 from app.backend import chat
 db=tmp_path/'methods.db';con=sqlite3.connect(db);init_db(con)
 con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Signal Matching Procedure'))
 rows=[
  ('note','','Signal Matching Procedure\nTLDR\nThe encoder is frozen and observations are normalized. '+('A generated note, not source evidence. '*8)),
  ('title','3 Method','3 Method'),
  ('related','Related Work','Other authors use a different image mapping procedure. '+('Their encoder and observations are described here. '*7)),
  ('bridge','','Prior architectures cannot achieve exact state matching. '+('Their limitations are discussed. '*5)+'III. M ETHOD'),
  ('procedure','','Our method consists of three stages. First collect sensor observations, second normalize the readings, and third match against the template. '+('Each stage has a distinct input and output. '*5)+'\nB. Input Processing'),
  ('input','','We convert the sensor observations into a calibrated occupancy grid before matching. This removes the scale variation while preserving the spatial layout. '+('The grid is the input to the decision policy. '*4)+'\nC. Policy Training'),
  ('training','','We train the decision policy using recorded grids. The calibration encoder is held fixed and is reused across deployments. '+('Optimization updates the policy only. '*5)+'\nD. Applicability'),
  ('conditions','','The method assumes stationary calibration noise and synchronized observations. If the calibration shifts, the matching guarantee does not apply. '+('These conditions limit the permitted deployments. '*4)),
  ('refs','','[11] J. Example, "A prior policy", arXiv preprint, 2020. [12] K. Other, "Sensors", Proceedings, 2021. [13] H. Name, "Grids", journal vol. 2, 2022.'),
 ]
 ids={};raw={}
 for seq,(name,sec,text) in enumerate(rows):
  ids[name]=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',seq,sec,text)).lastrowid;raw[ids[name]]=text
 con.commit();con.close()
 def retrieve(self,*args,**kwargs):
  self.semantic_status={'state':'unavailable'}
  return self._hydrate([ids[x] for x in ['note','title','related','refs']],{})
 monkeypatch.setattr(PaperRetriever,'retrieve',retrieve)
 monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
 monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
 return db,ids,raw

def test_method_body_replaces_notes_empty_titles_and_reference_list(library):
 from app.backend import chat
 db,ids,raw=library;before=hashlib.sha256(db.read_bytes()).hexdigest()
 sources,status=chat.retrieve_sources_detailed(Q,paper_id='target')
 assert {s['chunk_id'] for s in sources}=={ids[n] for n in ['procedure','input','training','conditions']}
 assert status['method_lookup']['state']=='used'
 assert status['method_lookup']['missing_roles']==[]
 for s in sources:
  ex=s['method_excerpt'];assert s['snippet']==raw[s['chunk_id']][ex['start']:ex['end']]
  assert s['snippet'] in chat.build_context_text(sources,scoped=True)
 assert hashlib.sha256(db.read_bytes()).hexdigest()==before

def test_excluded_method_chunk_does_not_reappear(library):
 from app.backend import chat
 _,ids,_=library
 sources,status=chat.retrieve_sources_detailed(Q,paper_id='target',exclude_chunks=[ids['input']])
 assert ids['input'] not in {s['chunk_id'] for s in sources}
 assert all(s['chunk_id'] not in {ids['note'],ids['title'],ids['related'],ids['refs']} for s in sources)

@pytest.mark.parametrize('question,section',[('请继续阅读。',''),('请列出参考文献。',''),(Q,'Related Work')])
def test_method_scan_does_not_override_continuation_references_or_section(library,question,section):
 from app.backend import chat
 sources,status=chat.retrieve_sources_detailed(question,paper_id='target',section=section)
 assert 'method_lookup' not in status

def test_method_status_and_literals_survive_failed_stream_and_history(library,tmp_path,monkeypatch):
 from app.backend import chat
 from app.backend.session import SessionStore
 _,ids,_=library;store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
 monkeypatch.setattr(chat,'get_store',lambda:store)
 monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
 def unavailable(*a,**kw):
  raise RuntimeError('fixture generator unavailable')
  yield {}
 monkeypatch.setattr(chat,'iter_reply_deltas',unavailable)
 monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不得另调生成后端'))
 async def run():
  return [json.loads(raw.decode()[6:]) async for raw in chat.stream_chat_response(sid,Q,paper_id='target')]
 events=asyncio.run(run());done=next(e for e in events if e['type']=='done')
 reopened=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
 assert done['error'] and reopened['generation_status']=='failed'
 assert reopened['sources']==done['sources']
 notice=next(e for e in events if e['type']=='local_search_status')
 assert reopened['local_search']['method_lookup']==notice['method_lookup']
 assert {s['chunk_id'] for s in reopened['sources']}=={ids[n] for n in ['procedure','input','training','conditions']}

def test_no_training_description_cannot_be_promoted_to_fixed_in_actual_request(monkeypatch):
 from app.backend import chat
 captured={}
 class Client:
  model='fixture'
  def chat(self,system,user,**kw):captured['user']=user;return 'fixture'
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
 raw='The reward evaluator produces scalar scores. Its training state is not specified in this excerpt.'
 context=chat.build_context_text([{'n':1,'snippet':raw}],scoped=True)
 chat.generate_reply_full([{'role':'user','content':'Explain which components are fixed.'}],context_text=context,thinking=False)
 assert raw in captured['user']
 assert '未提及训练或微调不构成冻结证据' in captured['user']


def test_filtered_only_material_is_not_reintroduced_by_overview_fallback(library):
 from app.backend import chat
 db,ids,_=library
 with sqlite3.connect(db) as con:
  con.execute('DELETE FROM chunks WHERE id IN (?,?,?,?)',tuple(ids[n] for n in ['procedure','input','training','conditions']))
 sources,status=chat.retrieve_sources_detailed(Q,paper_id='target')
 assert sources==[] and status['state']=='ok' and status['method_lookup']['state']=='no_structure'
 assert chat.local_search_notice(status)['method_lookup']==status['method_lookup']


def test_gradient_path_blocking_is_not_global_parameter_freezing(monkeypatch):
 from app.backend import chat
 captured={}
 class Client:
  model='fixture'
  def chat(self,system,user,**kw):captured['user']=user;return 'fixture'
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
 raw='The actor loss gradient is blocked from entering the confidence head. The confidence head is updated by its own loss.'
 context=chat.build_context_text([{'n':1,'snippet':raw}],scoped=True)
 chat.generate_reply_full([{'role':'user','content':'Explain how the method trains or fixes its components.'}],context_text=context,thinking=False)
 assert raw in captured['user']
 assert '阻断某项损失的梯度不等于冻结组件的全部参数' in captured['user']
 assert '梯度路径描述属于训练过程' in captured['user']


def test_actual_parameter_lookup_keeps_literal_inside_diagnostic_appendix(library):
 from app.backend import chat
 db,_,_=library
 text='Table 5: Default settings shared by the reported benchmarks. Default d=37. '+('The calibration setting is used for each benchmark. '*5)
 with sqlite3.connect(db) as con:
  cid=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',10,'C Development evidence and rejected variants',text)).lastrowid
 sources,status=chat.retrieve_sources_detailed('这篇方法如何工作，默认参数 `d` 是多少？',paper_id='target')
 source=next((s for s in sources if s['chunk_id']==cid),None)
 assert source and 'd=37' in source['snippet']
 assert source['parameter_excerpt'] and source['parameter_keys']==['d']
 assert status['question_coverage']['parameter_lookup']


@pytest.fixture
def neutral_library(library,monkeypatch):
 from app.backend import chat
 db,_,_=library
 body=('I. Introduction\nOther approaches are surveyed here. '+('They use different calibration rules. '*5)+
       '\nIII. S PECTRAL ALIGNMENT\nWe compute the output by backward recursion. We convert input observations into aligned grids. '+
       'The policy is trained while the encoder is held fixed. '+('Each step updates the aligned state. '*5)+
       '\nIV. Related Work\nOther authors use a different matching procedure. '+('Their input observations are discussed here. '*4))
 constraints='V. Signal Domain\nThis procedure assumes stationary calibration. '+('If calibration shifts the bound no longer applies. '*5)
 with sqlite3.connect(db) as con:
  con.execute('DELETE FROM chunks')
  con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('other','Another study'))
  intro=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',0,'Introduction','Earlier calibration methods are reviewed. '*6)).lastrowid
  cid=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',1,'',body)).lastrowid
  cond=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',2,'',constraints)).lastrowid
  foreign=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('other',0,'Methods','Other paper procedure converts input observations and trains parameters. '*6)).lastrowid
 def retrieve(self,*a,**kw):
  self.semantic_status={'state':'unavailable'}
  return self._hydrate([foreign,intro],{})
 monkeypatch.setattr(PaperRetriever,'retrieve',retrieve)
 return db,cid,cond,{cid:body,cond:constraints}


def test_unknown_body_sqlite_to_prompt_keeps_exact_source_and_scope(neutral_library,monkeypatch):
 from app.backend import chat
 db,cid,cond,raw=neutral_library;before=hashlib.sha256(db.read_bytes()).hexdigest()
 sources,status=chat.retrieve_sources_detailed(Q,paper_id='target')
 assert {s['chunk_id'] for s in sources}=={cid,cond}
 assert all(s['paper_id']=='target' for s in sources)
 for source in sources:
  excerpt=source['method_excerpt']
  assert source['snippet']==raw[source['chunk_id']][excerpt['start']:excerpt['end']]
  assert source['method_section_basis']=='literal_body_boundary'
  assert 'Other authors' not in source['snippet']
 captured={}
 class Client:
  model='fixture'
  def chat(self,system,user,**kw):captured['user']=user;return 'fixture'
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
 chat.generate_reply_full([{'role':'user','content':Q}],context_text=chat.build_context_text(sources,scoped=True),thinking=False)
 assert all(s['snippet'] in captured['user'] for s in sources)
 assert status['method_lookup']['missing_roles']==[]
 assert hashlib.sha256(db.read_bytes()).hexdigest()==before


def test_conditions_only_missing_procedure_survives_failure_and_history(library,tmp_path,monkeypatch):
 from app.backend import chat
 from app.backend.session import SessionStore
 db,_,_=library
 with sqlite3.connect(db) as con:
  con.execute('DELETE FROM chunks')
  con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',0,'Limitations','The evaluation assumes a known calibration profile. '+('If calibration changes the bound no longer applies. '*6)))
 def retrieve(self,*a,**kw):self.semantic_status={'state':'unavailable'};return []
 monkeypatch.setattr(PaperRetriever,'retrieve',retrieve)
 store=SessionStore(tmp_path/'neutral-sessions');sid=store.create()['id']
 monkeypatch.setattr(chat,'get_store',lambda:store)
 monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
 def unavailable(*a,**kw):
  raise RuntimeError('fixture generator unavailable')
  yield {}
 monkeypatch.setattr(chat,'iter_reply_deltas',unavailable)
 monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不得另调后端'))
 async def run():return [json.loads(raw.decode()[6:]) async for raw in chat.stream_chat_response(sid,Q,paper_id='target')]
 events=asyncio.run(run());notice=next(e for e in events if e['type']=='local_search_status')
 done=next(e for e in events if e['type']=='done')
 reopened=SessionStore(tmp_path/'neutral-sessions').load(sid)['messages'][-1]
 lookup=notice['method_lookup']
 assert done['error'] and reopened['generation_status']=='failed'
 assert reopened['local_search']['method_lookup']==lookup
 assert lookup['candidate_roles']==['conditions'] and 'procedure' in lookup['missing_roles']
 assert reopened['sources']==done['sources']


def test_recovered_process_original_reaches_actual_request_stream_and_history(library,tmp_path,monkeypatch):
 from app.backend import chat
 from app.backend.session import SessionStore
 db,ids,_=library
 head='3\nPOLICY ENVIRONMENT'
 raw='Related Work\n'+('Other authors use a different controller. '*4)+'\n'+head+'\nOur method updates the hidden state from observations. s_next=step(s,a)\x00\nInvalid JSON and unknown levers incur a penalty, without repair. '+('The realized state cannot be rewritten. '*4)
 tail='The critic and rollout policy stay fixed within each actor update; updated multipliers construct the next target. '+('This is the actor update procedure. '*5)
 with sqlite3.connect(db) as c:
  c.execute('DELETE FROM chunks WHERE id NOT IN (?,?)',(ids['related'],ids['procedure']))
  c.execute('UPDATE chunks SET section=?,text=? WHERE id=?',('Related Work',raw,ids['related']))
  c.execute('UPDATE chunks SET section=?,text=? WHERE id=?',('Related Work',tail,ids['procedure']))
 before=db.read_bytes();store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
 monkeypatch.setattr(chat,'get_store',lambda:store);monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
 captured={}
 class Client:
  def iter_chat_full(self,system,user,**kw):
   captured.update(system=system,user=user)
   yield dict(text='mock capture, not scientific understanding')
   yield dict(text='',done=True,completion_observed=True)
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
 q='本文方法如何从观测到动作？怎样处理无效动作？每次 actor update 固定什么？'
 async def run():return [json.loads(e.decode()[6:]) async for e in chat.stream_chat_response(sid,q,paper_id='target')]
 events=asyncio.run(run());done=next(e for e in events if e['type']=='done');notice=next(e for e in events if e['type']=='local_search_status')
 saved=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
 assert any(s.get('method_heading') for s in saved.get('sources',[])), '正文锚点应随实际保存来源投递'
 s=next(s for s in saved['sources'] if s['chunk_id']==ids['related'])
 assert s['snippet']==raw[raw.index(head):]
 assert '\x00' in s['snippet'] and 'Other authors' not in s['snippet']
 assert s['method_excerpt']['original_chars']==len(raw)
 assert s['method_heading']['chunk_id']==ids['related']
 assert s['snippet'] in captured['user'] and '原块仍标为相关工作' in captured['user']
 assert '本轮方法过程要求' in captured['user']
 assert 'Invalid JSON' not in captured['system']
 assert saved['sources']==done['sources']
 assert saved['local_search']['method_lookup']==notice['method_lookup']
 assert notice['method_lookup']['process_lookup']['meaning_verified'] is False
 assert db.read_bytes()==before
