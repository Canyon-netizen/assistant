"""通用模拟设置必须绑定原文名称，经过真实 SQLite/展示窗/持久化。"""
import asyncio
import json
import sqlite3

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.named_parameters import named_matches
from indexer.parameter_evidence import find_parameter_evidence, parameter_keys, parameter_snippet
from indexer.question_coverage import select_question_evidence

KEYS = ['agent_count', 'task_steps', 'arena_dimensions', 'maximum_speed', 'tracking_probability']
QUERY = '设定了多少智能体、每回合多少步、场地多大、vmax 与 ptrack 各是多少？'
# 使用与开发论文不同的数值，避免参数值/论文 ID 写死也能通过。
ENV = ('A continuous 24 × 18 unit rectangular arena with reflective boundaries. '
       'A group of N = 13 identical agents tracks a target for T = 800 discrete 42\n\n'
       'time steps. Agents were initialized in a 6 × 6 area in the center of the environment.')
SPEED = 'Agents can move at a maximum speed of vmax = 0 .07 units per step.'
TRACK = 'For our main experiments, ptrack = 0 .2, yielding vtracking = ptrack × vmax.'


@pytest.fixture
def library(tmp_path):
    db = tmp_path / 'papers.db'
    with sqlite3.connect(db) as c:
        init_db(c)
        for pid in ('target', 'foreign'):
            c.execute('INSERT INTO papers(id,title) VALUES (?,?)', (pid, pid))
    def add(text, section='Simulation Design', pid='target'):
        with sqlite3.connect(db) as c:
            cid = c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',
                (pid,c.execute('SELECT count(*) FROM chunks').fetchone()[0],section,text)).lastrowid
            c.execute('INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)', (text,cid,pid))
        return cid
    return db, add


@pytest.mark.parametrize('question,expected', [
    (QUERY, KEYS),
    ('What is the agent count and episode length?',['agent_count','task_steps']),
    ('How large is the arena?',['arena_dimensions']),
    ('How many agents are simulated?',['agent_count']),
    ('回合长度与最大速度参数是多少？',['task_steps','maximum_speed']),
    ('不要查模拟参数，只概述实验。',[]),
    ('请不要查最大速度参数。',[]),
    ('请不要查场地大小是多少。',[]),
    ('Do not report vmax and ptrack settings.',[]),
    ('解释多智能体觅食的方法。',[]),
    ('实验动物是什么物种，样本量是多少？',[]),
])
def test_parameter_intent_and_simulation_names(question,expected):
    assert parameter_keys(question)==expected


@pytest.mark.parametrize('text,expected', [
    (ENV, ['agent_count','arena_dimensions','task_steps']),
    (SPEED, ['maximum_speed']),
    (TRACK, ['tracking_probability']),
    ('We use 15 agents in an arena of 30 x 25 units for 600 time steps.',
     ['agent_count','arena_dimensions','task_steps']),
    ('Episode length is 500; maximum speed is 0.3; tracking probability is 0.4.',
     ['maximum_speed','task_steps','tracking_probability']),
    ('Arena dimensions: 5 × 6 × 7 metres.',['arena_dimensions']),
    ('N=13 candidates; T=800 kelvin; recall=0.07; precision=0.2.',[]),
    ('13 animals observed in 800 trials, using 6 × 6 image crops.',[]),
    ('Agents start in a 6 × 6 area at the center of the environment.',[]),
    ('initialization area of 6 × 6 within an arena',[]),
    ('Arena of 20–30 × 20 units.',[]),
    ('Arena of 2/3 × 20 units.',[]),
    ('We simulate 10–15 agents for 600 training updates.',[]),
    ('Training lasts for 800 time steps.',[]),
    ('ptrack = 0.2 to 0.5; vmax = 1,000.',[]),
    ('Arena of 1 × 10^3 units.',[]),
    ('Arena of 2 × 3 × 4 × 5 units.',[]),
    ('2 × 3 × 4 × 5 grid.',[]),
    ('智能体数量为13，回合长度是800，场地尺寸为24×18，最大速度为0.07，追踪概率为0.2。',KEYS),
    ('vmax = 0 .07oops; ptrack >= 0.2; ptrack ∈ {0.1,0.2}.',[]),
    ('vmax = 0.07 × 10 −3; ptrack = 0.2–0.5.',[]),
])
def test_binding_is_literal_complete_and_noun_specific(text,expected):
    assert sorted({m.key for m in named_matches(text,KEYS)})==sorted(expected)
    for m in named_matches(text,KEYS):
        assert 0 <= m.start < m.end <= len(text)


