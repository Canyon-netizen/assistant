"""表格与作者局限的真实聊天取证；注入回复不算理解评分。"""
import sqlite3,json,hashlib,asyncio
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
TABLE_Q='请核对表 4 的标题、列头、比较方法和脚注。不能猜测数字对应的列。'
LIMIT_Q='作者在局限部分明确承认哪些限制？逐项引用原文，不把研究者推测当作者声明。'
@pytest.fixture
def library(tmp_path,monkeypatch):
 from app.backend import chat
 path=tmp_path/'papers.db';con=sqlite3.connect(path);init_db(con)
 con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Sensor Control Study'))
 con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('other','Unrelated Study'))
 for n in range(6):con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',n,'Abstract' if n==0 else 'Introduction','We present a sensor study. '+('The opening motivates the task. '*8)))
 con.commit();con.close();monkeypatch.setattr(chat,'_papers_db_path',lambda:path)
 monkeypatch.setattr(PaperRetriever,'retrieve',lambda *a,**kw:[]);monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
 def add(sec,txt,pid='target'):
  with sqlite3.connect(path) as c:
   seq=c.execute('SELECT COALESCE(MAX(seq),-1)+1 FROM chunks WHERE paper_id=?',(pid,)).fetchone()[0]
   return c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',(pid,seq,sec,txt)).lastrowid
 return path,add

def test_explicit_caption_survives_long_prefix(library):
 from app.backend import chat
 path,add=library;raw=('Unrelated paragraph before the table. '*95)+'\nTable 4: Accuracy on validation data.\nDataset A\nModel\nMean\nStd\nBaseline\n17.2\n0.4\nOurs\n19.1\n0.3\n'
 cid=add('4 Results',raw);add('4 Results','Table 40: Other result.\nModel\nScore\nOurs\n99\n','other')
 sha=hashlib.sha256(path.read_bytes()).hexdigest();sources,status=chat.retrieve_sources_detailed(TABLE_Q,paper_id='target')
 selected=next((s for s in sources if s['chunk_id']==cid),None)
 assert selected and 'Table 4:' in selected['snippet']
 ex=selected['study_excerpt'];assert selected['snippet']==raw[ex['start']:ex['end']]
 assert status['study_lookup']['caption_tables']==[4] and status['study_lookup']['layout_verified'] is False
 assert all(s['paper_id']=='target' for s in sources)
 assert hashlib.sha256(path.read_bytes()).hexdigest()==sha

def test_split_table_keeps_distinct_adjacent_source(library,monkeypatch):
 from app.backend import chat
 path,add=library;caption=add('4 Results','Table 4: Scores averaged over five trials.\nThe metric is accuracy in percent.\nDataset A\n')
 row_text='Model\nAccuracy\nStd\nBaseline\n17.2\n0.4\nOurs\n19.1\n0.3\nNext, we discuss another experiment.\n'+('Unrelated discussion. '*8);rows=add('Dataset A',row_text)
 sources,status=chat.retrieve_sources_detailed(TABLE_Q,paper_id='target')
 assert {caption,rows}<={s['chunk_id'] for s in sources}
 row=next(s for s in sources if s['chunk_id']==rows);assert row['study_role']=='adjacent_table_text' and 'Next, we' not in row['snippet']
 ex=row['study_excerpt'];assert row['snippet']==row_text[ex['start']:ex['end']]
 captured={}
 class Client:
  model='fixture'
  def chat(self,system,user,**kw):captured['user']=user;return 'fixture reply'
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
 chat.generate_reply_full([{'role':'user','content':TABLE_Q}],context_text=chat.build_context_text(sources,scoped=True),thinking=False)
 assert all(s['snippet'] in captured['user'] for s in sources)
 assert '相邻文本不证明属于同一表格' in captured['user'] and '百分点' in captured['user'] and '标准差' in captured['user']

