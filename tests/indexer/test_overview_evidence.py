"""生产单篇聊天入口：概述不能让附录语义命中挤掉开篇和局限。"""
import sqlite3
import struct
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever


@pytest.fixture
def library(tmp_path, monkeypatch):
    db=tmp_path/'papers.db';con=sqlite3.connect(db);init_db(con)
    for pid in ('target','foreign'):con.execute('INSERT INTO papers(id,title) VALUES (?,?)',(pid,pid))
    rows=[('meta','target','（抓取元信息）','Published Time: metadata only. '*10,[0,0,1]),
          ('abstract','target','Abstract','Abstract\nWe study grounded reasoning and propose a complementary evidence pool. '*3,[.01,0,1]),
          ('contribution','target','1. Introduction','We propose a fixed micro-pool with a frozen generator. Only confidence-increasing updates are accepted. '*3,[.02,0,1]),
          ('continuation','target','1. Introduction','The pool reuses complementary information rather than external retrieval at each update. '*3,[.03,0,1]),
          ('method','target','3. Method','A detailed implementation with symbol lambda and an evidence judge. '*3,[.1,0,1]),
          ('limits','target','5. Discussion','We analyze the evaluation results. Our method has limitations: greedy traversal cannot recover a wrong branch. '*3,[.04,0,1])]
    rows += [('appendix'+str(i),'target','C. Judgment Prompt','Judge relevance and completeness. Return only a JSON object; assess full support. '*3,[1,0,0]) for i in range(4)]
    rows += [('refs','target','References','Bibliography of unrelated work. '*10,[1,0,0])]
    rows += [('foreign'+str(i),'foreign','Abstract','Foreign contribution. '*10,[1,0,0]) for i in range(12)]
    ids={}
    for seq,(name,pid,sec,text,v) in enumerate(rows):
        cid=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',(pid,seq,sec,text)).lastrowid;ids[name]=cid
        con.execute('INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)',(text,cid,pid))
        con.execute('INSERT INTO embeddings(chunk_id,dim,vector,model) VALUES (?,?,?,?)',(cid,3,struct.pack('3f',*v),'bge-m3'))
    con.commit();con.close()
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**k:[1,0,0])
    monkeypatch.setenv('PAPER_RETRIEVAL_LEGS','vector')
    from app.backend import chat
    monkeypatch.setattr(chat,'_papers_db_path',lambda:db)
    return db,ids


@pytest.mark.parametrize('query',[
    '这篇论文的核心问题、主要贡献和局限是什么？请给出原文依据。',
    '本文主要解决什么问题？请说明代价与适用范围。',
    'Summarize the problem, main contributions and limitations of this paper.',
])
def test_overview_preserves_core_and_own_limitations(library,query):
    from app.backend import chat
    _,ids=library;sources,status=chat.retrieve_sources_detailed(query,paper_id='target')
    chosen={s['chunk_id'] for s in sources}
    assert {ids['abstract'],ids['contribution'],ids['limits']}<=chosen
    assert len(sources)==4 and all(s['paper_id']=='target' for s in sources)
    assert not chosen & {ids['refs'],ids['meta']}
    assert status['overview_allocation']['state']=='used'


def test_structural_selection_is_delivered_without_comparing_scores(library):
    from app.backend import chat
    sources,status=chat.retrieve_sources_detailed('请概述本文的核心贡献和局限。',paper_id='target')
    assert chat.local_search_notice(status)['overview_allocation']['state']=='used'
    assert all(s['score'] is None and s['score_basis']=='overview_allocation' for s in sources)
    assert {s['overview_role'] for s in sources}>={'abstract','contribution','limitations'}


def test_structural_lookups_exclude_already_read_chunks(library):
    from app.backend import chat
    _,ids=library
    sources,status=chat.retrieve_sources_detailed('概述本文的研究问题和局限。',paper_id='target',exclude_chunks=[ids['abstract'],ids['limits']])
    assert ids['abstract'] not in {s['chunk_id'] for s in sources}
    assert ids['limits'] not in {s['chunk_id'] for s in sources}
    assert 'limitations' in status['overview_allocation']['missing_roles']


@pytest.mark.parametrize('query',[
    'CLIMB 的 R/E/C 分别表示什么？N 与 K 各是多少？',
    '请概述论文，再计算表4的相对提升。',
    '介绍本文方法', '这篇论文用了什么方法？',
    '概述附录的提示词', '本文的核心贡献在表1提升多少？',
    'Summarize the training algorithm and Recall@5.',
])
def test_specific_requests_keep_original_evidence(library,query):
    from app.backend import chat
    _,ids=library;sources,status=chat.retrieve_sources_detailed(query,paper_id='target')
    assert 'overview_allocation' not in status
    assert ids['abstract'] not in {s['chunk_id'] for s in sources}


@pytest.mark.parametrize('scope,section,limit',[('target','3. Method',4),(['target','foreign'],'',4),('','',4),('target','',1)])
def test_scope_guards_do_not_start_structural_lookup(library,monkeypatch,scope,section,limit):
    from indexer import overview_evidence as module
    db,_=library;r=PaperRetriever(str(db));hits=[{'chunk_id':999,'text':'keep this'}]
    def forbidden(*a,**k):pytest.fail('保护分支不得打开结构查询')
    monkeypatch.setattr(module.sqlite3,'connect',forbidden)
    chosen,status=module.select_overview_evidence(r,'概述这篇论文的贡献和局限',hits,scope,section,limit=limit)
    assert chosen==hits and status=={}


