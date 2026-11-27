"""定义定位的边界与预算测试；句式命中不算正确性评分。"""
import hashlib
import sqlite3
from pathlib import Path
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.symbol_evidence import symbol_keys, select_symbol_evidence, definition_spans

@pytest.fixture
def library(tmp_path):
    path=tmp_path/'papers.db'
    with sqlite3.connect(path) as con:
        init_db(con)
        for pid in ('target','other'):
            con.execute('INSERT INTO papers(id,title) VALUES (?,?)',(pid,'Synthetic Study'))
    def add(text,sec='Method',pid='target'):
        with sqlite3.connect(path) as con:
            seq=con.execute('SELECT COALESCE(MAX(seq),-1)+1 FROM chunks WHERE paper_id=?',(pid,)).fetchone()[0]
            return con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',(pid,seq,sec,text)).lastrowid
    return path,PaperRetriever(path),add

@pytest.mark.parametrize('query',[
    '请概述全文、方法、公式和局限', '解释算法如何工作', 'Z=3 时结果如何？',
    '继续解释 Z 的含义', '不要解释符号 Z 的定义', '参考文献中 Z 的含义',
    'What does SCORE mean?', 'Write a system prompt defining Z', '```Z``` 的定义',
])
def test_ordinary_queries_keep_original_path(query):
    original=[{'chunk_id':8}]
    hits,status=select_symbol_evidence(object(),query,original,'target')
    assert hits is original and status=={}

def test_requested_symbols_are_per_question_and_case_sensitive():
    query='R/E/C 分别表示什么？默认候选数 N、证据池 K 多少？U 能当成校准正确概率吗？'
    assert symbol_keys(query)==['R','E','C','U']
    assert definition_spans('The score z is useful. Z denotes coverage. ZZZ means something.', ['Z'])==[(23,32,'Z')]

def test_long_prefix_and_nul_preserve_raw_offsets(library):
    path,r,add=library
    raw=('Background paragraph. '*160)+'\x00\nThe scalar confidence score Z is computed from agreement. It is not a probability. '
    cid=add(raw);before=hashlib.sha256(path.read_bytes()).hexdigest()
    hits,status=select_symbol_evidence(r,'Z 表示什么？',[],'target',text_limit=280)
    assert len(hits)==1 and hits[0]['chunk_id']==cid
    ex=hits[0]['symbol_excerpt'];snippet=raw[ex['start']:ex['end']]
    assert ex['start']>2000 and 'not a probability' in snippet
    assert status['candidate_keys']==['Z'] and status['meaning_verified'] is False
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before

@pytest.mark.parametrize('sec,text',[
    ('Related Work','The score Z measures coverage in an older method.'),
    ('References','[1] The score Z measures confidence.'),
    ('Research notes','The score Z measures correctness.'),
    ('Method','```python\nThe score Z measures coverage.\n```'),
    ('Method','An example system prompt: You are an assistant. The score Z measures confidence.'),
    ('Checklist','The score Z measures completeness.'),
    ('Method','3 Method\nNo definition here.\n4 Related Work\nThe score Z measures confidence.'),
])
def test_not_body_definitions_are_rejected(library,sec,text):
    _,r,add=library;add(text,sec)
    hits,status=select_symbol_evidence(r,'Z 的含义是什么？',[],'target')
    assert hits==[] and status['missing_keys']==['Z']

def test_same_chunk_stops_before_reference_header(library):
    _,r,add=library
    raw='3 Method\nThe score Z measures coverage.\nReferences\nPRIVATE REFERENCE TEXT\n'
    cid=add(raw);hits,status=select_symbol_evidence(r,'Z 表示什么？',[],'target')
    h=hits[0];e=h['symbol_excerpt']
    assert h['chunk_id']==cid and 'PRIVATE' not in raw[e['start']:e['end']]

def test_scope_section_and_excluded_chunks(library):
    _,r,add=library;cid=add('The score Z measures coverage.','Method')
    add('The score Z measures certainty.','Results');add('The score Z measures probability.','Method','other')
    hits,status=select_symbol_evidence(r,'Z 表示什么？',[],'target','Method',[cid])
    assert not hits and status['missing_keys']==['Z']
    original=[{'chunk_id':7}]
    assert select_symbol_evidence(r,'Z 表示什么？',original,['target','other'])==(original,{})

def test_valid_primary_windows_survive_definition_addition(library):
    _,r,add=library
    original=[]
    for name in ('formula_excerpt','parameter_excerpt','method_excerpt'):
        raw='A primary window whose exact text must remain unchanged.';cid=add(raw)
        original.append(dict(r._hydrate([cid],{})[0],**{name:{'start':0,'end':len(raw)}}))
    definition=add('The score Z measures coverage and is not a calibrated probability.')
    hits,status=select_symbol_evidence(r,'Z 表示什么？',original,'target',limit=4)
    assert hits[:3]==original and hits[3]['chunk_id']==definition and status['candidate_keys']==['Z']
    hits,status=select_symbol_evidence(r,'Z 表示什么？',original,'target',limit=3)
    assert hits==original and status['missing_keys']==['Z'] and status['stop']=='reference_budget'

