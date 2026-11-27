"""名称/阶段候选必须经过 SQLite、展示窗口、提示词及持久化链路。"""
import asyncio
import json
import sqlite3

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.parameter_evidence import find_parameter_evidence, parameter_keys, parameter_snippet
from indexer.named_parameters import named_matches

Q = '预训练和微调的 `batch_size` 参数各是多少？两阶段学习率有什么区别？'
PRE = 'Pretraining.\nWe use a batch size of 19 and a learning rate of 3e-5.'
FINE = 'Supervised Fine-Tuning.\nWe use a batch size of 7 and a learning rate of 2e-6.'


@pytest.fixture
def library(tmp_path):
    db = tmp_path / 'papers.db'
    c = sqlite3.connect(db); init_db(c)
    for pid in ['target', 'foreign']:
        c.execute('INSERT INTO papers(id,title) VALUES (?,?)', (pid, pid))
    c.commit(); c.close()
    def add(text, section='Training Details', pid='target'):
        with sqlite3.connect(db) as c:
            cid = c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',
                            (pid, c.execute('SELECT count(*) FROM chunks').fetchone()[0],section,text)).lastrowid
            c.execute('INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)', (text,cid,pid))
        return cid
    return db, add


def lookup(db, **kwargs):
    return find_parameter_evidence(PaperRetriever(str(db)),
        ['预训练和微调的 `batch_size` 参数各是多少？', '两阶段学习率有什么区别？'], 'target', **kwargs)


def snippets(hits, limit=2400):
    return [parameter_snippet(h['text'],h['parameter_excerpt'],limit) for h in hits]


@pytest.mark.parametrize('question,expected', [
    ('默认学习率是多少？',['learning_rate']),
    ('默认 learning_rate 参数是多少？',['learning_rate']),
    ('设置 global batch size 是多少？',['global_batch_size']),
    ('设置 mini-batch size 是多少？',['mini_batch_size']),
    ('最大序列长度和权重衰减默认是多少？',['max_sequence_length','weight_decay']),
    ('两阶段学习率有什么区别？',['learning_rate']),
    ('请不要查学习率是多少，只解释原理。',[]),
    ('Do not report batch size parameters?',[]),
    ('解释学习率的原理。',[]),
])
def test_names_are_bounded_and_do_not_extract_question_values(question,expected):
    assert parameter_keys(question)==expected


@pytest.mark.parametrize('text,expected', [
    ('learning rate of 3e-5',['learning_rate']),
    ('batch_size=19',['batch_size']),
    ('a batch size of 19, and a learning rate of 3e-5.',['batch_size','learning_rate']),
    ('最大序列长度为 4,096 tokens',['max_sequence_length']),
    ('learning rate of 1 × 10 −6',[]),
    ('learning rate of 3e-5oops',[]),
    ('batch size >= 19',[]),
    ('recall of 19 and precision of 3e-5',[]),
])
def test_prose_requires_a_direct_complete_number(text,expected):
    assert sorted({m.key for m in named_matches(text,['batch_size','learning_rate','max_sequence_length'])})==expected


def test_both_stages_in_separate_chunks_are_selected(library):
    db,add=library
    a,b=add(PRE),add(FINE)
    add(PRE.replace('19','91')+'\n'+FINE.replace('7','87'),pid='foreign')
    hits,status=lookup(db)
    assert {h['chunk_id'] for h in hits}=={a,b}
    assert len(status['matched_conditions'])==4 and not status['missing_conditions']
    assert all(h['paper_id']=='target' for h in hits)
    assert all(s in ''.join(snippets(hits)) for s in ('3e-5','2e-6','of 19','of 7'))


def test_one_stage_match_cannot_claim_comparison_complete(library):
    db,add=library; add(PRE)
    # 相同数字出现在一般段落并不能补上缺失阶段。
    add('We previously discussed fine-tuning; a batch size of 7 and a learning rate of 2e-6.')
    hits,status=lookup(db)
    assert len(hits)==1
    assert len(status['matched_conditions'])==2
    assert {(r['key'],r['stage']) for r in status['missing_conditions']}=={
        ('batch_size','fine_tuning'),('learning_rate','fine_tuning')}


def test_unspecified_two_stage_question_does_not_guess_stages(library):
    db,add=library; add(PRE+'\n'+FINE)
    hits,status=find_parameter_evidence(PaperRetriever(str(db)),['两阶段学习率有什么区别？'],'target')
    assert not hits and status['missing_conditions'][0]['stage']=='unspecified_comparison'


def test_short_window_counts_only_stage_heading_and_value_shown(library):
    db,add=library; add(PRE+'\n'+('filler '*70)+'\n'+FINE)
    hits,status=lookup(db,text_limit=150)
    assert len(hits)==1 and len(status['matched_conditions'])==2
    assert len(status['missing_conditions'])==2
    shown=''.join(snippets(hits,150))
    for r in status['matched_conditions']:
        assert ('Pretraining.' if r['stage']=='pretraining' else 'Supervised Fine-Tuning.') in shown
    assert not ('of 19' in shown and 'of 7' in shown)


def test_value_without_delivered_heading_cannot_claim_stage(library):
    db,add=library; add('Pretraining.\n'+'filler '*80+'batch size of 19.')
    hits,status=lookup(db,text_limit=100)
    assert not hits and not status['matched_conditions']