def test_sqlite_failure_preserves_existing_results_without_secrets(library,monkeypatch):
    from indexer import overview_evidence as module
    db,_=library;r=PaperRetriever(str(db));hits=[{'chunk_id':999,'text':'keep this','score':.7}]
    def broken(*a,**k):raise sqlite3.OperationalError('http://unit:private_secret@invalid')
    monkeypatch.setattr(module.sqlite3,'connect',broken)
    chosen,status=module.select_overview_evidence(r,'概述本文的贡献',hits,'target')
    assert chosen==hits and status['state']=='unavailable'
    assert 'private_secret' not in str(status)


def test_embedding_unavailable_still_reads_local_structure(library,monkeypatch):
    from app.backend import chat
    _,ids=library
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**k:None)
    sources,status=chat.retrieve_sources_detailed('概述本文的贡献和局限',paper_id='target')
    assert {ids['abstract'],ids['limits']} <= {s['chunk_id'] for s in sources}
    assert status['overview_allocation']['state']=='used'
    assert status['semantic']['state']=='unavailable'


@pytest.mark.parametrize("section,role", [
    ("1. Introduction", "opening"),
    ("6. Conclusion", "conclusion"),
])
def test_overview_fills_remaining_slot_from_local_structure(library, monkeypatch, section, role):
    from contextlib import closing

    from app.backend import chat

    db, ids = library
    with closing(sqlite3.connect(db)) as conn, conn:
        extra = conn.execute(
            "INSERT INTO chunks(paper_id,seq,section,text) VALUES ('target',50,?,?)",
            (section, "The paper describes a stable research design and supporting evidence. " * 4),
        ).lastrowid
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda *args, **kwargs: None)

    sources, status = chat.retrieve_sources_detailed("这篇的核心贡献是什么", 4, "target")

    assert [source["chunk_id"] for source in sources] == [
        ids["abstract"], ids["contribution"], ids["continuation"], extra,
    ]
    assert sources[-1]["overview_role"] == role
    assert sources[-1]["match"] == "structure"
    assert sources[-1]["score"] is None
    assert status["semantic"]["state"] == "unavailable"

    filtered, _ = chat.retrieve_sources_detailed(
        "这篇的核心贡献是什么", 4, "target", exclude_chunks=[extra],
    )
    assert len(filtered) == 3


def test_limitations_window_is_literal_and_within_budget(library):
    from app.backend import chat
    db,ids=library
    text='Background analysis. '*150+'Our method has limitations: exact evidence needs long-range recovery. '*20
    con=sqlite3.connect(db);con.execute('UPDATE chunks SET text=? WHERE id=?',(text,ids['limits']));con.commit();con.close()
    sources,_=chat.retrieve_sources_detailed('概述本文的核心贡献和局限',paper_id='target')
    s=next(s for s in sources if s['chunk_id']==ids['limits']);span=s['overview_excerpt']
    assert span['start']>0 and 'Our method has limitations' in s['snippet']
    assert s['snippet'] in text and len(s['snippet'])<=2400
    assert text[span['start']:span['end']].startswith(s['snippet'])


def test_checklist_continuation_is_not_a_limitations_section(library):
    from app.backend import chat
    db,ids=library
    con=sqlite3.connect(db)
    con.execute('UPDATE chunks SET section=?,text=? WHERE id=?',('2. Limitations','Question: Does the paper discuss limitations? Answer: [Yes] Guidelines: the authors should explain the limits. '*3,ids['limits']))
    con.execute('UPDATE chunks SET section=?,text=? WHERE id=?',('2. Limitations','The authors should discuss how their approach scales with datasets. '*5,ids['method']))
    con.commit();con.close()
    sources,status=chat.retrieve_sources_detailed('概述本文的贡献和局限',paper_id='target')
    assert not any(s['overview_role']=='limitations' for s in sources)
    assert 'limitations' in status['overview_allocation']['missing_roles']


def test_real_sse_and_saved_history_keep_structural_state(library,monkeypatch,tmp_path):
    import asyncio,json
    from app.backend import chat
    from app.backend.session import SessionStore
    _,ids=library;store=SessionStore(tmp_path/'sessions');monkeypatch.setattr(chat,'get_store',lambda:store)
    monkeypatch.setattr(chat,'iter_reply_deltas',lambda *a,**k:iter([{'text':'协议占位答复'}]))
    async def run():
        sid=store.create()['id'];events=[]
        async for raw in chat.stream_chat_response(sid,'概述本文的主要贡献和局限',paper_id='target'):
            events.append(json.loads(raw.decode()[6:]))
        return sid,events
    sid,events=asyncio.run(run())
    notice=next(e for e in events if e.get('type')=='local_search_status')
    saved=store.load(sid)['messages'][-1]
    assert notice['overview_allocation']['state']=='used'
    assert saved['local_search']['overview_allocation']==notice['overview_allocation']
    s=next(s for s in saved['sources'] if s['chunk_id']==ids['limits'])
    assert s['overview_role']=='limitations' and s['overview_excerpt']['start']==0


def test_limitations_heading_at_chunk_end_needs_body(library):
    from app.backend import chat
    db,ids=library
    con=sqlite3.connect(db)
    con.execute('UPDATE chunks SET section=?,text=? WHERE id=?',
        ('Conclusion','We conclude the research contribution. '*8+'\nLimitations',ids['limits']))
    con.execute('UPDATE chunks SET section=?,text=? WHERE id=?',
        ('Conclusion','Research contribution.\nLimitations\nOur method has limitations: greedy traversal cannot recover a wrong branch. '*3,ids['appendix0']))
    con.commit();con.close()
    sources,status=chat.retrieve_sources_detailed('概述本文的核心贡献和局限',paper_id='target')
    s=next(s for s in sources if s['overview_role']=='limitations')
    assert s['chunk_id']==ids['appendix0']
    assert 'cannot recover a wrong branch' in s['snippet']
    assert ids['limits'] not in status['overview_allocation']['selected_chunks']
