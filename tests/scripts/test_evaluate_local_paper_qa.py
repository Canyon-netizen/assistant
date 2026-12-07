"""守评测的隔离与失败语义，不模拟模型理解能力。"""
import asyncio
import json
from pathlib import Path
import sqlite3

import pytest

from scripts.probes.evaluate_local_paper_qa import collect_stream, fingerprint, read_cases, snapshot_db


def test_snapshot_source_is_readonly_and_independent(tmp_path):
    source, destination = tmp_path / "source.db", tmp_path / "copy.db"
    with sqlite3.connect(source) as conn:
        conn.execute("create table papers(id text primary key, body text)")
        conn.execute("insert into papers values ('real-paper', 'original text')")
    before = fingerprint(source)
    snapshot_db(source, destination)
    with sqlite3.connect(destination) as conn:
        assert conn.execute("select body from papers").fetchone()[0] == "original text"
        conn.execute("update papers set body='evaluation-only'")
    assert fingerprint(source) == before
    with sqlite3.connect(source) as conn:
        assert conn.execute("select body from papers").fetchone()[0] == "original text"


def test_snapshot_cannot_create_missing_source(tmp_path):
    source = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        snapshot_db(source, tmp_path / "copy.db")
    assert not source.exists()


def test_changed_source_rejected_before_model_call(tmp_path):
    source = tmp_path / "paper.txt"
    source.write_text("source text " * 200)
    case = {"id": "question", "paper_id": "paper", "question": "method?",
            "source_path": str(source), "source_sha256": fingerprint(source)}
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps([case]))
    assert read_cases(cases)[0] == case
    source.write_text(source.read_text() + "changed")
    with pytest.raises(ValueError, match="正文指纹"):
        read_cases(cases)


@pytest.mark.parametrize("cid", ["../escape", "a/b", "", "a.b"])
def test_unsafe_case_id_rejected(tmp_path, cid):
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps([{"id": cid}]))
    with pytest.raises(ValueError, match="ID"):
        read_cases(cases)


def test_stream_eof_is_failure_even_after_real_text():
    async def interrupted():
        yield b'data: {"type":"delta","text":"partial answer"}\n\n'
    result = asyncio.run(collect_stream(interrupted()))
    assert result["error"] == "missing_done"
    assert result["reply"] == "partial answer"


def test_model_error_and_evidence_are_preserved():
    async def completed():
        for event in [
            {"type": "local_search_status", "state": "ok", "scoped_fallback": True},
            {"type": "done", "reply": "unconfirmed", "error": "generation_failed",
             "sources": [{"snippet": "actual evidence", "chunk_id": 17}],
             "session": {"id": "isolated", "messages": []}},
        ]:
            yield ("data: " + json.dumps(event) + "\n\n").encode()
    result = asyncio.run(collect_stream(completed()))
    assert result["error"] == "generation_failed"
    assert result["sources"][0]["chunk_id"] == 17
    assert result["events"][0]["scoped_fallback"] is True
    assert "session" not in result


def test_empty_completed_stream_is_failure():
    async def stream():
        yield b'data: {"type":"done","reply":" ","error":null}\n\n'
    result = asyncio.run(collect_stream(stream()))
    assert result['error'] == 'empty_reply' and result['generation_status'] == 'failed'


def test_stream_timeout_keeps_partial_text_sources_and_status():
    async def stream():
        for event in [{'type': 'sources', 'sources': [{'snippet': 'real evidence'}]},
                      {'type': 'local_search_status', 'state': 'ok'},
                      {'type': 'delta', 'text': 'actual partial'}]:
            yield ('data: ' + json.dumps(event) + '\n\n').encode()
        await asyncio.sleep(60)
    result = asyncio.run(collect_stream(stream(), timeout=.02))
    assert result['error'] == 'TimeoutError'
    assert result['generation_status'] == 'interrupted'
    assert result['reply'] == result['model_partial_reply'] == 'actual partial'
    assert result['sources'][0]['snippet'] == 'real evidence'
    assert result['events'][1]['state'] == 'ok'


def test_late_stream_exception_does_not_promote_partial_to_complete():
    async def stream():
        yield b'data: {"type":"delta","text":"actual partial"}\n\n'
        raise RuntimeError('sensitive-url-and-api-key')
    result = asyncio.run(collect_stream(stream()))
    assert result['error'] == 'RuntimeError'
    assert result['reply'] == 'actual partial' and result['generation_status'] == 'interrupted'
    assert 'sensitive-url' not in json.dumps(result)


