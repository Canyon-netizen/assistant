"""实际SQLite选段→聊天请求→保存/独立恢复；受控回复不评判科研理解。"""
import asyncio
import hashlib
import json
import sqlite3

import pytest

from app.backend import chat, session
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever

Q = '2501.00002 的方法如何从观测到行动再到新状态？无效动作如何处理，rolling forecast 与 commit 有何区别？请控制在600字以内。'
DEFINITION = ('3\nPOLICY ENVIRONMENT\nThe observed state is o, and tokens encode action u. '
              'The simulator advances x using F(x,u) and returns the observation H(x). '
              'The controller chooses exported policy levers. ')
WRAPPER = ('Our wrapper validates an action and returns the next observation, reward and termination flag. '
           'Rolling forecasts and irreversible commits preserve initial conditions. ')
VALIDATION = ('Invalid actions are penalized without repair. Rolling forecasts are temporary predictions; '
              'commit advances exactly one transition and preserves immutable history. ')


@pytest.mark.parametrize('mode', ['send', 'edit', 'sse', 'fallback'])
def test_raw_input_definition_reaches_request_and_saved_sources(tmp_path, monkeypatch, mode):
    db = tmp_path / 'papers.db'
    with sqlite3.connect(db) as con:
        init_db(con)
        con.execute('INSERT INTO papers(id,title) VALUES (?,?)', ('2501.00002', 'Closed-loop controller'))
        for seq, raw in enumerate([DEFINITION, WRAPPER, VALIDATION]):
            con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',
                        ('2501.00002', seq, 'Related Work', raw))
    monkeypatch.setattr(chat, '_papers_db_path', lambda: db)
    monkeypatch.setattr(PaperRetriever, '_embed_query', lambda *a, **k: None)
    monkeypatch.setenv('PAPER_EMBED_URL', 'http://127.0.0.1:9')
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    store = session.SessionStore(tmp_path / 'sessions')
    sid = store.create()['id']
    monkeypatch.setattr(chat, 'get_store', lambda: store)
    calls = []

    class Client:
        def chat_full(self, system, user, **kwargs):
            calls.append((system, user))
            return {'text': '受控回复，保留原文来源。'}

    client = Client()
    if mode == 'sse':
        def stream(system, user, **kwargs):
            calls.append((system, user))
            yield {'text': '受控回复，保留原文来源。'}
            yield {'text': '', 'done': True, 'completion_observed': True}
        client.iter_chat_full = stream
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (client, ''))
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    if mode == 'send':
        chat.send_message(sid, Q)
    elif mode == 'edit':
        store.append_message(sid, 'user', 'old')
        store.append_message(sid, 'assistant', 'old')
        chat.edit_and_regenerate(sid, 0, Q)
    else:
        async def run():
            return [json.loads(e.decode()[6:]) async for e in
                    chat.stream_chat_response(sid, Q, paper_id='2501.00002', web_search=False)]
        events = asyncio.run(run())
        done = next(e for e in events if e['type'] == 'done')
        assert done['error'] is None
    assert len(calls) == 1 and DEFINITION in calls[0][1]
    saved = store.load(sid)['messages'][-1]
    assert saved['scoped'] is True
    definition = next(s for s in saved['sources'] if s['chunk_id'] == 1)
    assert definition['snippet'] == DEFINITION
    assert definition['method_heading']['chunk_id'] == 1
    assert 'observation_action' in saved['local_search']['method_lookup']['process_lookup']['candidate_topics']
    assert saved['local_search']['method_lookup']['process_lookup']['meaning_verified'] is False
    assert session.SessionStore(store.dir).load(sid)['messages'][-1] == saved
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
