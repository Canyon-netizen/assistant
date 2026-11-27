"""公式候选的真实 SQLite、窗口与原检索预算；候选不是原式完整性或理解成绩。"""
import sqlite3
from pathlib import Path
import struct
import json

import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer import formula_evidence as f
from indexer.question_coverage import select_question_evidence


@pytest.fixture
def library(tmp_path):
    db=tmp_path/'formula.db'
    conn=sqlite3.connect(db);init_db(conn)
    for pid in ('target','foreign'):
        conn.execute('INSERT INTO papers(id,title) VALUES (?,?)',(pid,'Fixture Paper'))
    equation=r'\begi n {aligned}x = \lambda \mathrm{rel}(q,t) - \mathrm{sim}(t,u)\end{aligned}'
    rows=[('intro','target','Introduction','The MMR method provides good results. $K$ is a symbol.',[1.,0.,0.]),
          ('math','target','Method','prose '*500+'\x00\nMMR details. rel measures relevance and sim measures similarity.\n'+equation+'\nDefault N=17.',[.6,.8,0.]),
          ('plain','target','Method','Receiver context. hi = gap(zi), qi = tanh(fq(hi)).\nThe query is reused across later stages.',[.7,0.,.7]),
          ('ref','target','References',equation,[1.,0.,0.]),
          ('note','target','TLDR',equation,[1.,0.,0.]),
          ('code','target','Method','```tex\n'+equation+'\n```',[1.,0.,0.]),
          ('param','target','Implementation Details','Default N=23 and K=5.',[1.,0.,0.]),
          ('foreign','foreign','Method',equation,[1.,0.,0.])]
    ids={}
    for seq,(name,pid,sec,text,vec) in enumerate(rows):
        cid=conn.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',(pid,seq,sec,text)).lastrowid
        ids[name]=cid
        conn.execute('INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)',(text,cid,pid))
        conn.execute('INSERT INTO embeddings(chunk_id,dim,vector,model) VALUES (?,?,?,?)',(cid,3,struct.pack('3f',*vec),'bge-m3'))
    conn.commit();conn.close()
    return db,ids,equation


def test_literal_math_window_finds_original_in_offline_paper_and_keeps_nul_offsets(library):
    db,ids,equation=library
    before=db.read_bytes()
    hits,status=f.find_formula_evidence(PaperRetriever(str(db)),['MMR 公式中 rel 和 sim 各表示什么？'],'target',text_limit=300)
    assert [h['chunk_id'] for h in hits]==[ids['math']]
    hit=hits[0];snippet=f.formula_snippet(hit['text'],hit['formula_excerpt'],300)
    assert equation in snippet and 'rel measures' in snippet
    assert hit['formula_excerpt']['start']>300
    assert status['candidate_questions']==[1] and status['missing_questions']==[]
    assert '完整性' in snippet and hit['score'] is None
    assert db.read_bytes()==before


def test_chinese_generic_formula_query_reranks_math_without_extra_network(library,monkeypatch):
    db,ids,equation=library
    r=PaperRetriever(str(db));r.semantic_status={'state':'used'}
    calls=[]
    def embed(q,timeout=None):calls.append(q);return [1.,0.,0.]
    monkeypatch.setattr(r,'_embed_query',embed)
    original=r._hydrate([ids['intro'],ids['param']],{})
    hits,status=select_question_evidence(r,'通信查询公式的输入是什么？',original,'target',text_limit=500)
    assert hits[0]['chunk_id']==ids['plain']
    assert hits[0]['formula_basis']=='semantic_math_chunk'
    assert len(calls)==1 and status['searched']==1
    assert status['formula_lookup']['semantic_reranked']
    assert status['formula_lookup']['candidate_questions']==[1]
    assert len(hits)<=4 and ids['intro'] in [h['chunk_id'] for h in hits]