def test_three_parameter_chunks_reach_prompt_offline(library,monkeypatch):
    from app.backend import chat
    db,add=library;ids={add(ENV),add(SPEED),add(TRACK)}
    add(ENV+' '+SPEED+' '+TRACK,pid='foreign')
    add(ENV+' '+SPEED+' '+TRACK,section='References')
    add(ENV+' '+SPEED+' '+TRACK,section='TLDR')
    monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
    sources,status=chat.retrieve_sources_detailed(QUERY,paper_id='target')
    assert ids <= {s['chunk_id'] for s in sources}
    assert len(sources)<=4 and all(s['paper_id']=='target' for s in sources)
    lookup=status['question_coverage']['parameter_lookup']
    assert sorted(lookup['matched_keys'])==sorted(KEYS) and not lookup['missing_keys']
    context=chat.build_context_text(sources,scoped=True)
    assert all(s in context for s in ('24 × 18','N = 13','T = 800','0 .07','0 .2'))
    assert '赋值是否为默认值' in context
    for source in sources:
        if source['parameter_keys']:
            assert source['score'] is None
            assert source['parameter_excerpt']['end']-source['parameter_excerpt']['start']<=2400


def test_exclusion_and_section_keep_missing_field_honest(library):
    db,add=library;env=add(ENV);add(SPEED,'Dynamics');add(TRACK,'Behavior')
    r=PaperRetriever(str(db))
    hits,status=find_parameter_evidence(r,[QUERY],'target',exclude_chunks=[env])
    assert set(status['matched_keys'])=={'maximum_speed','tracking_probability'}
    assert set(status['missing_keys'])=={'agent_count','task_steps','arena_dimensions'}
    hits,status=find_parameter_evidence(r,[QUERY],'target',section='Dynamics')
    assert status['matched_keys']==['maximum_speed'] and len(status['missing_keys'])==4
    assert not find_parameter_evidence(r,[QUERY],'target,foreign')[0]


def test_small_reference_budget_counts_only_delivered_values(library):
    db,add=library;add(ENV);add(SPEED);add(TRACK)
    r=PaperRetriever(str(db));r.semantic_status={'state':'unavailable'}
    hits,status=select_question_evidence(r,QUERY,[],'target',limit=2)
    assert len(hits)==2
    assert len(status['parameter_lookup']['matched_keys'])==4
    assert len(status['parameter_lookup']['missing_keys'])==1
    tiny,state=find_parameter_evidence(r,[QUERY],'target',text_limit=18)
    for h in tiny:
        body=parameter_snippet(h['text'],h['parameter_excerpt'],18)
        assert all(m.key not in h['parameter_keys'] or m.end-m.start<=18
                   for m in named_matches(h['text'],KEYS))
        assert body
    assert state['missing_keys']


def test_literal_offsets_preserve_nul_and_pdf_decimal(library):
    db,add=library;text='prefix\x00 '+SPEED;cid=add(text)
    hits,status=find_parameter_evidence(PaperRetriever(str(db)),['vmax 参数是多少？'],'target')
    assert [h['chunk_id'] for h in hits]==[cid]
    assert status['matched_keys']==['maximum_speed']
    assert text in parameter_snippet(text,hits[0]['parameter_excerpt'],2400)


def test_candidate_metadata_survives_sse_and_history_without_model(library,monkeypatch,tmp_path):
    from app.backend import chat
    from app.backend.session import SessionStore
    db,add=library;ids={add(ENV),add(SPEED),add(TRACK)}
    monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store)
    def unavailable(*a,**kw):
        raise RuntimeError('deliberate local failure')
        yield {}
    monkeypatch.setattr(chat,'iter_reply_deltas',unavailable)
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('不得切换模型'))
    async def run():
        return [json.loads(raw.decode()[6:]) async for raw in chat.stream_chat_response(sid,QUERY,paper_id='target')]
    events=asyncio.run(run());done=next(e for e in events if e['type']=='done')
    assert ids<={s['chunk_id'] for s in done['sources']}
    notice=next(e for e in events if e['type']=='local_search_status')
    assert set(notice['question_coverage']['parameter_lookup']['matched_keys'])==set(KEYS)
    saved=SessionStore(tmp_path/'sessions').load(sid)['messages'][-1]
    assert saved['sources']==done['sources']
    assert saved['local_search']['question_coverage']==notice['question_coverage']
    assert saved['generation_status']=='failed'
