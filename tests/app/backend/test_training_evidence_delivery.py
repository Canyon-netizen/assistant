"""论文库到来源、提示词及会话的实际路径；不把夹具回复当理解成绩。"""
import asyncio
import hashlib
import json
import sqlite3
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever

Q='请解释训练阶段的前置依赖、训练损失和参数更新、梯度路径及推理阶段；固定的是哪些对象？逐项给原文依据。'

@pytest.fixture
def library(tmp_path,monkeypatch):
    from app.backend import chat
    p=tmp_path/'paper.db';con=sqlite3.connect(p);init_db(con)
    con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Sensor Control Study'))
    rows=[('3 Training Stages','Stage 0 pretrains an encoder. Stage 1 initializes from that checkpoint and the teacher is held fixed. '+('The initialization precedes the second stage. '*5)),
          ('3.1 Objectives','The policy parameters are updated with Adam. The prediction loss sends gradients to the encoder while planner rollouts are detached. '+('The value loss trains the policy separately. '*5)),
          ('4 Deployment','At inference the planner may advise the controller. During training it is disabled. Only the calibration threshold is frozen after initialization. '+('A fixed threshold is not a frozen encoder. '*5))]
    raw={}
    for seq,(sec,txt) in enumerate(rows):
        cid=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',seq,sec,txt)).lastrowid;raw[cid]=txt
    con.commit();con.close()
    monkeypatch.setattr(chat,'_papers_db_path',lambda:p)
    # 确实不依赖已知样本文字的英文关键词扩展或嵌入服务。
    monkeypatch.setattr(PaperRetriever,'retrieve',lambda *a,**kw:[])
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
    return p,raw

def test_body_cues_and_exact_windows_reach_model_request(library,monkeypatch):
    from app.backend import chat
    p,raw=library;before=hashlib.sha256(p.read_bytes()).hexdigest()
    sources,status=chat.retrieve_sources_detailed(Q,paper_id='target')
    assert len(sources)==3 and status['method_lookup']['training_lookup']['missing_topics']==[]
    for s in sources:
        ex=s['method_excerpt'];assert s['snippet']==raw[s['chunk_id']][ex['start']:ex['end']]
        assert s['training_cues']
    captured={}
    class Client:
        model='fixture'
        def chat(self,system,user,**kw):captured['user']=user;return 'fixture response'
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
    context=chat.build_context_text(sources,scoped=True)
    chat.generate_reply_full([{'role':'user','content':Q}],context_text=context,thinking=False)
    assert all(s['snippet'] in captured['user'] for s in sources)
    assert '固定门槛/路由/校准量不等于冻结全部模型参数' in captured['user']
    assert '每项事实标注支持它的片段编号' in captured['user']
    assert hashlib.sha256(p.read_bytes()).hexdigest()==before

def test_training_gaps_and_sources_survive_failed_generation(library,tmp_path,monkeypatch):
    from app.backend import chat
    from app.backend.session import SessionStore
    p,raw=library
    with sqlite3.connect(p) as con:con.execute('DELETE FROM chunks WHERE seq=1')
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store)
    def unavailable(*a,**kw):
        raise RuntimeError('fixture model unavailable')
        yield {}
    monkeypatch.setattr(chat,'iter_reply_deltas',unavailable)
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不得调用其它模型'))
    async def run():
        return [json.loads(data.decode()[6:]) async for data in chat.stream_chat_response(sid,Q,paper_id='target')]
    events=asyncio.run(run());done=next(e for e in events if e['type']=='done')
    notice=next(e for e in events if e['type']=='local_search_status')
    restored=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
    assert restored['generation_status']=='failed' and done['error']
    assert restored['sources']==done['sources']
    assert restored['local_search']['method_lookup']==notice['method_lookup']
    assert 'objectives' in notice['method_lookup']['training_lookup']['missing_topics']
    for s in restored['sources']:
        ex=s['method_excerpt'];assert s['snippet']==raw[s['chunk_id']][ex['start']:ex['end']]

def test_training_prompt_does_not_spill_into_unscoped_chat():
    from app.backend import chat
    source={'n':1,'snippet':'Training paragraph.','training_cues':['stages']}
    assert '本轮训练细节阅读要求' in chat.build_context_text([source],scoped=True)
    assert '本轮训练细节阅读要求' not in chat.build_context_text([source],scoped=False)

def test_other_reading_prompts_retain_existing_template():
    from app.backend import chat
    source={'n':1,'snippet':'A statement about an experiment.'}
    assert chat.build_context_text([source],scoped=True)==chat.RAG_SCOPED_CONTEXT_TEMPLATE.format(blocks='[1]\nA statement about an experiment.')