@pytest.mark.parametrize('options,expected',[({'section':'References'},[]),({'section':'TLDR'},[]),
    ({'section':'Introduction'},[]),({'exclude_chunks':['math']},[]),({'section':'Method'},['math'])])
def test_scope_reference_notes_code_and_filters_apply_before_selection(library,options,expected):
    db,ids,_=library;options=dict(options)
    if 'exclude_chunks' in options:options['exclude_chunks']=[ids[n] for n in options['exclude_chunks']]
    hits,_=f.find_formula_evidence(PaperRetriever(str(db)),['MMR 公式中 rel 和 sim 表示什么？'],'target',**options)
    assert [h['chunk_id'] for h in hits]==[ids[n] for n in expected]
    assert all(h['paper_id']=='target' for h in hits)


@pytest.mark.parametrize('query',['本文 `unknown_symbol` 的公式是什么？','本文 `qi_missing` 的公式是什么？'])
def test_missing_required_symbol_never_borrows_other_formula_even_with_vector(library,query):
    db,_,_=library
    hits,status=f.find_formula_evidence(PaperRetriever(str(db)),[query],'target',qvecs={1:[1.,0.,0.]})
    assert hits==[] and status['candidate_questions']==[] and status['missing_questions']==[1]


def test_generic_offline_formula_is_limited_not_paper_has_no_formula(library):
    db,_,_=library
    hits,status=f.find_formula_evidence(PaperRetriever(str(db)),['论文通信公式说明什么？'],'target')
    assert hits==[] and status['state']=='partial' and status['stop']=='semantic_unavailable'
    assert status['math_hint_chunks']>=2


@pytest.mark.parametrize('raw',['$K$','Default N=17','Cost is $5.',r'`x=log(y)`',
    '```python\nx=log(y)\n```'])
def test_symbols_parameters_prices_and_code_are_not_equation_candidates(raw):
    assert not f.formula_hints(raw)[0]


def test_unmarked_relation_is_only_a_hint_and_raw_nul_is_kept():
    text='qi = tanh\x00fq(hi)\x01 ∈ [−1,1]'
    hints,_=f.formula_hints(text)
    assert hints[0].kind=='unmarked_expression_hint'
    assert text[hints[0].start:hints[0].end]==text


def test_large_formula_and_budget_limit_cannot_count_removed_symbol(library):
    db,ids,_=library
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE chunks SET text=? WHERE id=?',(r'\begin{aligned}rel = sim + '+('x=y '*100)+r'\end{aligned}',ids['math']))
    hits,status=f.find_formula_evidence(PaperRetriever(str(db)),['rel 和 sim 的公式是什么？'],'target',text_limit=50)
    assert hits==[] and status['candidate_questions']==[] and status['missing_questions']==[1]


@pytest.mark.parametrize('limit_name,value',[('MAX_ROWS',1),('MAX_SCAN_CHARS',40),('MAX_WINDOWS',0),('MAX_TEXT_CHARS',40)])
def test_scan_and_window_limits_are_reported_without_losing_original(library,monkeypatch,limit_name,value):
    db,ids,_=library;monkeypatch.setattr(f,limit_name,value)
    r=PaperRetriever(str(db));r.semantic_status={'state':'unavailable'}
    original=r._hydrate([ids['intro']],{})
    hits,status=select_question_evidence(r,'MMR 公式中 rel 和 sim 各表示什么？',original,'target',text_limit=100)
    assert hits==original
    assert status['formula_lookup']['state']=='partial'
    assert status['formula_lookup']['missing_questions']==[1]


def test_delivery_budget_recomputes_candidates_from_final_sources(library):
    db,ids,_=library
    r=PaperRetriever(str(db));hits,status=f.find_formula_evidence(r,['rel 和 sim 的公式是什么？'],'target')
    assert status['candidate_questions']==[1]
    f.update_formula_status(status,r._hydrate([ids['intro']],{}))
    assert status['candidate_questions']==[] and status['missing_questions']==[1]


