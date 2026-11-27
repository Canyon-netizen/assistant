"""实际聊天保留方法原窗并投递验证对象/完成状态；不证明模型正确。"""
import asyncio
import hashlib
import json
import sqlite3

import pytest

from app.backend import chat, session
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever

Q = '2501.00004 的方法如何从观测到行动再到新状态？无效动作及PPO和GRPO的归因怎样处理？请区分作者方法与经济现实验证，控制在600字以内。'
METHODS = [
 '3 Method\nThe observed state is o, and tokens encode action u. Our wrapper validates an action and returns the next observation, reward, loss and termination flag. ' * 2,
 'Invalid JSON and out-of-range actions are penalized without repair. A rolling forecast commits only the first transition and preserves immutable history. ' * 2,
 'Our method computes PPO token advantages using critic values and bootstrapping. GRPO broadcasts a group-relative signal across the trajectory and has no learned value function. ' * 2,
 'Credit assignment is not exploration. The critic estimates which policy steps require updates but does not establish causal identification. Our first step trains the actor with recorded input states. ' * 2,
]
HEAD = '8\nEMPIRICAL RESULTS\nPreviously recorded simulator checks retain their measured values. Policy-learning tables contain TBD cells until logged artifacts arrive; these cells are not numerical claims.\n8.1\nSIMULATOR VALIDATION'
VALIDATION = ('Policy-learning tables contain TBD cells, not numerical claims.\n8.1\nSIMULATOR VALIDATION\n'
 'We first removed the language model and tested the simulator interface on two models. The ten-case suite verifies isolated shocks and mean reversion. This is a simulator check, not an evaluation of learned language-agent policies.\n'
 'Table 3: Interface outputs.\nModel\n1\n2\n3')


def setup(tmp_path, monkeypatch):
 db = tmp_path/'papers.db'
 with sqlite3.connect(db) as c:
  init_db(c); c.execute('INSERT INTO papers(id,title) VALUES (?,?)', ('2501.00004','Policy simulator study'))
  for seq,text in enumerate(METHODS+[HEAD,VALIDATION]):
   c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)', ('2501.00004',seq,'Related Work',text))
 monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
 monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**k:None)
 monkeypatch.setenv('PAPER_EMBED_URL','http://127.0.0.1:9'); monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
 return db


def test_scope_window_is_not_cut_by_old_four_source_limit(tmp_path,monkeypatch):
 db=setup(tmp_path,monkeypatch); before=hashlib.sha256(db.read_bytes()).hexdigest()
 sources,status=chat.retrieve_sources_detailed(Q,paper_id='2501.00004')
 assert len(sources)==5
 assert {s['chunk_id'] for s in sources[:4]}=={1,2,3,4}
 added=sources[-1]; assert added['chunk_id']==6 and added['n']==5
 assert 'removed the language model' in added['snippet'] and 'TBD' in added['snippet']
 assert 'Table 3:' not in added['snippet']
 assert status['validation_scope_lookup']['state']=='used'
 assert status['validation_scope_lookup']['meaning_verified'] is False
 assert 'method_lookup' in status and 'study_lookup' not in status
 assert hashlib.sha256(db.read_bytes()).hexdigest()==before


@pytest.mark.parametrize('mode',['send','edit','sse','fallback'])
def test_validation_scope_raw_request_save_and_restore(tmp_path,monkeypatch,mode):
 setup(tmp_path,monkeypatch); store=session.SessionStore(tmp_path/'sessions'); sid=store.create()['id']
 monkeypatch.setattr(chat,'get_store',lambda:store); calls=[]
 class Client:
  def chat_full(self,system,user,**kw):calls.append((system,user));return dict(text='受控回复，仅验证原文投递。')
 client=Client()
 if mode=='sse':
  def stream(system,user,**kw):
   calls.append((system,user));yield dict(text='受控回复，仅验证原文投递。');yield dict(text='',done=True,completion_observed=True)
  client.iter_chat_full=stream
 monkeypatch.setattr(chat,'build_llm_client',lambda:(client,''))
 if mode=='send':chat.send_message(sid,Q)
 elif mode=='edit':
  store.append_message(sid,'user','old');store.append_message(sid,'assistant','old');chat.edit_and_regenerate(sid,0,Q)
 else:
  async def run():return [json.loads(e.decode()[6:]) async for e in chat.stream_chat_response(sid,Q,web_search=False)]
  done=next(e for e in asyncio.run(run()) if e['type']=='done');assert done['error'] is None
 saved=store.load(sid)['messages'][-1];assert len(calls)==1 and len(saved['sources'])==5
 added=saved['sources'][-1];assert added['snippet'] in calls[0][1]
 assert '验证对象与完成状态' in calls[0][1]
 assert '原字重点候选' in calls[0][1]
 assert 'returns the next observation, reward, loss and termination flag.' in calls[0][1]
 assert 'TBD' in added['snippet'] and added['n']==5
 assert saved['local_search']['validation_scope_lookup']['meaning_verified'] is False
 assert session.SessionStore(store.dir).load(sid)['messages'][-1]==saved


@pytest.mark.parametrize('limit',[0,1,2,3,4,8])
def test_explicit_small_source_budget_is_not_expanded(tmp_path,monkeypatch,limit):
 setup(tmp_path,monkeypatch); sources,status=chat.retrieve_sources_detailed(Q,paper_id='2501.00004',top_k=limit)
 assert len(sources)<=limit and 'validation_scope_lookup' not in status


def test_small_context_keeps_four_source_path(tmp_path,monkeypatch):
 setup(tmp_path,monkeypatch);monkeypatch.setattr(chat,'_rag_block_limit',lambda *a:1200)
 sources,status=chat.retrieve_sources_detailed(Q,paper_id='2501.00004')
 assert len(sources)<=4 and 'validation_scope_lookup' not in status


def test_list_view_default_matches_detailed_default_without_losing_coverage(tmp_path,monkeypatch):
 setup(tmp_path,monkeypatch)
 detailed,_=chat.retrieve_sources_detailed(Q)
 assert chat.retrieve_sources(Q)==detailed and len(detailed)==5
 assert len(chat.retrieve_sources(Q,top_k=4))<=4
