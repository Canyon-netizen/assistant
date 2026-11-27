"""从真实 SQLite 到聊天提示词，检查子问题候选选择及有界降级。"""
import json
import sqlite3
import struct

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer import question_coverage as coverage


@pytest.fixture
def library(tmp_path, monkeypatch):
    db = tmp_path/'papers.db'
    con = sqlite3.connect(db)
    init_db(con)
    for pid in ('target', 'foreign'):
        con.execute('INSERT INTO papers(id,title) VALUES (?,?)', (pid, pid))
    ids = {}
    rows = [('inputs', 'target', 'Method', 'Inputs are perturbed observations.', [.8,0.,.6]),
            ('failure', 'target', 'Limitations', 'The failure assumption excludes nonstationary noise.', [0.,.8,.6]),
            ('refs', 'target', 'References', 'A bibliography entry.', [1.,1.,0.])]
    rows += [('noise%d'%i, 'target', 'Results', 'Other outcome measurements.', [0.,0.,1.]) for i in range(6)]
    rows += [('foreign%d'%i, 'foreign', 'Method', 'Foreign inputs.', [1.,0.,0.]) for i in range(70)]
    for seq, (name, pid, section, text, vec) in enumerate(rows):
        cid = con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',
                          (pid, seq, section, text)).lastrowid
        ids[name] = cid
        con.execute('INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)', (text,cid,pid))
        con.execute('INSERT INTO embeddings(chunk_id,dim,vector,model) VALUES (?,?,?,?)',
                    (cid,3,struct.pack('3f',*vec),'bge-m3'))
    con.commit(); con.close()
    calls = []
    def embed(self, query, timeout=None):
        calls.append((query, timeout))
        if query.count('?') == 1 and 'inputs' in query:
            return [1.,0.,0.]
        if query.count('?') == 1 and 'failure' in query:
            return [0.,1.,0.]
        return [0.,0.,1.]
    monkeypatch.setattr(PaperRetriever, '_embed_query', embed)
    monkeypatch.setenv('PAPER_RETRIEVAL_LEGS', 'vector')
    return db, ids, calls


QUESTION = 'Which inputs are used? Which failure assumptions are made?'


def test_real_pipeline_reserves_both_questions_without_foreign_or_reference_blocks(library, monkeypatch):
    from app.backend import chat
    db, ids, calls = library
    monkeypatch.setattr(chat, '_papers_db_path', lambda: db)
    r = PaperRetriever(str(db))
    before = r.retrieve(QUESTION, top_k=4, paper_scope='target')
    assert ids['inputs'] not in [h['chunk_id'] for h in before]
    assert ids['failure'] not in [h['chunk_id'] for h in before]
    calls.clear()
    sources, status = chat.retrieve_sources_detailed(QUESTION, paper_id='target')
    selected = {h['chunk_id'] for h in sources}
    assert {ids['inputs'],ids['failure']} <= selected
    assert len(sources) == 4 and all(h['paper_id']=='target' for h in sources)
    assert ids['refs'] not in selected
    assert status['question_coverage']['candidate_questions'] == [1,2]
    assert len(calls) == 3 and all(0 < t <= coverage.EXTRA_SECONDS for _, t in calls[1:])
    assert all(s['score_basis']=='question_coverage' for s in sources)
    assert all(s['score'] is None for s in sources if s['question_indices'])
    assert chat.local_search_notice(status)['question_coverage'] == status['question_coverage']
    context = chat.build_context_text(sources, scoped=True)
    assert 'Inputs are perturbed' in context and 'excludes nonstationary' in context


def test_new_status_is_really_delivered_in_sse_before_generation(library, monkeypatch, tmp_path):
    import asyncio
    from app.backend import chat
    from app.backend.session import SessionStore
    db, _, _ = library
    monkeypatch.setattr(chat, '_papers_db_path', lambda: db)
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    store=SessionStore(tmp_path/'sessions')
    monkeypatch.setattr(chat,'get_store',lambda:store)
    def forbidden(*a,**kw):
        pytest.fail('事件验证不得调用任何生成模型')
    monkeypatch.setattr(chat,'iter_reply_deltas',forbidden)
    monkeypatch.setattr(chat,'generate_reply_full',forbidden)
    async def run():
        sid=store.create()['id']
        gen=chat.stream_chat_response(sid,QUESTION,paper_id='target')
        try:
            async for raw in gen:
                event=json.loads(raw.decode()[6:])
                if event.get('type')=='local_search_status':
                    return event
        finally:
            await gen.aclose()
        return {}
    event=asyncio.run(run())
    assert event['question_coverage']['candidate_questions']==[1,2]
    assert event['question_coverage']['searched']==2