def test_missing_table_is_not_claimed_absent(library):
 from app.backend import chat
 path,add=library;add('4 Results','Table 40: Other table.\nModel\nValue\nA\n17\nB\n19\n')
 sources,status=chat.retrieve_sources_detailed(TABLE_Q,paper_id='target')
 assert status['study_lookup']['missing_tables']==[4] and not status['study_lookup']['caption_tables']
 assert all(s.get('study_role')!='table_caption' for s in sources) and chat.needs_local_search_notice(status)

def test_author_limit_stops_before_acknowledgments(library):
 from app.backend import chat
 path,add=library;raw='Conclusion\nOur findings are useful.\nLimitations\n'+('This study only evaluates simulated sensor data and may not generalize to field measurements. '*3)+'\nAcknowledgments\nPRIVATE SUPPORT TEXT\n'
 cid=add('Conclusion',raw);sources,status=chat.retrieve_sources_detailed(LIMIT_Q,paper_id='target');own=next((s for s in sources if s['chunk_id']==cid),None)
 assert own and 'simulated sensor data' in own['snippet']
 assert 'PRIVATE SUPPORT TEXT' not in own['snippet'] and 'Acknowledgments' not in own['snippet']
 assert own['study_role']=='author_limitations' and status['study_lookup']['limitations_candidate']
 ex=own['study_excerpt'];assert own['snippet']==raw[ex['start']:ex['end']]

def test_author_limit_statement_inside_discussion(library):
 from app.backend import chat
 path,add=library;raw="As for the SensorNet's limitations, we observe that it relies on a biased sample. "+('The bias may limit transfer outside the measured sensor distribution. '*4)
 cid=add('5 Discussion',raw);sources,status=chat.retrieve_sources_detailed(LIMIT_Q,paper_id='target')
 assert any(s['chunk_id']==cid and raw in s['snippet'] for s in sources) and status['study_lookup']['limitations_candidate']

@pytest.mark.parametrize('sec,raw',[('References','Limitations\n[1] A. Author, Sensor limitations, Journal 2020. '*10),('', 'TLDR\nLimitations\n'+('This study is limited to sensors. '*8)),('Checklist','Question: Have you discussed limitations?\nAnswer: Yes\nLimitations\n'+('The authors should discuss limitations. '*5))])
def test_protected_text_is_not_author_limit(library,sec,raw):
 from app.backend import chat
 path,add=library;add(sec,raw);sources,status=chat.retrieve_sources_detailed(LIMIT_Q,paper_id='target')
 assert not status['study_lookup']['limitations_candidate'] and all(s.get('study_role')!='author_limitations' for s in sources)

def test_study_evidence_survives_failed_generation(library,tmp_path,monkeypatch):
 from app.backend import chat
 from app.backend.session import SessionStore
 path,add=library;add('4 Results','Table 4: Accuracy.\nModel\nMean\nA\n17\nB\n19\nC\n18\n')
 store=SessionStore(tmp_path/'sessions');sid=store.create()['id'];monkeypatch.setattr(chat,'get_store',lambda:store)
 def unavailable(*a,**kw):
  raise RuntimeError('fixture model unavailable')
  yield {}
 monkeypatch.setattr(chat,'iter_reply_deltas',unavailable);monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不应重试其它模型'))
 async def run():return [json.loads(d.decode()[6:]) async for d in chat.stream_chat_response(sid,TABLE_Q,paper_id='target')]
 events=asyncio.run(run());done=next(e for e in events if e['type']=='done');notice=next(e for e in events if e['type']=='local_search_status');saved=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
 assert saved['generation_status']=='failed' and done['error'] and saved['sources']==done['sources']
 assert saved['local_search']['study_lookup']==notice['study_lookup'] and saved['sources'][0]['study_role']=='table_caption'


