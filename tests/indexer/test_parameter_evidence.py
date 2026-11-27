"""真实 SQLite → 聊天引用/提示词，检查参数在展示窗内及离线边界。"""
import asyncio
import json
import sqlite3
import struct

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer import parameter_evidence as parameters
from indexer.question_coverage import select_question_evidence


@pytest.fixture
def library(tmp_path, monkeypatch):
    db = tmp_path / 'papers.db'
    conn = sqlite3.connect(db)
    init_db(conn)
    for pid in ('target', 'foreign'):
        conn.execute('INSERT INTO papers(id,title) VALUES (?,?)', (pid, pid))
    rows = [('method','target','Method','The inputs are perturbed observations.',[1.,0.,0.]),
            ('failure','target','Limitations','The failure assumption excludes nonstationary noise.',[0.,1.,0.]),
            ('setup','target','Implementation Details','Background text. '*300 +
             'We use default N=17 candidate passages, K=4 pool items and λ=0.3 diversity weight.',[0.,0.,1.]),
            ('ablation','target','Ablation','We compare N=91, K=8 and λ=0.9.',[0.,0.,1.]),
            ('refs','target','References','Default N=90, K=90 and λ=0.9 in another work.',[0.,0.,1.]),
            ('note','target','TLDR','We use default N=80, K=80 and λ=0.8.',[0.,0.,1.]),
            ('foreign','foreign','Implementation Details','Default N=99, K=99, λ=0.9 and Z=23.',[0.,0.,1.]),
            ('same_numbers','target','Results','Measured recall=17 and precision=4; diversity=0.3.',[0.,0.,1.])]
    ids = {}
    for seq, (name,pid,sec,text,vec) in enumerate(rows):
        cid = conn.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',
                           (pid,seq,sec,text)).lastrowid
        ids[name] = cid
        conn.execute('INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)',(text,cid,pid))
        conn.execute('INSERT INTO embeddings(chunk_id,dim,vector,model) VALUES (?,?,?,?)',
                     (cid,3,struct.pack('3f',*vec),'bge-m3'))
    conn.commit(); conn.close()
    monkeypatch.setenv('PAPER_RETRIEVAL_LEGS','vector')
    return db,ids


QUERY = 'Which inputs are used? 默认 N、K 和 λ 参数分别是多少？Which failure assumptions are made?'


def test_offline_parameter_window_reaches_chat_prompt_without_foreign_notes_or_refs(library, monkeypatch):
    from app.backend import chat
    db, ids = library
    monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    monkeypatch.setattr(chat,'_rag_block_limit',lambda scoped:400)
    calls = []
    def unavailable(self,q,timeout=None):
        calls.append(q)
        return None
    monkeypatch.setattr(PaperRetriever,'_embed_query',unavailable)
    sources,status = chat.retrieve_sources_detailed(QUERY,paper_id='target')
    parameter = next(s for s in sources if s['parameter_keys'])
    assert parameter['chunk_id'] == ids['setup']
    assert parameter['parameter_keys'] == ['K','N','λ']
    assert all(token in parameter['snippet'] for token in ('N=17','K=4','λ=0.3'))
    assert '前省略' in parameter['snippet'] and '块内字符' in parameter['snippet']
    assert parameter['parameter_excerpt']['start'] > 400
    assert parameter['evidence_origin'] == 'unverified_excerpt'
    assert all(s['paper_id']=='target' for s in sources)
    lookup = status['question_coverage']['parameter_lookup']
    assert lookup['matched_keys'] == ['K','N','λ'] and lookup['missing_keys'] == []
    assert status['question_coverage']['searched'] == 0
    assert len(calls) <= 1   # 无子问题 HTTP 重试；只允许原检索的一次尝试。
    assert chat.local_search_notice(status)['question_coverage']['parameter_lookup'] == lookup
    prompt = chat.build_context_text(sources,scoped=True)
    assert 'N=17' in prompt and '赋值是否为默认值' in prompt


def test_parameter_companions_preserve_other_question_candidates(library, monkeypatch):
    db,ids=library
    r=PaperRetriever(str(db)); r.semantic_status={'state':'used'}
    def embed(q,timeout=None):
        if 'inputs' in q: return [1.,0.,0.]
        if 'failure' in q: return [0.,1.,0.]
        return [0.,0.,1.]
    monkeypatch.setattr(r,'_embed_query',embed)
    original=r._hydrate([ids['ablation'],ids['same_numbers']],{})
    hits,status=select_question_evidence(r,QUERY,original,'target',text_limit=400)
    assert {ids['setup'],ids['method'],ids['failure']} <= {h['chunk_id'] for h in hits}
    assert len(hits)<=4 and status['candidate_questions']==[1,2,3]
    assert all(h['score_basis']=='question_coverage' for h in hits)