def isolated_stream(library, monkeypatch, tmp_path):
    from app.backend import chat
    from app.backend.session import SessionStore
    db, _, _ = library
    monkeypatch.setattr(chat, '_papers_db_path', lambda: db)
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    store=SessionStore(tmp_path/'sessions')
    monkeypatch.setattr(chat,'get_store',lambda:store)
    return chat,store


@pytest.mark.parametrize('outcome',['success','failed','interrupted'])
def test_reopened_stream_message_retains_notice_on_all_generation_outcomes(library, monkeypatch, tmp_path, outcome):
    import asyncio
    from app.backend.session import SessionStore
    chat,store=isolated_stream(library,monkeypatch,tmp_path)
    def generation(*args,**kwargs):
        if outcome!='failed':
            yield {'text':'测试桩片段，不是模型理解成绩。'}
        if outcome!='success':
            raise RuntimeError('injected local generation failure')
    monkeypatch.setattr(chat,'iter_reply_deltas',generation)
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不能重试生成'))
    sid=store.create()['id']
    async def run():
        return [json.loads(raw.decode()[6:]) async for raw in
                chat.stream_chat_response(sid,QUESTION,paper_id='target')]
    events=asyncio.run(run())
    emitted=next(e for e in events if e['type']=='local_search_status')
    done=next(e for e in events if e['type']=='done')
    # 重新从文件读，不用 done 的内存对象代替历史回放。
    saved=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
    assert saved['role']=='assistant'
    assert saved['local_search']['question_coverage']==emitted['question_coverage']
    assert all(s['score_basis']=='question_coverage' for s in saved['sources'])
    assert bool(done['error'])==(outcome!='success')
    if outcome!='success':
        assert saved['generation_status']==outcome


def test_stopped_stream_retains_notice_with_partial_reply(library, monkeypatch, tmp_path):
    import asyncio
    from app.backend.session import SessionStore
    chat,store=isolated_stream(library,monkeypatch,tmp_path)
    def generation(*args,**kwargs):
        yield {'text':'已生成的测试桩片段。'}
    monkeypatch.setattr(chat,'iter_reply_deltas',generation)
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不得另调模型'))
    sid=store.create()['id']
    async def run():
        gen=chat.stream_chat_response(sid,QUESTION,paper_id='target')
        try:
            async for raw in gen:
                event=json.loads(raw.decode()[6:])
                if event['type']=='delta':
                    break
        finally:
            await gen.aclose()
        if chat._INTERRUPTED_SAVES:
            await asyncio.wait_for(asyncio.gather(*list(chat._INTERRUPTED_SAVES)),timeout=3)
    asyncio.run(run())
    saved=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
    assert saved['role']=='assistant' and saved['generation_status']=='stopped'
    assert saved['local_search']['question_coverage']['searched']==2
    assert '测试桩片段' in saved['content'] and saved['sources']


def test_scope_section_and_previously_shown_chunks_still_apply(library, monkeypatch):
    from app.backend import chat
    db, ids, _ = library
    monkeypatch.setattr(chat, '_papers_db_path', lambda: db)
    sources, status = chat.retrieve_sources_detailed(QUESTION, paper_id='target', section='Results',
                                                   exclude_chunks=[ids['noise0']])
    assert sources and all(s['section']=='Results' for s in sources)
    assert ids['noise0'] not in [s['chunk_id'] for s in sources]
    assert status['scoped_section'] == 'Results'


def test_first_child_failure_stops_requests_and_keeps_original(library, monkeypatch):
    db, _, calls = library
    r = PaperRetriever(str(db))
    before = r.retrieve(QUESTION, top_k=4, paper_scope='target')
    def fail(self, q, timeout=None):
        calls.append((q,timeout))
        raise RuntimeError('http://unit:private_secret@invalid')
    monkeypatch.setattr(PaperRetriever, '_embed_query', fail)
    calls.clear()
    after, status = coverage.select_question_evidence(r, QUESTION, before, 'target')
    assert after == before and len(calls)==1
    assert status['state']=='partial' and status['stop']=='unavailable'
    assert 'private_secret' not in json.dumps(status)


def test_failure_after_one_child_preserves_completed_candidate(library, monkeypatch):
    db, ids, _ = library
    r = PaperRetriever(str(db))
    before = r.retrieve(QUESTION, top_k=4, paper_scope='target')
    def embed(self, q, timeout=None):
        return [1.,0.,0.] if 'inputs' in q else None
    monkeypatch.setattr(PaperRetriever, '_embed_query', embed)
    hits, status = coverage.select_question_evidence(r, QUESTION, before, 'target')
    assert ids['inputs'] in [h['chunk_id'] for h in hits]
    assert len(hits)==4 and status['searched']==1 and status['state']=='partial'


