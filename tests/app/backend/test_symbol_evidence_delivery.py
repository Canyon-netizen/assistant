"""符号定义须进入真实聊天引用；捕获请求不算模型理解评分。"""
import hashlib
import sqlite3
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever

@pytest.fixture
def library(tmp_path, monkeypatch):
    from app.backend import chat
    path=tmp_path/'papers.db'
    with sqlite3.connect(path) as con:
        init_db(con)
        con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Synthetic Control Study'))
        con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('other','Another Study'))
    monkeypatch.setattr(chat,'_papers_db_path',lambda:path)
    monkeypatch.setattr(PaperRetriever,'retrieve',lambda *a,**kw:[])
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
    def add(sec,text,pid='target'):
        with sqlite3.connect(path) as con:
            seq=con.execute('SELECT COALESCE(MAX(seq),-1)+1 FROM chunks WHERE paper_id=?',(pid,)).fetchone()[0]
            cid=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',(pid,seq,sec,text)).lastrowid
            con.execute('INSERT INTO chunks_fts(rowid,text) VALUES (?,?)',(cid,text))
            return cid
    for i in range(6):add('Introduction','We introduce a controller. '+('This opening motivates the task. '*8))
    return path,add

def test_definition_after_long_prefix_reaches_model_request(library,monkeypatch):
    from app.backend import chat
    path,add=library
    raw=('Unrelated paragraph in this method. '*105)+'\nThe scalar confidence score Z is averaged over agreement and coverage. It is not interpreted as a calibrated probability of correctness. '
    cid=add('Method',raw)
    add('Method','The scalar confidence score Z is a probability.','other')
    before=hashlib.sha256(path.read_bytes()).hexdigest()
    question='Z 表示什么？它是校准后的正确概率吗？'
    sources,status=chat.retrieve_sources_detailed(question,paper_id='target')
    selected=next((s for s in sources if s['chunk_id']==cid),None)
    assert selected and 'not interpreted as a calibrated probability' in selected['snippet']
    ex=selected['symbol_excerpt']
    assert selected['snippet']==raw[ex['start']:ex['end']]
    assert status['symbol_lookup']['candidate_keys']==['Z']
    assert all(s['paper_id']=='target' for s in sources)
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before
    captured={}
    class Client:
        def chat_full(self,system,user,**kw):captured['user']=user;return {'text':'fixture reply'}
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
    chat.generate_reply_full([{'role':'user','content':question}],context_text=chat.build_context_text(sources,scoped=True,local_status=status),thinking=False)
    assert selected['snippet'] in captured['user']
    assert '候选关联不代表定义或概率解释已经核实' in captured['user']
    assert '每项符号定义、公式关系和概率解释都须紧随支持该项的 [编号]' in captured['user']
    assert '不得重建残缺表达式' in captured['user']

def test_not_located_is_not_absence(library):
    from app.backend import chat
    sources,status=chat.retrieve_sources_detailed('Z 表示什么？',paper_id='target')
    assert status['symbol_lookup']['missing_keys']==['Z']
    assert chat.needs_local_search_notice(status)
    assert '本轮未投递' in chat.build_context_text(sources,scoped=True,local_status=status)


def test_definition_state_and_window_survive_actual_stream(library,tmp_path,monkeypatch):
    import asyncio,json
    from app.backend import chat
    from app.backend.session import SessionStore
    _,add=library
    cid=add('Method','The score Z measures agreement over the selected evidence. It is not a probability.')
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store)
    captured={}
    def stream(*a,**kw):
        captured['context']=kw['context_text'];yield {'text':'fixture reply'}
    monkeypatch.setattr(chat,'iter_reply_deltas',stream)
    async def run():
        return [json.loads(d.decode()[6:]) async for d in chat.stream_chat_response(sid,'Z 表示什么？',paper_id='target')]
    events=asyncio.run(run())
    done=next(e for e in events if e['type']=='done')
    notice=next(e for e in events if e['type']=='local_search_status')
    saved=store.load(sid)['messages'][-1]
    source=next(s for s in done['sources'] if s['chunk_id']==cid)
    assert source['snippet'] in captured['context'] and source['symbol_keys']==['Z']
    assert saved['sources']==done['sources'] and saved['local_search']['symbol_lookup']==notice['symbol_lookup']
    assert saved['scoped'] and notice['symbol_lookup']['candidate_keys']==['Z']

def test_missing_definition_is_explicit_in_actual_stream(library,tmp_path,monkeypatch):
    import asyncio,json
    from app.backend import chat
    from app.backend.session import SessionStore
    store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store);captured={}
    def stream(*a,**kw):captured['context']=kw['context_text'];yield {'text':'fixture reply'}
    monkeypatch.setattr(chat,'iter_reply_deltas',stream)
    async def run():return [json.loads(d.decode()[6:]) async for d in chat.stream_chat_response(sid,'Z 表示什么？',paper_id='target')]
    events=asyncio.run(run());notice=next(e for e in events if e['type']=='local_search_status')
    assert notice['symbol_lookup']['missing_keys']==['Z']
    assert '本轮未投递' in captured['context'] and '不能据此断言整篇论文没有定义' in captured['context']