@pytest.mark.parametrize('opts, expected', [
    ({'section':'Ablation'},'ablation'),
    ({'exclude_chunks':['setup']},'ablation'),
    ({'section':'Results'},None),
    ({'section':'References'},None),
    ({'section':'TLDR'},None),
])
def test_filters_apply_before_candidates(library, opts, expected):
    db,ids=library
    opts=dict(opts)
    if 'exclude_chunks' in opts: opts['exclude_chunks']=[ids[x] for x in opts['exclude_chunks']]
    hits,status=parameters.find_parameter_evidence(PaperRetriever(str(db)),[QUERY],'target',**opts)
    assert [h['chunk_id'] for h in hits] == ([] if expected is None else [ids[expected]])
    assert all(h['paper_id']=='target' for h in hits)
    if expected is None: assert status['missing_keys']


def test_absent_symbol_does_not_borrow_same_values(library):
    db,ids=library
    r=PaperRetriever(str(db)); r.semantic_status={'state':'unavailable'}
    original=r._hydrate([ids['method']],{})
    hits,status=select_question_evidence(r,'默认 Z 参数是多少？',original,'target')
    assert [h['chunk_id'] for h in hits]==[ids['method']]
    assert status['parameter_lookup']['matched_keys']==[]
    assert status['parameter_lookup']['missing_keys']==['Z']


@pytest.mark.parametrize('query, expected', [
    ('默认N和K参数是多少？',['N','K']),
    ('What are the default N, Tmax and lambda settings?',['N','Tmax','λ']),
    ('设置 `k` 和 batch_size 参数是多少？',['k','batch_size']),
    ('请不要查参数 N，只解释原理？',[]),
    ('Do not report default N parameters?',[]),
    ('N 能当成正确概率吗？',[]),
    ('默认学习率是多少？',['learning_rate']),
])
def test_explicit_symbols_and_negation(query,expected):
    assert parameters.parameter_keys(query)==expected


def test_assignment_must_be_literal_and_complete():
    spans=parameters._assignments('N=17.5e-3; K>=4; K in {4,8}; Ns=17; λ=0.3abc; λ=0.2',['N','K','λ'])
    assert [key for _,_,key in spans]==['N','λ']


def test_small_window_reports_only_delivered_keys(library):
    db,ids=library
    conn=sqlite3.connect(db)
    conn.execute('UPDATE chunks SET text=? WHERE id=?',
                 ('Default N=17. '+'filler '*200+'We use K=4.',ids['setup']))
    conn.commit();conn.close()
    hits,status=parameters.find_parameter_evidence(PaperRetriever(str(db)),['默认 N 和 K 参数是多少？'],
                                                  'target',section='Implementation Details',text_limit=150)
    assert len(hits)==1 and len(hits[0]['parameter_keys'])==1
    assert len(status['missing_keys'])==1
    snippet=parameters.parameter_snippet(hits[0]['text'],hits[0]['parameter_excerpt'],150)
    for key in hits[0]['parameter_keys']: assert key+'=' in snippet
    for key in status['missing_keys']: assert key+'=' not in snippet


def test_bounded_scan_is_reported_and_original_survives(library,monkeypatch):
    db,ids=library
    monkeypatch.setattr(parameters,'MAX_ROWS',2)
    r=PaperRetriever(str(db));r.semantic_status={'state':'unavailable'}
    original=r._hydrate([ids['method']],{})
    hits,status=select_question_evidence(r,QUERY,original,'target')
    assert hits==original
    lookup=status['parameter_lookup']
    assert lookup['state']=='partial' and lookup['stop']=='scan_limit'
    assert lookup['scanned_chunks']==2


def test_missing_database_is_not_created_and_error_is_sanitized(tmp_path):
    path=tmp_path/'secret-location.db'
    hits,status=parameters.find_parameter_evidence(PaperRetriever(str(path)),['默认 N 参数是多少？'],'target')
    assert hits==[] and status['state']=='unavailable'
    assert not path.exists() and 'secret-location' not in json.dumps(status)


def test_multiple_papers_never_enable_parameter_lookup(library):
    db,_=library
    assert parameters.find_parameter_evidence(PaperRetriever(str(db)),[QUERY],['target','foreign'])==([], {})


def test_summary_marker_enters_prompt_without_claiming_verified_original():
    from app.backend import chat
    assert parameters.excerpt_origin('TLDR','text')=='summary_or_note'
    assert parameters.excerpt_origin('Methods','自动生成摘要: N=7')=='summary_or_note'
    assert parameters.excerpt_origin('Abstract','作者摘要')=='unverified_excerpt'
    prompt=chat.build_context_text([{'n':1,'snippet':'N=80','evidence_origin':'summary_or_note'}],scoped=True)
    assert '不能代替已核实正文' in prompt


def test_stream_history_keeps_parameter_notice_on_generation_failure(library,monkeypatch,tmp_path):
    from app.backend import chat
    from app.backend.session import SessionStore
    db,_=library
    monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store)
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
    def failure(*a,**kw):
        raise RuntimeError('local generation deliberately unavailable')
        yield {}
    monkeypatch.setattr(chat,'iter_reply_deltas',failure)
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不得调用其它生成模型'))
    async def run():
        return [json.loads(raw.decode()[6:]) async for raw in chat.stream_chat_response(sid,QUERY,paper_id='target')]
    events=asyncio.run(run())
    notice=next(e for e in events if e['type']=='local_search_status')['question_coverage']['parameter_lookup']
    saved=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
    assert saved['local_search']['question_coverage']['parameter_lookup']==notice
    assert notice['matched_keys']==['K','N','λ']
    assert saved['generation_status']=='failed'