def test_missing_evidence_is_explicit_in_actual_stream_request(library,tmp_path,monkeypatch):
 from app.backend import chat
 from app.backend.session import SessionStore
 path,add=library;add('4 Results','Table 40: A different table.\nModel\nA\n17\nB\n19\nC\n18\n')
 store=SessionStore(tmp_path/'sessions');sid=store.create()['id'];monkeypatch.setattr(chat,'get_store',lambda:store);captured={}
 def stream(*a,**kw):
  captured['context']=kw.get('context_text');yield {'text':'fixture reply'}
 monkeypatch.setattr(chat,'iter_reply_deltas',stream)
 async def run():return [json.loads(d.decode()[6:]) async for d in chat.stream_chat_response(sid,TABLE_Q,paper_id='target')]
 events=asyncio.run(run());done=next(e for e in events if e['type']=='done')
 assert done['sources']==[]
 assert '不能提供该表数值或作者声明' in captured['context']
 assert '不能据此说整篇论文没有说明' in captured['context']
 assert chat.build_context_text([],scoped=True)==''


def test_query_resolved_single_paper_keeps_study_prompt(library,tmp_path,monkeypatch):
 from app.backend import chat
 from app.backend.session import SessionStore
 path,add=library;pid='2610.00001v1'
 with sqlite3.connect(path) as c:c.execute('INSERT INTO papers(id,title) VALUES (?,?)',(pid,'Explicitly Named Study'))
 add('4 Results','Table 4: Accuracy.\nModel\nMean\nA\n17\nB\n19\nC\n18\n',pid)
 store=SessionStore(tmp_path/'sessions');sid=store.create()['id'];monkeypatch.setattr(chat,'get_store',lambda:store);captured={}
 def stream(*a,**kw):captured['context']=kw.get('context_text');yield {'text':'fixture reply'}
 monkeypatch.setattr(chat,'iter_reply_deltas',stream)
 async def run():return [json.loads(d.decode()[6:]) async for d in chat.stream_chat_response(sid,'请核对 2610.00001v1 的表4标题与列头。')]
 events=asyncio.run(run());done=next(e for e in events if e['type']=='done');notice=next(e for e in events if e['type']=='local_search_status')
 assert notice['scoped'] and notice['study_lookup']['caption_tables']==[4]
 assert done['sources'] and all(s['paper_id']==pid for s in done['sources'])
 assert '相邻文本不证明属于同一表格' in captured['context']
 assert SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]['scoped'] is True



def test_joint_limit_continuations_reach_real_stream_and_saved_sources(library,tmp_path,monkeypatch):
 from app.backend import chat
 from app.backend.session import SessionStore
 path,add=library
 a='Earlier results.\nCONCLUSION, LIMITATIONS, AND FUTURE WORK\n'+('The framework uses a regularized policy target. '*4)
 b=('Our critic values can be inaccurate and actions have restricted support. '*3)+'\n7 New Experiment\nWRONG NEXT SECTION\n'
 first=add('Experiments',a);second=add('Experiments',b)
 store=SessionStore(tmp_path/'sessions');sid=store.create()['id'];monkeypatch.setattr(chat,'get_store',lambda:store);captured={}
 class Client:
  def iter_chat_full(self,system,user,**kw):
   captured.update(system=system,user=user);yield dict(text='ORIGINAL FIXTURE REPLY [2]');yield dict(text='',done=True,completion_observed=True)
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
 async def run():return [json.loads(d.decode()[6:]) async for d in chat.stream_chat_response(sid,LIMIT_Q,paper_id='target')]
 events=asyncio.run(run());done=next(e for e in events if e['type']=='done');notice=next(e for e in events if e['type']=='local_search_status')
 saved=store.load(sid)['messages'][-1]
 assert notice['study_lookup']['limitations_candidate'] and saved['sources']==done['sources']
 assert [s['chunk_id'] for s in saved['sources']]==[first,second]
 assert done['reply']=='ORIGINAL FIXTURE REPLY [2]' and saved['content']==done['reply']
 assert 'WRONG NEXT SECTION' not in captured['user']
 for src,raw in zip(saved['sources'],[a,b]):
  assert src['paper_id']=='target' and src['snippet']==raw[src['study_excerpt']['start']:src['study_excerpt']['end']]
  assert src['snippet'] in captured['user'] and src['study_heading']['chunk_id']==first
 assert saved['sources'][1]['study_basis']=='continuation_of_literal_heading'
 assert '未来研究计划与局限分别说明' in captured['user']