def test_missing_definition_and_database_failure_do_not_invent_evidence(library):
    _,r,add=library;cid=add('The method is useful but no symbol is defined.');original=r._hydrate([cid],{})
    hits,status=select_symbol_evidence(r,'Z 表示什么？',original,'target')
    assert hits==original and status['state']=='not_located'
    r.db_path=Path('/missing/papers.db')
    hits,status=select_symbol_evidence(r,'Z 表示什么？',original,'target')
    assert hits is original and status['state']=='unavailable' and status['stop']=='unavailable'

def test_changed_source_is_not_delivered(library,monkeypatch):
    _,r,add=library;add('The score Z measures coverage.')
    hydrate=r._hydrate
    def changed(*a,**kw):
        hits=hydrate(*a,**kw)
        for hit in hits:hit['text']='The score Z means a different thing.'
        return hits
    monkeypatch.setattr(r,'_hydrate',changed)
    hits,status=select_symbol_evidence(r,'Z 表示什么？',[],'target')
    assert hits==[] and status['stop']=='source_changed' and status['missing_keys']==['Z']

def test_bounded_scan_does_not_claim_absence(library,monkeypatch):
    import indexer.symbol_evidence as module
    _,r,add=library;add('No definition in this first chunk.');add('The score Z measures coverage.')
    monkeypatch.setattr(module,'MAX_ROWS',1)
    hits,status=select_symbol_evidence(r,'Z 表示什么？',[],'target')
    assert not hits and status['scanned_chunks']==1 and status['stop']=='scan_limit'


def test_definition_request_does_not_capture_symbols_from_prior_statement():
    assert symbol_keys('请解释公式中 M 与 K 的关系。U 是否等同该得分？')==['U']
    assert symbol_keys('What does Z mean?')==['Z']

def test_existing_notes_do_not_count_as_body_definition(library):
    _,r,add=library;cid=add('The score Z measures agreement.','Research notes')
    hits,status=select_symbol_evidence(r,'Z 表示什么？',r._hydrate([cid],{}),'target')
    assert status['candidate_keys']==[] and status['missing_keys']==['Z']

def test_partial_budget_counts_only_selected_definitions(library):
    _,r,add=library;add('The score Z measures agreement.');add('The score Q measures completeness.')
    hits,status=select_symbol_evidence(r,'Z 和 Q 表示什么？',[],'target',limit=1)
    assert len(hits)==1 and status['candidate_keys']==['Z'] and status['missing_keys']==['Q']
    assert status['stop']=='reference_budget'


def test_wrapped_formula_definition_preserves_math(library):
    _,r,add=library
    raw=r'The score \(Z\) measures evidence agreement. The update is \(Z = (a+b)/2\).'
    cid=add(raw);hits,status=select_symbol_evidence(r,'Z 表示什么？',[],'target',text_limit=200)
    assert len(hits)==1 and hits[0]['chunk_id']==cid and status['candidate_keys']==['Z']
    e=hits[0]['symbol_excerpt'];assert raw[e['start']:e['end']]==raw
    assert not definition_spans('UnderscoreZ is just a word.', ['Z'])


def test_unknown_heading_cannot_reopen_reference_tail(library):
    _,r,add=library
    add('3 Method\nNo symbol is defined here.\nReferences\n5 Other Studies\nThe score Z measures certainty.')
    hits,status=select_symbol_evidence(r,'Z 表示什么？',[],'target')
    assert hits==[] and status['missing_keys']==['Z']

def test_explicit_method_can_follow_related_work(library):
    _,r,add=library
    raw='2 Related Work\nThe score Z measures probability in prior work.\n3 Method\nThe score Z measures agreement in our method.'
    cid=add(raw);hits,status=select_symbol_evidence(r,'Z 表示什么？',[],'target')
    e=hits[0]['symbol_excerpt'];actual=raw[e['start']:e['end']]
    assert hits[0]['chunk_id']==cid and 'in our method' in actual and 'prior work' not in actual



def test_definition_request_after_two_questions_reaches_real_source_lookup(library):
    _,r,add=library
    raw='The score Z measures coverage and is not a calibrated probability.'
    cid=add(raw,'Method')
    query='输入如何处理？限制是什么？请解释 Z 的含义。'
    assert symbol_keys(query)==['Z']
    hits,status=select_symbol_evidence(r,query,[],'target')
    assert hits and hits[0]['chunk_id']==cid and status['candidate_keys']==['Z']
    ex=hits[0]['symbol_excerpt'];assert 'not a calibrated probability' in raw[ex['start']:ex['end']]
