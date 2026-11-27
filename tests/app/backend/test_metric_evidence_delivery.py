"""真正取段/投递/保存链核对，模拟生成不计科研理解成绩。"""
import sqlite3,json,asyncio
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever

DEFINITION='Metrics\nRecall@7 measures supporting documents found among top seven divided by all supporting documents for a question. We averaged across questions. Only corpus-document retrievers are comparable; summary retrieval is undefined.'
Q='阅读 arxiv:2501.12345：表9 的 Recall@7，Variant 与 Control 分别多少，差多少百分点？'

@pytest.fixture
def library(tmp_path,monkeypatch):
 from app.backend import chat,paper_pdf
 path=tmp_path/'p.db'
 with sqlite3.connect(path) as c:
  init_db(c);c.execute('INSERT INTO papers(id,title) VALUES (?,?)',('2501.12345','Sensor Study'))
  for seq,sec,text in [(0,'Results','Table 9: Recall@7.\nControl 17\nVariant 21\n'),(1,'Metrics',DEFINITION)]:
   c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('2501.12345',seq,sec,text))
 monkeypatch.setattr(chat,'_papers_db_path',lambda:path)
 monkeypatch.setattr(PaperRetriever,'retrieve',lambda *a,**kw:[])
 monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
 monkeypatch.setattr(paper_pdf,'enrich_table_sources',lambda sources,*a:(sources,{}))
 return path

@pytest.mark.parametrize('mode',['send','edit','sse'])
def test_metric_definition_reaches_actual_request_and_saved_history(library,tmp_path,monkeypatch,mode):
 from app.backend import chat
 from app.backend.session import SessionStore
 store=SessionStore(tmp_path/'sessions');sid=store.create()['id'];captured=[]
 monkeypatch.setattr(chat,'get_store',lambda:store)
 class Client:
  def chat_full(self,system,user,**kw):captured.append(user);return {'text':'fixture reply, no comprehension claim'}
 monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
 if mode=='send':chat.send_message(sid,Q)
 elif mode=='edit':
  store.append_message(sid,'user','previous');chat.edit_and_regenerate(sid,0,Q)
 else:
  def stream(*a,**kw):captured.append(kw['context_text']);yield {'text':'fixture reply'}
  monkeypatch.setattr(chat,'iter_reply_deltas',stream)
  async def run():return [json.loads(e.decode()[6:]) async for e in chat.stream_chat_response(sid,Q,paper_id='2501.12345',web_search=False)]
  events=asyncio.run(run());assert next(e for e in events if e['type']=='done')['error'] is None
 assert DEFINITION in captured[-1] and '开头结论也只说原数值差' in captured[-1]
 saved=store.load(sid)['messages'][-1];candidate=next(s for s in saved['sources'] if s.get('study_role')=='metric_definition')
 assert candidate['snippet']==DEFINITION and candidate['n']==2 and candidate['chunk_id']==2
 assert saved['local_search']['study_lookup']['metric_definitions']['candidate_chunks']==[2]
 assert SessionStore(store.dir).load(sid)['messages'][-1]['sources']==saved['sources']


def test_non_numeric_model_context_and_explicit_section_keep_old_scope(library):
 from app.backend import chat
 for q,section in [('表9 的标题、比较方法和列头是什么？',''),(Q,'Results')]:
  sources,st=chat.retrieve_sources_detailed(q,paper_id='2501.12345',section=section)
  context=chat.build_context_text(sources,scoped=True,local_status=st,question=q)
  assert DEFINITION not in context and '指标定义/评估协议候选' not in context