def test_already_selected_top_band_candidate_is_preserved(library, monkeypatch):
    db, ids, _ = library
    r = PaperRetriever(str(db))
    r.semantic_status = {'state':'used'}
    original = r._hydrate([ids['noise0'],ids['inputs'],ids['failure']], {})
    monkeypatch.setattr(r,'_vector_search',lambda v,**kw: [ids['refs'],ids['inputs'],ids['failure']])
    monkeypatch.setattr(r,'_embed_query',lambda q,**kw:[1.,0.,0.])
    hits, status = coverage.select_question_evidence(r, QUESTION, original, 'target')
    assert hits[0]['chunk_id']==ids['inputs']
    assert hits[0]['question_indices']==[1,2]
    assert len({h['chunk_id'] for h in hits})==len(hits)
    assert status['candidate_questions']==[1,2]


@pytest.mark.parametrize('kwargs', [{'limit':1}, {'section':'References'}, {'paper_scope':''}])
def test_unsupported_or_small_scope_does_not_add_requests(library, kwargs):
    db, _, calls = library
    r = PaperRetriever(str(db)); r.semantic_status={'state':'used'}
    opts={'paper_scope':'target'}; opts.update(kwargs)
    assert coverage.select_question_evidence(r,QUESTION,[],**opts)==([], {})
    assert calls==[]


@pytest.mark.parametrize('query', ['What references are cited? Which references came next?',
                                  '继续？还可以继续吗？'])
def test_bibliography_and_continuation_order_is_untouched(library, query):
    db, _, calls = library
    r=PaperRetriever(str(db)); r.semantic_status={'state':'used'}
    assert coverage.select_question_evidence(r,query,[],'target')==([], {})
    assert calls==[]


@pytest.mark.parametrize('state', ['unavailable','disabled','no_vectors'])
def test_failed_or_disabled_whole_query_cannot_trigger_more_embedding(library, state):
    db, _, calls = library
    r=PaperRetriever(str(db)); r.semantic_status={'state':state}
    hits,status=coverage.select_question_evidence(r,QUESTION,[],'target')
    assert hits==[] and status['state']=='partial' and status['stop']=='semantic_unavailable'
    assert status['questions']==2 and status['searched']==0 and status['answer_coverage_verified'] is False
    assert calls==[]


def test_request_count_is_bounded_and_extra_questions_are_reported(library):
    db, _, calls = library
    r=PaperRetriever(str(db)); r.semantic_status={'state':'used'}
    questions=' '.join('What question number %d?'%i for i in range(8))
    _, status=coverage.select_question_evidence(r,questions,[],'target')
    assert len(calls)==3 and status['questions']==8 and status['state']=='partial'
    assert status['stop']=='request_limit'


def test_deadline_prevents_next_request(library, monkeypatch):
    db, ids, calls = library
    r=PaperRetriever(str(db)); r.semantic_status={'state':'used'}
    clock=iter([0.,0.1,6.])
    monkeypatch.setattr(coverage.time,'monotonic',lambda:next(clock))
    hits,status=coverage.select_question_evidence(r,QUESTION,[],'target')
    assert len(calls)==1 and ids['inputs'] in [h['chunk_id'] for h in hits]
    assert status['stop']=='budget'


@pytest.mark.parametrize('query,expected', [
    ('不能假定校准。U 是正确概率吗？不要忽略噪声。N 是多少？请简洁回答。',
     ['不能假定校准。U 是正确概率吗？','不要忽略噪声。N 是多少？']),
    ('The task is “Why?”; what is evaluated? Which data are held out?',
     ['The task is “Why?”; what is evaluated?','Which data are held out?']),
    ('Read https://example.org/?q=1 first. What is the input? Which errors remain?',
     ['Read https://example.org/?q=1 first. What is the input?','Which errors remain?']),
    ('论文的贡献、方法和局限是什么？', []),
    ('x'*6001+' what now? which next?', []),
])
def test_only_explicit_questions_are_split_without_removing_negation(query,expected):
    assert coverage.explicit_questions(query)==expected