@pytest.mark.parametrize('mutation',['dim','model','blob','negative','nan'])
def test_bad_or_nonpositive_vectors_cannot_supply_generic_math_candidate(library,mutation):
    db,ids,_=library
    with sqlite3.connect(db) as conn:
        if mutation=='dim':conn.execute('UPDATE embeddings SET dim=4')
        elif mutation=='model':conn.execute("UPDATE embeddings SET model='other-model'")
        elif mutation=='blob':conn.execute("UPDATE embeddings SET vector=X'00'")
        elif mutation=='nan':conn.execute('UPDATE embeddings SET vector=?',(struct.pack('3f',float('nan'),0,0),))
        else:conn.execute('UPDATE embeddings SET vector=?',(struct.pack('3f',-1,0,0),))
    hits,status=f.find_formula_evidence(PaperRetriever(str(db)),['通信公式说明什么？'],'target',qvecs={1:[1.,0.,0.]})
    assert hits==[] and not status['semantic_reranked']
    assert status['missing_questions']==[1]


def test_source_changed_between_scan_and_hydration_is_not_given_old_offsets(library,monkeypatch):
    db,_,_=library;r=PaperRetriever(str(db));hydrate=r._hydrate
    monkeypatch.setattr(r,'_hydrate',lambda *a:[dict(h,text='replacement text') for h in hydrate(*a)])
    hits,status=f.find_formula_evidence(r,['rel 和 sim 的公式是什么？'],'target')
    assert hits==[] and status['stop']=='source_changed'


def test_missing_database_is_not_created_and_failure_is_sanitized(tmp_path):
    path=tmp_path/'secret-paper-location.db'
    hits,status=f.find_formula_evidence(PaperRetriever(str(path)),['rel 和 sim 的公式是什么？'],'target')
    assert not path.exists() and hits==[] and status['state']=='unavailable'
    assert 'secret-paper' not in json.dumps(status)


@pytest.mark.parametrize('query',['概括方法的核心思想？','不要查找公式，只总结实验？','Do not find the equation.','公式'*4000],ids=['ordinary','negated-zh','negated-en','overlong'])
def test_non_formula_negated_and_overlong_queries_do_not_activate_lookup(query):
    assert not f.formula_requests([query])


def test_single_paper_only_and_no_required_greek_alias_rewriting():
    assert f.find_formula_evidence(None,['rel 的公式是什么？'],['a','b'])==([],{})
    request=f.formula_requests(['λ 的原式是什么？'])[0]
    raw=r'x=\lambda \mathrm{sim}(a,b)'
    description=f.window_description(raw,0,len(raw),request)
    assert description and description['matched_terms']==['λ']
    assert raw==r'x=\lambda \mathrm{sim}(a,b)'



def test_named_greek_subscript_is_not_replaced_by_different_variable():
    request=f.formula_requests(['βt 的原式如何定义？'])[0]
    assert request['required_terms']==['βt']
    assert f.window_description('x=βq * y',0,8,request) is None
    raw=r'x=\beta_{t} * y'
    assert f.window_description(raw,0,len(raw),request)


@pytest.mark.parametrize('far_apart',[False,True])
def test_same_chunk_parameter_window_does_not_claim_omitted_formula(library,far_apart):
    db,ids,_=library
    text='Default N=17.\n'+('filler '*100 if far_apart else '')+r'\begin{aligned}rel=sim(q,t)\end{aligned}'
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE chunks SET text=? WHERE id=?',(text,ids['math']))
        conn.execute('UPDATE chunks SET section=? WHERE id=?',('Implementation Details',ids['math']))
        conn.execute('DELETE FROM chunks WHERE id=?',(ids['param'],))
    r=PaperRetriever(str(db));r.semantic_status={'state':'unavailable'}
    hits,status=select_question_evidence(r,'默认 N 参数是多少？rel 和 sim 的公式是什么？',r._hydrate([ids['intro']],{}),'target',text_limit=150)
    parameter=next(h for h in hits if h.get('parameter_keys'))
    assert parameter['parameter_keys']==['N']
    assert status['parameter_lookup']['matched_keys']==['N']
    if far_apart:
        assert not parameter.get('formula_candidates')
        assert status['formula_lookup']['missing_questions']==[2]
    else:
        assert parameter['formula_candidates'][0]['question']==2
        assert status['formula_lookup']['candidate_questions']==[2]