def test_saved_stopped_message_is_not_complete_even_with_nonempty_done():
    async def stream():
        event = {'type': 'done', 'reply': 'unfinished answer', 'error': None,
            'session': {'messages': [{'role': 'assistant', 'generation_status': 'stopped'}]}}
        yield ('data: ' + json.dumps(event) + '\n\n').encode()
    result = asyncio.run(collect_stream(stream()))
    assert result['error'] == 'incomplete_generation'
    assert result['generation_status'] == 'interrupted'


def test_case_expected_never_reaches_chat_and_each_case_gets_own_session(tmp_path, monkeypatch):
    from scripts.probes.evaluate_local_paper_qa import run
    from app.backend import chat
    from app.backend import session
    class Store:
        def __init__(self): self.ids = []
        def create(self, title):
            sid = str(len(self.ids)); self.ids.append(sid); return {'id': sid}
    store = Store(); requests = []
    monkeypatch.setattr(session, 'get_store', lambda: store)
    async def stream(sid, message, **kwargs):
        requests.append((sid, message, kwargs))
        yield b'data: {"type":"done","reply":"fixture answer","error":null}\n\n'
    monkeypatch.setattr(chat, 'stream_chat_response', stream)
    base = {'paper_id': 'paper', 'question': 'Question only', 'source_path': 'fixture',
        'source_sha256': 'fixture', 'expected': ['PRIVATE_GOLD_DO_NOT_SEND']}
    results = asyncio.run(run([dict(base, id='one'), dict(base, id='two')], tmp_path, 1))
    assert store.ids == ['0', '1']
    assert all(kwargs == {'web_search': False, 'paper_id': 'paper'} for _, _, kwargs in requests)
    assert 'PRIVATE_GOLD_DO_NOT_SEND' not in json.dumps(requests + results)
    assert all(r['generation_status'] == 'complete' for r in results)


def test_collector_keeps_per_answer_identity_and_rejects_saved_identity_mismatch():
    trace={'version':1,'attempts':[{'provider':'openai','requested_model':'A','base_url':'http://127.0.0.1:9','reported_models':['served-A'],'status':'complete'}]}
    async def stream(mismatch):
        yield ('data: '+json.dumps({'type':'generation_provenance','generation_provenance':trace})+'\n\n').encode()
        yield b'data: {"type":"delta","text":"fixture"}\n\n'
        saved=dict(trace,attempts=[dict(trace['attempts'][0],requested_model='B')]) if mismatch else trace
        yield ('data: '+json.dumps({'type':'done','reply':'fixture','error':None,'generation_provenance':trace,
            'session':{'messages':[{'role':'assistant','generation_provenance':saved}]}})+'\n\n').encode()
    collected=asyncio.run(collect_stream(stream(False)))
    assert collected['generation_provenance']==trace and not collected['error']
    rejected=asyncio.run(collect_stream(stream(True)))
    assert rejected['generation_status']=='interrupted' and rejected['error']=='ValueError'


def test_interrupted_collector_preserves_the_observed_request_identity():
    trace={'version':1,'attempts':[{'provider':'openai','requested_model':'A','base_url':'http://127.0.0.1:9','reported_models':[],'status':'running'}]}
    async def stream():
        yield ('data: '+json.dumps({'type':'generation_provenance','generation_provenance':trace})+'\n\n').encode()
        yield b'data: {"type":"delta","text":"fixture partial"}\n\n'
    result=asyncio.run(collect_stream(stream()))
    assert result['generation_status']=='interrupted'
    assert result['generation_provenance']==trace


def test_fulltext_timeout_keeps_the_started_request_trace(tmp_path,monkeypatch):
    import threading
    from types import SimpleNamespace
    from app.backend import chat
    from scripts.probes.evaluate_local_paper_qa import run
    release=threading.Event();paper=tmp_path/'paper.txt';paper.write_text('original paper')
    def blocked(*args,provenance=None,**kwargs):
        provenance.start(SimpleNamespace(_runtime_provider='openai',model='fixture-A',base_url='http://127.0.0.1:9',api_key='fixture-secret'))
        assert release.wait(3)
        return 'fixture late reply',None,''
    monkeypatch.setattr(chat,'generate_reply_full',blocked)
    case={'id':'timeout','mode':'fulltext','paper_id':'fixture','question':'method?','source_path':str(paper),'source_sha256':fingerprint(paper)}
    async def check():
        try:return await run([case],tmp_path,.05)
        finally:release.set()
    result=asyncio.run(check())[0]
    assert result['error']=='TimeoutError' and result['generation_status']=='failed'
    assert result['generation_provenance']['attempts'][0]['requested_model']=='fixture-A'
    assert result['generation_provenance']['attempts'][0]['status']=='running'
    assert 'fixture-secret' not in json.dumps(result)
