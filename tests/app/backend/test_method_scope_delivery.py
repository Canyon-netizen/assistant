"""实际ID解析/方法检索/四生成入口：不以实验标记替代方法范围。"""
import asyncio,json,sqlite3
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from app.backend import chat,session

@pytest.mark.parametrize('mode',['send','edit','sse','fallback'])
def test_actual_paper_id_resolution_preserves_method_scope_review_and_original_answer(tmp_path,monkeypatch,mode):
 db=tmp_path/'papers.db';con=sqlite3.connect(db);init_db(con)
 con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('2501.00001','Fixture Policy'))
 raw='3 Method\nOur method first constructs a target, then estimates the expectation using candidate actions and SNIS. The policy is trained with fixed target weights. Without a learned value function, the method uses rollout credit. If rewards coincide, the group supplies no task gradient. '+('This is the original method procedure. '*5)
 con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('2501.00001',0,'Methods',raw));con.commit();con.close()
 monkeypatch.setattr(chat,'_papers_db_path',lambda:db);monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**k:None)
 monkeypatch.setenv('PAPER_EMBED_URL','http://127.0.0.1:9');monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
 store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];monkeypatch.setattr(chat,'get_store',lambda:store);captured=[];reply='原答保留：q*不可采样[1]。无价值函数；若回报相同，梯度为零 [1]。'
 class Client:
  def chat_full(self,system,user,**kw):captured.append((system,user));return dict(text=reply)
 client=Client()
 if mode=='sse':
  def stream(system,user,**kw):captured.append((system,user));yield dict(text=reply);yield dict(text='',done=True,completion_observed=True)
  client.iter_chat_full=stream
 monkeypatch.setattr(chat,'build_llm_client',lambda:(client,''))
 q='2501.00001 的方法如何工作？请区分固定条件，控制在600字以内。'
 if mode=='send':chat.send_message(sid,q)
 elif mode=='edit':
  store.append_message(sid,'user','old');store.append_message(sid,'assistant','old');chat.edit_and_regenerate(sid,0,q)
 else:
  async def run():return [json.loads(e.decode()[6:]) async for e in chat.stream_chat_response(sid,q,web_search=False)]
  events=asyncio.run(run());assert next(e for e in events if e['type']=='done')['error'] is None
 saved=store.load(sid)['messages'][-1]
 assert captured and '本次论文阅读的回答要求' in captured[0][0]
 assert '用户正在读下面这一篇论文' in captured[0][1]
 assert saved['content']==reply and saved['scoped'] is True
 assert saved['local_search']['method_lookup']['state']=='used'
 assert not saved['local_search'].get('study_lookup') and not saved['local_search'].get('symbol_lookup')
 assert {s['paper_id'] for s in saved['sources']}=={'2501.00001'}
 report=saved['citation_audit']['method_review'];assert report['entries'][0]['claim']=='不可采样'
 assert report['entries'][0]['source_checks'][0]['state']=='not_located'
 qualifier=saved['citation_audit']['qualifier_review'];assert qualifier['attention']==2
 assert {e['kind'] for e in qualifier['entries']}=={'task_gradient','learned_value'}
 assert all(c['n']==1 for e in qualifier['entries'] for c in e['source_checks'])
 reopened=session.SessionStore(store.dir)
 assert reopened.load(sid)['messages'][-1]==saved
 # 真正注册路由并使用独立重开的保存记录；四条生成路径都要带入导出。
 from app.backend import export
 from fastapi import FastAPI
 from fastapi.testclient import TestClient
 monkeypatch.setattr(session,'get_store',lambda:reopened)
 api=FastAPI();export.register_export_routes(api)
 with TestClient(api) as http:
  for fmt in ('md','html'):
   out=http.get(f'/api/chat/sessions/{sid}/export',params={'format':fmt}).json()
   assert out['status']=='ok' and '需核对的回复原字' in out['content']
   assert '保存文字' in out['content'] and '上限 600' in out['content']
   assert '未定位同类字面线索' in out['content']
 assert reopened.load(sid)['messages'][-1]==saved


@pytest.mark.parametrize('status',[{}, {'scoped':False,'method_lookup':{'state':'used'}}, {'scoped':True}, {'scoped':True,'method_lookup':None}])
def test_single_source_never_infers_reading_scope(status):
 assert chat._query_reading_scope(status) is False


def test_stopped_query_method_reply_keeps_scope_and_marks_incomplete(tmp_path):
 store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id']
 sources=[dict(n=1,paper_id='paper',method_roles=['procedure'],snippet='The method uses candidate sampling.')]
 async def run():
  chat._save_stopped_reply(store,sid,['q*不可采样[1]。'],[],sources,'',[],retrieval_status=dict(state='ok',scoped=True,method_lookup=dict(state='used')),question='方法如何工作？请控制在600字以内。')
  await asyncio.gather(*list(chat._INTERRUPTED_SAVES))
 asyncio.run(run());saved=store.load(sid)['messages'][-1]
 assert saved['scoped'] is True and saved['generation_status']=='stopped'
 assert saved['content']=='q*不可采样[1]。'
 assert saved['citation_audit']['method_review']['length']['generation_completeness_verified'] is False
 assert saved['citation_audit']['qualifier_review']['meaning_verified'] is False