def test_hint_limit_is_reported_even_when_display_window_has_a_candidate(library,monkeypatch):
    db,ids,_=library;monkeypatch.setattr(f,'MAX_SPANS',1)
    with sqlite3.connect(db) as conn:conn.execute('UPDATE chunks SET text=? WHERE id=?',('rel=sin(x)\nsim=cos(x)',ids['math']))
    hits,status=f.find_formula_evidence(PaperRetriever(str(db)),['rel 和 sim 的公式是什么？'],'target')
    assert status['state']=='partial' and status['stop']=='hint_limit'



def test_symbol_only_in_nearby_prose_does_not_validate_unrelated_expression():
    request=f.formula_requests(['qi 的公式是什么？'])[0]
    raw='θ=2\nqi means a receiver query.'
    assert f.window_description(raw,0,len(raw),request) is None



def test_definition_question_prefers_defined_variable_over_use_as_input(library):
    db,ids,_=library
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE chunks SET text=? WHERE id=?',('h=log(qi)\nqi is used by a higher-level component.',ids['math']))
        conn.execute('UPDATE embeddings SET vector=? WHERE chunk_id=?',(struct.pack('3f',1.,0.,0.),ids['math']))
    hits,status=f.find_formula_evidence(PaperRetriever(str(db)),['qi 的公式由哪些输入得到？'],'target',qvecs={1:[1.,0.,0.]})
    assert hits[0]['chunk_id']==ids['plain']
    assert hits[0]['formula_candidates'][0]['definition_terms']==['qi']
    assert 'qi = tanh' in f.formula_snippet(hits[0]['text'],hits[0]['formula_excerpt'],2400)



def numbered_library(tmp_path,rows):
 db=tmp_path/'numbered.db';c=sqlite3.connect(db);init_db(c);c.execute('INSERT INTO papers(id,title) VALUES (?,?)',('numbered','Target equation study'))
 for n,(sec,text) in enumerate(rows):c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('numbered',n,sec,text))
 c.commit();c.close();return PaperRetriever(str(db))

@pytest.mark.parametrize('query,numbers',[
 ('解释公式 (7)、(8) 的含义',[7,8]),('Eqs. (7) and (8) explain the target',[7,8]),
 ('方程 7 和 8 是什么？',[7,8]),('Equation 7.1 means what?',[]),
 ('这是代码 `公式(7)`，请解释公式(8)。',[8]),('不要查找公式(7)，只谈实验',[]),
 ('Do not find Eq. (7).',[]),('公式(1000)是什么',[]),
])
def test_explicit_standard_formula_number_requests_have_bounded_scope(query,numbers):
 requests=f.formula_requests([query]);assert (requests[0].get('equation_numbers',[]) if requests else [])==numbers


