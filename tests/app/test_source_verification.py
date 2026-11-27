"""当轮只读书目、HTTP 核验、独立报告保存、重开和并发绑定。"""
import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from agents import CitationIdentityVerifier as V
from app.backend import session, source_verification as verification
from app.backend.source_metadata import bibliography_snapshot
from tests.app.test_reply_source_audit import research_app  # 生产 PDF/索引/聊天链的隔离 fixture。

TITLE = 'Calibration Evidence'
DOI = '10.1234/fixture'

def record(**extra):
    return {'body': json.dumps({'status': 'ok', 'message': {'DOI': DOI, 'title': [TITLE],
                         'published': {'date-parts': [[2024]]}, **extra}}).encode()}

@pytest.fixture(autouse=True)
def no_external_network(monkeypatch):
    V._last_request.clear()
    calls = []
    def fetch(self, url, timeout, deadline):
        calls.append(url); return dict(record(), url=url)
    monkeypatch.setattr(V, '_http', fetch)
    yield calls
    V._last_request.clear()

@pytest.fixture
def app(tmp_path, monkeypatch):
    store = session.SessionStore(tmp_path / 'sessions'); monkeypatch.setattr(session, '_store', store)
    store.create(session_id='fixture'); store.append_message('fixture', 'user', '私人问题，不允许上传')
    saved = store.append_message('fixture', 'assistant', '校准结论 [7]。', sources=[{'n': 7, 'paper_id': 'p7',
          'title_en': TITLE, 'snippet': '私人片段，不允许上传', 'bibliography': {'doi': DOI, 'year': 2024}}])
    body = {'session_id': 'fixture', 'index': 1, 'expected': session.message_snapshot(saved['messages'][1])}
    api = FastAPI(); verification.register_source_verification_routes(api)
    return TestClient(api), store, body


def test_readonly_snapshot_missing_db_cannot_create(tmp_path):
    path = tmp_path / 'missing.db'
    assert bibliography_snapshot(path, ['p1']) == ({}, 'unavailable')
    assert not path.exists()
    assert bibliography_snapshot(path, []) == ({}, 'no_sources')


def test_readonly_legacy_schema_metadata_and_author_tables_selected_only(tmp_path):
    path = tmp_path / 'legacy.db'
    with sqlite3.connect(path) as conn:
        conn.executescript('CREATE TABLE papers(id TEXT,title TEXT,url TEXT,year INTEGER,meta_json TEXT); CREATE TABLE authors(id INTEGER,name TEXT); CREATE TABLE paper_authors(paper_id TEXT, author_id INTEGER, position INTEGER);')
        conn.execute('INSERT INTO papers VALUES(?,?,?,?,?)', ('p1', TITLE, 'https://doi.org/'+DOI, 2024, json.dumps({'doi': DOI})))
        conn.execute('INSERT INTO papers VALUES(?,?,?,?,?)', ('p2', 'Other', '', 2023, '{}'))
        conn.execute('INSERT INTO authors VALUES(1,?)', ('Alice Smith',)); conn.execute('INSERT INTO paper_authors VALUES("p1",1,1)')
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    data, status = bibliography_snapshot(path, ['p1','p1'])
    assert status == 'available' and list(data) == ['p1'] and data['p1']['authors'] == ['Alice Smith']
    assert data['p1']['doi'] == DOI and data['p1']['year'] == 2024
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert list(tmp_path.iterdir()) == [path]


def test_json_author_fallback_and_malformed_metadata_do_not_lose_url(tmp_path):
    path = tmp_path / 'schema.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE papers(id TEXT,url TEXT,authors TEXT,meta_json TEXT)')
        conn.execute('INSERT INTO papers VALUES(?,?,?,?)', ('p1','https://doi.org/'+DOI, json.dumps([{'name':'Alice Smith'}]), 'bad'))
    data, _ = bibliography_snapshot(path, ['p1'])
    assert data['p1']['authors'] == ['Alice Smith'] and data['p1']['url'].endswith(DOI)


def test_status_run_restart_export_no_model_and_no_private_request(app, no_external_network):
    client, store, body = app
    assert client.post('/api/chat/source-verification/status', json=body).json()['report'] is None
    assert no_external_network == []
    result = client.post('/api/chat/source-verification/run', json=body).json()
    assert result['status'] == 'ok'; report = result['report']
    assert report['matched'] == 1 and report['unknown'] == 0 and '研究结论' in report['scope']
    assert len(no_external_network) == 1 and '私人' not in ''.join(no_external_network)
    assert session.SessionStore(store.dir).load('fixture')['messages'][1]['source_verification'] == report
    assert client.post('/api/chat/source-verification/status', json=body).json()['report'] == report
    exported = client.post('/api/chat/source-verification/export', json=dict(body, report_id=report['report_id']))
    assert exported.status_code == 200 and TITLE in exported.text and DOI in exported.text
    assert '私人片段' not in exported.text and '模型' not in json.dumps(report)
    assert client.post('/api/chat/source-verification/export', json=dict(body, report_id='stale')).status_code == 409


@pytest.mark.parametrize('mutate', [lambda s: s.delete('fixture'), lambda s: s.edit_user_message('fixture',0,'新问题')])
def test_changes_during_http_cannot_resurrect_old_reply(app, monkeypatch, mutate):
    client, store, body = app
    def fetch(self, url, *args): mutate(store); return dict(record(),url=url)
    monkeypatch.setattr(V, '_http', fetch)
    assert client.post('/api/chat/source-verification/run', json=body).json()['status'] == 'changed'
    saved = store.load('fixture'); assert saved is None or len(saved['messages']) == 1