def test_budgeted_embedding_reuses_backend_and_sends_once(monkeypatch):
    from core import embed_limits
    from core.embed_limits import Backend
    r=PaperRetriever('unused'); r._backend_cache=Backend('llama-server','/v1/embeddings',True)
    monkeypatch.setattr(r,'_backend',lambda:pytest.fail('预算内不能额外探测'))
    calls=[]
    def embed(url,model,q,**kw):
        calls.append(kw); return [1.],0,''
    monkeypatch.setattr(embed_limits,'embed_one',embed)
    assert r._embed_query('only a query',timeout=1.25)==[1.]
    assert len(calls)==1 and calls[0]['timeout']==1.25
    assert calls[0]['ladder']==(embed_limits.HARD_INPUT_CHARS,)


def test_budgeted_embedding_without_cached_backend_does_not_probe(monkeypatch):
    r=PaperRetriever('unused')
    monkeypatch.setattr(r,'_backend',lambda:pytest.fail('不得无预算探测'))
    assert r._embed_query('query',timeout=0.2) is None


@pytest.mark.parametrize('tail',['Please explain failure assumptions.','请解释失效假设。'])
def test_final_content_request_reaches_real_sqlite_selection_and_context(library,monkeypatch,tail):
    from app.backend import chat
    db,ids,calls=library;monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    query='Which inputs are used? Which outcomes are measured? '+tail
    def embed(self,q,timeout=None):
        calls.append((q,timeout))
        if q==tail:return [0.,1.,0.]
        if q=='Which inputs are used?':return [1.,0.,0.]
        return [0.,0.,1.]
    monkeypatch.setattr(PaperRetriever,'_embed_query',embed)
    sources,status=chat.retrieve_sources_detailed(query,paper_id='target')
    plan=status['question_coverage']
    assert plan['questions']==3 and plan['searched']==3 and plan['request_text']==query
    assert plan['request_parts'][-1]['text']==tail and plan['request_parts'][-1]['kind']=='trailing_request'
    assert ids['failure'] in [s['chunk_id'] for s in sources]
    assert 3 in next(s['question_indices'] for s in sources if s['chunk_id']==ids['failure'])
    assert 'excludes nonstationary' in chat.build_context_text(sources,scoped=True)
    assert [q for q,_ in calls].count(tail)==1


def test_fourth_request_is_saved_but_does_not_increase_embedding_budget(library):
    db,_,calls=library;r=PaperRetriever(str(db));r.semantic_status={'state':'used'}
    query='Which inputs are used? Which failure assumptions are made? Which outcomes are measured? Please distinguish method from validation.'
    _,status=coverage.select_question_evidence(r,query,[],'target')
    assert status['questions']==4 and status['searched']==3 and len(calls)==3
    assert status['stop']=='request_limit' and status['state']=='partial'
    assert status['request_parts'][-1]['id']==4 and status['request_parts'][-1]['text'].startswith('Please distinguish')


def test_tail_request_and_partial_status_survive_real_stream_and_history(library,monkeypatch,tmp_path):
    import asyncio
    from app.backend.session import SessionStore
    chat,store=isolated_stream(library,monkeypatch,tmp_path)
    query='Which inputs are used? Which outcomes are measured? Please explain failure assumptions.'
    def controlled(*args,**kwargs):
        yield {'text':'受控边界回复，不是模型理解成绩。'}
    monkeypatch.setattr(chat,'iter_reply_deltas',controlled)
    async def run():
        sid=store.create()['id'];events=[]
        async for raw in chat.stream_chat_response(sid,query,paper_id='target'):
            events.append(json.loads(raw.decode()[6:]))
        return sid,events
    sid,events=asyncio.run(run());event=next(e for e in events if e['type']=='local_search_status')
    saved=SessionStore(store.dir).load(sid)['messages'][-1]
    assert saved['content']=='受控边界回复，不是模型理解成绩。'
    assert saved['local_search']['question_coverage']==event['question_coverage']
    assert event['question_coverage']['request_parts'][-1]['kind']=='trailing_request'
    assert event['question_coverage']['request_parts'][-1]['text']=='Please explain failure assumptions.'


@pytest.mark.parametrize('clipped',['','target'])
def test_request_association_uses_actual_readable_delivery_not_pre_clip_candidate(library,monkeypatch,clipped):
    from app.backend import chat
    db,ids,_=library;monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    retriever=PaperRetriever(str(db));retriever.semantic_status={'state':'used'}
    selected,_=coverage.select_question_evidence(retriever,QUESTION,[],'target')
    assert next(h for h in selected if h['chunk_id']==ids['failure'])['question_indices']==[2]
    clip=chat._clip_block_detailed
    def controlled(raw,limit):
        text,offset,formula=clip(raw,limit)
        return (clipped,offset,formula) if 'failure assumption' in raw else (text,offset,formula)
    monkeypatch.setattr(chat,'_clip_block_detailed',controlled)
    sources,status=chat.retrieve_sources_detailed(QUESTION,paper_id='target')
    row=next(s for s in sources if s['chunk_id']==ids['failure'])
    assert row['snippet']==clipped and row['question_indices']==[]
    assert 2 not in status['question_coverage']['candidate_questions']
    assert status['question_coverage']['searched']==2 and status['question_coverage']['request_parts'][1]['id']==2


