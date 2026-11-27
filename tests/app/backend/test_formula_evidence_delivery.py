"""真实 SQLite → 引用/提示词/SSE/历史与全文；生成失败不能伪装成理解成绩。"""
import asyncio
import json
import sqlite3

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever


@pytest.fixture
def formula_library(tmp_path,monkeypatch):
    from app.backend import chat
    db=tmp_path/'formula.db'
    conn=sqlite3.connect(db);init_db(conn)
    conn.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Formula fixture'))
    formula=r'\begi n {a l ig n ed} N=17; x=y \end{aligned}'
    text='Implementation Details\nDefault settings:\n'+formula+'\nWe use K=4.'
    cid=conn.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',
                     ('target',0,'Implementation Details',text)).lastrowid
    # ⚠ 保持上游原样的裸 INSERT。实测（2026-10-21，external content 形状下）：
    #   裸 INSERT **不会把该文档的 token 建进索引**（`fts_insert_chunk` 才会），
    #   而下面那条用例的 UPDATE 走产品路径 ⇒ 会**重建**这一条 ⇒ 公式检索照样成立。
    #   ⚠ 这里**不**改成 `fts_insert_chunk`：那会让上面 7 条用例的索引状态与
    #   本用例不一致（同文件内各用例共用同一份索引口径）⇒ 反而判红。
    conn.execute('INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)',(text,cid,'target'))
    conn.commit();conn.close()
    monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
    return db,formula,text


def test_formula_damage_reaches_prompt_stream_and_reopened_history(formula_library,tmp_path,monkeypatch):
    from app.backend import chat
    from app.backend.session import SessionStore
    db,formula,text=formula_library
    before=db.read_bytes()
    question='默认 N 和 K 参数分别是多少？'
    sources,status=chat.retrieve_sources_detailed(question,paper_id='target')
    damaged=next(s for s in sources if formula in s['snippet'])
    assert damaged['formula_evidence']['state']=='needs_review'
    assert damaged['formula_evidence']['issues']==['fragmented_marker']
    assert damaged['parameter_keys']==['K','N']
    assert formula in chat.build_context_text(sources,scoped=True)
    assert '不据残片给出确定推导' in chat.build_context_text(sources,scoped=True)
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store)
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    def failed(*a,**kw):
        raise RuntimeError('deliberately unavailable local generator')
        yield {}
    monkeypatch.setattr(chat,'iter_reply_deltas',failed)
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不得调用替代生成服务'))
    async def run():
        return [json.loads(raw.decode()[6:]) async for raw in chat.stream_chat_response(sid,question,paper_id='target')]
    events=asyncio.run(run())
    done=next(e for e in events if e['type']=='done')
    assert done['error']
    reopened=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
    assert reopened['generation_status']=='failed'
    assert reopened['sources']==done['sources']
    persisted=next(s for s in reopened['sources'] if formula in s['snippet'])
    assert persisted['formula_evidence']==damaged['formula_evidence']
    assert before==db.read_bytes()


def test_clipped_formula_is_removed_not_served_as_complete_evidence():
    from app.backend.chat import _clip_block_detailed,build_context_text
    text='Intro '+r'\begin{aligned}'+('x=y '*100)+r'\end{aligned}'+' More text.'
    snippet,dropped,diagnostic=_clip_block_detailed(text,70)
    assert 'x=y' not in snippet
    assert dropped==len(text)-len('Intro ')
    assert diagnostic['issues']==['omitted_by_budget']
    assert diagnostic['state']=='needs_review'
    assert '需核对原文' in build_context_text([{'n':1,'snippet':snippet,'formula_evidence':diagnostic}])


@pytest.mark.parametrize('text',['Price is $5.',r'`\begin{aligned}x=y`'])
def test_literal_prose_does_not_invent_formula_damage(text):
    from app.backend.chat import _clip_block_detailed
    snippet,dropped,state=_clip_block_detailed(text,100)
    assert snippet==text and dropped==0
    assert state['state']=='not_assessed' and state['issues']==[]


def test_reader_displays_whole_regions_and_uses_browser_coordinates():
    from app.backend.library import _formula_reader_view
    formula=r'\begi n {aligned}x=y\end{aligned}'
    text='🧪 😀 lead '+formula+' suffix'
    shown,state=_formula_reader_view(text,1000)
    assert shown==text and state['state']=='needs_review'
    assert state['offset_unit']=='utf16' and state['offset_basis']=='displayed_text'
    start,end=state['display_ranges'][0]
    assert shown.encode('utf-16-le')[start*2:end*2].decode('utf-16-le')==formula
    shown,state=_formula_reader_view(text,20)
    assert shown=='🧪 😀 lead '
    assert state['issues']==['omitted_by_budget']
    assert state['display_ranges']==[]