def test_numbered_original_windows_need_not_contain_all_query_variables(tmp_path):
 r=numbered_library(tmp_path,[('Method','Target density: q(s) = exp(v/t)\n(7)\nThe target has a state normalizer. '+('Definition prose. '*8)),('Method','Candidate weights: w(s) = exp(u)/sum(exp(u))\n(8)\nHere u is the value minus entropy term. '+('Sampling prose. '*8))])
 before=Path(r.db_path).read_bytes()
 hits,status=f.find_formula_evidence(r,['公式(7)、(8) 的τ、λ与 `unknown_spelling` 如何对应？'],'numbered')
 assert [h['chunk_id'] for h in hits]==[1,2] and status['equation_lookup']['candidate']==[{'question':1,'numbers':[7,8]}]
 assert status['equation_lookup']['missing']==[{'question':1,'numbers':[]}]
 for h in hits:
  assert h['formula_basis']=='literal_numbered_expression'
  assert h['formula_candidates'][0]['meaning_verified'] is False
  assert 'unknown_spelling' in h['formula_candidates'][0]['literal_terms_not_matched']
  ex=h['formula_excerpt'];assert h['text'][ex['start']:ex['end']] in f.formula_snippet(h['text'],ex,2400)
 assert before==Path(r.db_path).read_bytes()


def test_two_requested_number_markers_in_one_source_are_not_reported_missing(tmp_path):
 raw='x = exp(y)\n(7)\nA definition sentence.\nz = log(x)\n(8)\nA second definition sentence. '
 r=numbered_library(tmp_path,[('Method',raw)])
 hits,status=f.find_formula_evidence(r,['解释公式(7)、(8)'],'numbered')
 assert len(hits)==1 and status['equation_lookup']['candidate'][0]['numbers']==[7,8]


@pytest.mark.parametrize('sec,raw',[
 ('References','x=log(y)\n(7)'),('TLDR','x=log(y)\n(7)'),('Method','```tex\nx=log(y)\n(7)\n```'),
 ('Method','Ordinary numbered paragraph.\n(7)'),('Method','As stated in Eq. (7), this is only prose.'),
])
def test_numbered_labels_do_not_borrow_references_notes_code_or_prose(tmp_path,sec,raw):
 r=numbered_library(tmp_path,[(sec,raw)]);hits,status=f.find_formula_evidence(r,['解释公式(7)'],'numbered')
 assert hits==[] and status['equation_lookup']['missing'][0]['numbers']==[7]


def test_conflicting_repeated_number_is_ambiguous_not_first_match_wins(tmp_path):
 r=numbered_library(tmp_path,[('Method','x = exp(y)\n(7)'),('Appendix','z = log(t)\n(7)')])
 hits,status=f.find_formula_evidence(r,['解释公式(7)'],'numbered')
 assert hits==[] and status['stop']=='number_ambiguous'
 assert status['equation_lookup']['ambiguous']==[{'question':1,'number':7}]


def test_exact_overlap_copy_is_one_number_candidate_with_own_source(tmp_path):
 r=numbered_library(tmp_path,[('Method','x = exp(y)\n(7)\nFirst explanation.'),('Method','x = exp(y)\n(7)\nA longer contextual explanation. '*1)])
 hits,status=f.find_formula_evidence(r,['解释公式(7)'],'numbered')
 assert len(hits)==1 and status['equation_lookup']['ambiguous']==[]


@pytest.mark.parametrize('options',[{'section':'Other'}, {'exclude_chunks':[1]}, {'text_limit':8}])
def test_number_scope_exclusion_and_window_budget_do_not_restore_missing_original(tmp_path,options):
 r=numbered_library(tmp_path,[('Method','x = exp(y)\n(7)\nDefinition.')])
 hits,status=f.find_formula_evidence(r,['解释公式(7)'],'numbered',**options)
 assert hits==[] and status['equation_lookup']['missing'][0]['numbers']==[7]


def test_final_delivery_recomputes_missing_number_after_budget_filter(tmp_path):
 r=numbered_library(tmp_path,[('Method','x = exp(y)\n(7)'),('Method','z = log(t)\n(8)')])
 hits,status=f.find_formula_evidence(r,['解释公式(7)、(8)'],'numbered');assert len(hits)==2
 f.update_formula_status(status,hits[:1]);assert status['equation_lookup']['missing'][0]['numbers']==[8]
 assert status['state']=='partial' and status['equation_lookup']['meaning_verified'] is False