def test_short_window_in_middle_contains_entire_assignment(library):
    db,ids=library
    text='prefix '*70+'Default N=17.'+' suffix'*100
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE chunks SET text=? WHERE id=?',(text,ids['setup']))
    hits,_=parameters.find_parameter_evidence(PaperRetriever(str(db)),['默认 N 参数是多少？'],
        'target',section='Implementation Details',text_limit=60)
    assert len(hits)==1
    hit=hits[0]
    snippet=parameters.parameter_snippet(hit['text'],hit['parameter_excerpt'],60)
    assert hit['parameter_keys']==['N'] and 'N=17' in snippet
    assert hit['parameter_excerpt']['end']-hit['parameter_excerpt']['start']<=60
    assert hit['parameter_excerpt']['start']>0


@pytest.mark.parametrize('excerpt',[{'start':-1,'end':2},{'start':True,'end':2},
                                    {'start':0,'end':999},{'start':2,'end':1}])
def test_invalid_excerpt_does_not_silently_show_wrong_range(excerpt):
    assert parameters.parameter_snippet('Default N=17',excerpt,100) is None


def test_units_do_not_trigger_symbol_lookup():
    assert parameters.parameter_keys('GPU 默认功耗多少 Wh？')==[]


def test_existing_symbol_definitions_survive_parameter_slot_competition(library,monkeypatch):
    db,ids=library
    conn=sqlite3.connect(db)
    conn.execute('UPDATE chunks SET text=? WHERE id=?',
                 ('The score X measures relevance. The score Y measures specificity.',ids['method']))
    conn.commit();conn.close()
    r=PaperRetriever(str(db));r.semantic_status={'state':'used'}
    # 故意让定义子问题的语义候选指向概述，定义句在整句候选中。
    monkeypatch.setattr(r,'_embed_query',lambda *a,**kw:[0.,0.,1.])
    original=r._hydrate([ids['method'],ids['ablation'],ids['failure']],{})
    q='X 和 Y 分别表示什么？默认 N、K 和 λ 参数是多少？失败假设是什么？'
    hits,_=select_question_evidence(r,q,original,'target',text_limit=400)
    definition=next(h for h in hits if h['chunk_id']==ids['method'])
    assert definition['definition_keys']==['X','Y']
    assert 1 in definition['question_indices']
    assert ids['setup'] in [h['chunk_id'] for h in hits] and len(hits)<=4


def test_embedded_nul_cannot_hide_following_parameter_assignment(library):
    db,ids=library
    text='Extracted prefix\x00 Default N=17 and K=4.'
    conn=sqlite3.connect(db)
    conn.execute('UPDATE chunks SET text=? WHERE id=?',(text,ids['setup']))
    conn.commit();conn.close()
    hits,status=parameters.find_parameter_evidence(PaperRetriever(str(db)),['默认 N、K 参数是多少？'],
                                                  'target',section='Implementation Details')
    assert [h['chunk_id'] for h in hits]==[ids['setup']]
    assert status['matched_keys']==['K','N'] and status['missing_keys']==[]
    assert parameters.parameter_snippet(hits[0]['text'],hits[0]['parameter_excerpt'],2400)==text



def test_parameter_inside_oversized_math_is_not_reported_as_delivered(library):
    db,ids=library
    formula=r'\begin{aligned}Default N=17; '+('x=y '*100)+r'\end{aligned}'
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE chunks SET text=? WHERE id=?',('Setup. '+formula+' K=4.',ids['setup']))
    hits,status=parameters.find_parameter_evidence(PaperRetriever(str(db)),['默认 N 和 K 参数是多少？'],
                                                  'target',section='Implementation Details',text_limit=80)
    assert len(hits)==1 and hits[0]['parameter_keys']==['K']
    assert status['matched_keys']==['K'] and status['missing_keys']==['N']
    snippet=parameters.parameter_snippet(hits[0]['text'],hits[0]['parameter_excerpt'],80)
    assert 'K=4' in snippet and 'N=17' not in snippet


def test_parameter_window_expands_to_complete_small_math(library):
    db,ids=library
    formula=r'\begin{aligned}N=17\end{aligned}'
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE chunks SET text=? WHERE id=?',('prefix '*100+formula+' suffix'*100,ids['setup']))
    hits,status=parameters.find_parameter_evidence(PaperRetriever(str(db)),['默认 N 参数是多少？'],
                                                  'target',section='Implementation Details',text_limit=70)
    assert status['matched_keys']==['N']
    assert formula in parameters.parameter_snippet(hits[0]['text'],hits[0]['parameter_excerpt'],70)