def test_chunks_reader_preserves_fragmented_environment_and_damage(formula_library):
    from app.backend.library import _fulltext_from_chunks
    db,formula,text=formula_library
    before=db.read_bytes()
    with sqlite3.connect(db) as conn:
        conn.row_factory=sqlite3.Row
        result=_fulltext_from_chunks(conn,'target')
    assert formula in result['text']
    assert result['formula_evidence']['state']=='needs_review'
    assert result['formula_evidence']['issues']==['fragmented_marker']
    assert result['chars']==len(result['text']) and not result['truncated']
    assert db.read_bytes()==before



def test_formula_lookup_sources_and_notice_survive_stream_and_history(formula_library,tmp_path,monkeypatch):
    from app.backend import chat
    from app.backend.session import SessionStore
    db,formula,_=formula_library
    question='请解释本文含 `N` 的公式？'
    sources,status=chat.retrieve_sources_detailed(question,paper_id='target')
    source=next(s for s in sources if s['formula_candidates'])
    assert formula in source['snippet'] and source['formula_excerpt']
    assert source['formula_basis']=='literal_math_window'
    assert status['question_coverage']['formula_lookup']['candidate_questions']==[1]
    assert '未核实完整原式' in chat.build_context_text(sources,scoped=True)
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store);monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    def fail(*a,**kw):
        raise RuntimeError('local generation unavailable')
        yield {}
    monkeypatch.setattr(chat,'iter_reply_deltas',fail)
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不得使用其它生成服务'))
    async def run():
        return [json.loads(raw.decode()[6:]) async for raw in chat.stream_chat_response(sid,question,paper_id='target')]
    events=asyncio.run(run())
    done=next(e for e in events if e['type']=='done');notice=next(e for e in events if e['type']=='local_search_status')
    saved=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
    assert saved['sources']==done['sources'] and any(s['formula_candidates'] for s in saved['sources'])
    assert saved['local_search']['question_coverage']['formula_lookup']==notice['question_coverage']['formula_lookup']
    assert saved['generation_status']=='failed'


def test_numbered_formula_and_control_diagnostic_reach_actual_request_and_history(formula_library,tmp_path,monkeypatch):
    from app.backend import chat
    from app.backend.session import SessionStore
    db,_,_=formula_library
    raw='Method\n'+('context '*45)+'\nq(s)=exp(Q(s)\x00)/Z\n(5)\nThe normalization uses Z.'
    with sqlite3.connect(db) as conn:
        # ⚠⚠ external content 形状下 `chunks_fts` **不再存正文**（正文在 `chunks`）
        #   ⇒ 裸 `UPDATE chunks_fts SET text=?` 会**写坏索引**
        #   （实测报 "database disk image is malformed"）
        #   ⇒ 走产品自己的协议：先从索引摘掉 → 改内容 → 按新正文重新入索引
        #   （顺序不能反：删索引项时它还要回内容表取那一行来定位 token）
        from db.fts_shape import fts_delete_chunk, fts_insert_chunk
        row=conn.execute("SELECT id,paper_id FROM chunks WHERE paper_id='target'").fetchone()
        fts_delete_chunk(conn,row[0])
        conn.execute('UPDATE chunks SET text=?',(raw,))
        fts_insert_chunk(conn,row[0],raw,row[1])
    before=db.read_bytes()
    question='解释公式(5)、(6) 中 `unknown_spelling` 的定义。'
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store);monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    captured={}
    class Client:
        def iter_chat_full(self,system,user,**kwargs):
            captured.update(system=system,user=user)
            yield dict(text='mock answer, not a scientific grade')
            yield dict(text='',done=True,completion_observed=True)
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
    async def run():
        return [json.loads(event.decode()[6:]) async for event in chat.stream_chat_response(sid,question,paper_id='target')]
    events=asyncio.run(run());done=next(e for e in events if e['type']=='done')
    notice=next(e for e in events if e['type']=='local_search_status')
    saved=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
    assert any(s.get('formula_candidates') for s in saved['sources']), '指定号原文候选必须实际投递'
    source=next(s for s in saved['sources'] if s.get('formula_candidates'))
    assert 'q(s)=exp(Q(s)\x00)/Z\n(5)' in source['snippet']
    assert source['snippet'] in captured['user']
    assert source['formula_evidence']['state']=='needs_review'
    assert 'control_characters_in_math_candidate' in source['formula_evidence']['issues']
    assert source['formula_candidates'][0]['equation_numbers']==[5]
    assert source['formula_candidates'][0]['meaning_verified'] is False
    lookup=saved['local_search']['question_coverage']['formula_lookup']['equation_lookup']
    assert lookup['candidate']==[{'question':1,'numbers':[5]}]
    assert lookup['missing']==[{'question':1,'numbers':[6]}]
    assert '本轮尚未投递公式号：6' in captured['user']
    assert '不据残片给出确定推导' in captured['user']
    assert saved['sources']==done['sources']
    assert saved['local_search']['question_coverage']==notice['question_coverage']
    assert 'q(s)=exp' not in captured['system']
    assert before==db.read_bytes()