def test_note_candidate_is_not_displayed_as_delivered_original_request_evidence(library,monkeypatch):
    from app.backend import chat
    db,ids,_=library;monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    con=sqlite3.connect(db);con.execute('UPDATE chunks SET section=? WHERE id=?',('Research notes',ids['failure']));con.commit();con.close()
    retriever=PaperRetriever(str(db));retriever.semantic_status={'state':'used'}
    selected,_=coverage.select_question_evidence(retriever,QUESTION,[],'target')
    assert next(h for h in selected if h['chunk_id']==ids['failure'])['question_indices']==[2]
    sources,status=chat.retrieve_sources_detailed(QUESTION,paper_id='target')
    row=next(s for s in sources if s['chunk_id']==ids['failure'])
    assert row['evidence_origin']=='summary_or_note' and row['question_indices']==[]
    assert 2 not in status['question_coverage']['candidate_questions']


FOCUS_HISTORY='Which old context is first? Which old context is second? Which old context is third?'
FOCUS_CURRENT='它的 inputs 是什么？failure assumptions 如何限定？'


def test_followup_uses_current_requests_not_first_three_historical_questions(library,monkeypatch):
    from app.backend import chat
    db,ids,calls=library;monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    query=chat.build_search_query(FOCUS_CURRENT,[dict(role='user',content=FOCUS_HISTORY)])
    assert query.startswith(FOCUS_HISTORY)
    def embed(self,q,timeout=None):
        calls.append((q,timeout))
        if q=='它的 inputs 是什么？':return [1.,0.,0.]
        if q=='failure assumptions 如何限定？':return [0.,1.,0.]
        return [0.,0.,1.]
    monkeypatch.setattr(PaperRetriever,'_embed_query',embed)
    baseline,old=chat.retrieve_sources_detailed(query,paper_id='target')
    assert old['question_coverage']['searched']==3 and old['question_coverage']['questions']==5
    assert ids['failure'] not in [s['chunk_id'] for s in baseline]
    calls.clear()
    sources,status=chat.retrieve_sources_detailed(query,paper_id='target',current_request=FOCUS_CURRENT)
    plan=status['question_coverage']
    assert plan['request_text']==FOCUS_CURRENT and plan['questions']==2 and plan['searched']==2
    assert plan['request_basis']=='current_message' and status['request_focus']['context_used'] is True
    assert plan['candidate_questions']==[1,2] and {ids['inputs'],ids['failure']}<={s['chunk_id'] for s in sources}
    assert [q for q,_ in calls]==[query,'它的 inputs 是什么？','failure assumptions 如何限定？']
    assert 'excludes nonstationary' in chat.build_context_text(sources,scoped=True)
    assert chat.local_search_notice(status)['request_focus']==status['request_focus']


@pytest.mark.parametrize('value',['',False,123,'x'*6001])
def test_invalid_current_request_keeps_topic_sources_without_replaying_history(library,monkeypatch,value):
    from app.backend import chat
    db,_,calls=library;monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    sources,status=chat.retrieve_sources_detailed(FOCUS_HISTORY,paper_id='target',current_request=value)
    assert sources and len(calls)==1
    assert status['request_focus']['state']=='unavailable' and status['request_focus']['request_text'] is None
    assert 'question_coverage' not in status


def test_only_current_request_drives_scientific_planners(library,monkeypatch):
    from app.backend import chat
    import indexer.method_evidence as method
    import indexer.overview_evidence as overview
    import indexer.study_evidence as study
    import indexer.symbol_evidence as symbol
    db,_,_=library;monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    seen=[]
    def planner(r,q,hits,*a,**kw):seen.append(q);return hits,{}
    for module,name in [(method,'select_method_evidence'),(overview,'select_overview_evidence'),(study,'select_study_evidence'),(symbol,'select_symbol_evidence')]:monkeypatch.setattr(module,name,planner)
    chat.retrieve_sources_detailed(FOCUS_HISTORY+' '+FOCUS_CURRENT,paper_id='target',current_request=FOCUS_CURRENT)
    assert seen==[FOCUS_CURRENT]*4