def test_two_independent_reports_append_and_rename_preserved(app, monkeypatch):
    client, store, body = app
    def fetch(self, url, *args):
        assert store.set_message_review('fixture',1,session.message_fingerprint(body['expected']),{'reason':'模型建议'}) == 'saved'
        store.append_message('fixture','user','后续问题'); store.rename('fixture','新标题')
        return dict(record(),url=url)
    monkeypatch.setattr(V, '_http', fetch)
    assert client.post('/api/chat/source-verification/run', json=body).json()['status'] == 'ok'
    saved = store.load('fixture')
    assert saved['title'] == '新标题' and saved['messages'][-1]['content'] == '后续问题'
    assert saved['messages'][1]['claim_review']['reason'] == '模型建议'
    assert saved['messages'][1]['source_verification']['matched'] == 1


def test_failed_atomic_save_not_downloadable_and_original_preserved(app, monkeypatch):
    client, store, body = app; before = (store.dir/'fixture.json').read_bytes()
    monkeypatch.setattr(session.os,'replace',lambda *a: (_ for _ in ()).throw(OSError('fixture')))
    result = client.post('/api/chat/source-verification/run',json=body).json()
    assert result['status'] == 'storage_error' and result['report']['matched'] == 1
    assert (store.dir/'fixture.json').read_bytes() == before
    assert client.post('/api/chat/source-verification/export',json=dict(body,report_id=result['report']['report_id'])).status_code == 409


@pytest.mark.parametrize('field', ['content','ts','sources','message_id'])
def test_stale_reply_rejected_before_network(app, no_external_network, field):
    client, _, body = app; body['expected'][field] = [] if field == 'sources' else 'changed'
    assert client.post('/api/chat/source-verification/run',json=body).status_code == 409
    assert not no_external_network


def test_duplicate_run_capacity_and_bound_instance(app, monkeypatch):
    _, store, body = app; entered, release = threading.Event(), threading.Event()
    def fetch(self,url,*args): entered.set(); assert release.wait(3); return dict(record(),url=url)
    monkeypatch.setattr(V,'_http',fetch)
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(verification.run_verification,body,store)
        assert entered.wait(2)
        assert verification.run_verification(body,store)['status'] == 'busy'
        release.set(); assert pending.result(timeout=3)['status'] == 'ok'
    assert not verification._running


def test_citation_coverage_limits_duplicates_invalid_and_no_prose():
    message = {'content': '`[7]` [7] [7] [8] ['+'9'*6000+'] '+' '.join(f'[{n}]' for n in range(10,30))+'x'*64000,
               'sources':[{'n':7},{'n':7},{'n':99}]}
    entries, coverage = verification.prepare(message)
    assert len(entries) == 16 and entries[0]['source'] is None and entries[1]['source'] is None
    assert coverage['omitted_numbers'] == 6 and coverage['invalid_markers'] == 1 and coverage['omitted_characters'] > 0
    assert coverage['uncited_sources'] == 1


def test_uncited_or_unsupported_sources_do_not_network(app, no_external_network):
    client, store, body = app
    saved = store.load('fixture'); saved['messages'][1].update(content='没有角标',sources=[]); store.save(saved)
    body['expected'] = session.message_snapshot(saved['messages'][1])
    report = client.post('/api/chat/source-verification/run',json=body).json()['report']
    assert report['entries'] == [] and report['matched'] == 0 and '未联网' in report['reason'] and not no_external_network


# ⚠⚠ 2026-10-22（清 F811）：参数名 `research_app` **必须**与 fixture 名一致
#   （pytest 按**参数名**去解析 fixture）⇒ 模块级那份 import 不能删、
#   参数名也不能改 ⇒ 保留这份遮蔽，用 noqa 抑制注释（规则 F811）记下理由。
def test_real_pdf_chat_snapshots_metadata_then_history_ignores_later_library_change(research_app, no_external_network):  # noqa: F811
    client, model, root = research_app
    with sqlite3.connect(root/'papers.db') as conn:
        conn.execute('UPDATE papers SET url=?, year=2024, meta_json=?',('https://doi.org/'+DOI,json.dumps({'doi':DOI})))
    before = hashlib.sha256((root/'papers.db').read_bytes()).hexdigest()
    data = client.post('/chat',json={'message':'Calibration accuracy evidence'}).json()
    message = data['session']['messages'][-1]
    bibliography = message['sources'][0]['bibliography']
    assert bibliography['doi'] == DOI and bibliography['title'] == TITLE and bibliography['year'] == 2024
    assert hashlib.sha256((root/'papers.db').read_bytes()).hexdigest() == before
    with sqlite3.connect(root/'papers.db') as conn: conn.execute('UPDATE papers SET title="Later title",url="https://evil.test/"')
    body = {'session_id':data['session']['id'],'index':1,'expected':session.message_snapshot(message)}
    result = client.post('/api/chat/source-verification/run',json=body).json()
    assert result['status'] == 'ok' and result['report']['matched'] == 1 and result['report']['unknown'] == 1
    assert result['report']['entries'][0]['saved_source']['bibliography'] == bibliography
    reopened = client.get('/api/chat/sessions/'+data['session']['id']).json()['session']['messages'][-1]
    assert reopened['source_verification'] == result['report']
    assert no_external_network == ['https://api.crossref.org/works/10.1234%2Ffixture']