def test_explicit_appendix_boundary_excludes_reference_prefix_and_next_appendix(library):
    db,add=library
    text='Author. Default batch_size=91 and learning_rate=9e-5.\nA\nTraining Details\n'+PRE+'\n'+FINE+'\nB\nUnrelated Results\nDefault batch_size=88.'
    cid=add(text,'References')
    hits,status=lookup(db)
    assert [h['chunk_id'] for h in hits]==[cid] and len(status['matched_conditions'])==4
    shown=snippets(hits)[0]
    assert 'batch_size=91' not in shown and 'batch_size=88' not in shown
    assert hits[0]['section']=='References'
    boundary=hits[0]['parameter_section_boundary']
    assert boundary['heading']=='Training Details'
    assert hits[0]['parameter_excerpt']['start']>=boundary['start']
    assert hits[0]['parameter_excerpt']['end']<=boundary['end']


@pytest.mark.parametrize('text,section', [
    (PRE+'\n'+FINE,'References'),
    ('Author, A Training Details, 2026. '+PRE+'\n'+FINE,'References'),
    ('Author.\nA\nResearch Notes\n'+PRE+'\n'+FINE,'References'),
    ('TLDR\nA\nTraining Details\n'+PRE+'\n'+FINE,'References'),
    ('A\nTraining Details\n'+PRE+'\n'+FINE,'TLDR'),
])
def test_no_arbitrary_reference_or_note_rescue(library,text,section):
    db,add=library;add(text,section)
    hits,status=lookup(db)
    assert not hits and len(status['missing_conditions'])==4


def test_explicit_reference_filter_is_not_overridden(library):
    db,add=library;add('A\nTraining Details\n'+PRE+'\n'+FINE,'References')
    assert not lookup(db,section='References')[0]


def test_stage_section_label_and_nul_preserve_source_offsets(library):
    db,add=library
    text='prefix\x00 a batch size of 19 and a learning rate of 3e-5.'
    add(text,'Pretraining');add(FINE)
    hits,status=lookup(db)
    assert len(status['matched_conditions'])==4
    assert text in snippets(hits)


def test_named_evidence_enters_chat_prompt_sse_and_reopened_history(library,monkeypatch,tmp_path):
    from app.backend import chat
    from app.backend.session import SessionStore
    db,add=library
    add('Old bibliography sentence.\nA\nTraining Details\n'+PRE+'\n'+FINE,'References')
    monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
    store=SessionStore(tmp_path/'sessions'); sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store)
    def unavailable(*a,**kw):
        raise RuntimeError('deliberate local generation failure')
        yield {}
    monkeypatch.setattr(chat,'iter_reply_deltas',unavailable)
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不得切换生成服务'))
    async def run():
        return [json.loads(raw.decode()[6:]) async for raw in chat.stream_chat_response(sid,Q,paper_id='target')]
    events=asyncio.run(run())
    done=next(e for e in events if e['type']=='done')
    sources=done['sources']; assert sources
    assert len(sources[0]['parameter_conditions'])==4
    assert sources[0]['parameter_section_boundary']['reason']=='explicit_appendix_after_reference_label'
    notice=next(e for e in events if e['type']=='local_search_status')
    assert len(notice['question_coverage']['parameter_lookup']['matched_conditions'])==4
    context=chat.build_context_text(sources,scoped=True)
    assert all(s in context for s in ('of 19','of 7','3e-5','2e-6','明确附录设置'))
    assert 'Old bibliography sentence' not in context
    saved=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
    assert saved['sources']==sources
    assert saved['local_search']['question_coverage']==notice['question_coverage']
    assert saved['generation_status']=='failed'


def test_too_many_matches_report_partial_lookup(library,monkeypatch):
    from indexer import parameter_evidence
    db,add=library;add('batch_size=19. '*20+' learning_rate=3e-5.')
    monkeypatch.setattr(parameter_evidence,'MAX_MATCHES_PER_CHUNK',4)
    hits,status=find_parameter_evidence(PaperRetriever(str(db)),['默认 batch_size 和学习率是多少？'],'target')
    assert status['state']=='partial' and status['stop']=='match_limit'
    assert status['matched_keys']==['batch_size'] and status['missing_keys']==['learning_rate']


def test_question_budget_checked_before_name_scan(monkeypatch):
    from indexer import named_parameters
    monkeypatch.setattr(named_parameters,'named_keys',lambda q: pytest.fail('越界问题不应扫描名称'))
    assert parameter_keys('学习率是多少？'*1000)==[]


def test_unqualified_value_question_does_not_require_unasked_heading(library):
    db,add=library;add('Pretraining.\n'+'filler '*80+'batch size of 19.')
    hits,status=find_parameter_evidence(PaperRetriever(str(db)),['默认 batch_size 参数是多少？'],
        'target',text_limit=100)
    assert len(hits)==1 and status['matched_keys']==['batch_size']
    assert 'of 19' in snippets(hits,100)[0]


def test_stage_does_not_extend_past_explicit_results_heading(library):
    db,add=library;add(PRE+'\nResults.\nWe report a batch size of 7 and a learning rate of 2e-6.')
    hits,status=lookup(db)
    assert len(status['matched_conditions'])==2
    assert {r['stage'] for r in status['missing_conditions']}=={'fine_tuning'}
