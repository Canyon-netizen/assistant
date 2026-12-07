"""真实扫描路由、归档与 SQLite 阅读记录；只替换 arXiv 外部边界。"""
import json
import asyncio
import httpx
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.proactive_api import register_proactive_routes
from app.backend import paper_scans as scans, daily_papers as daily
from app.backend.paper_reading import ReadingStore
from app.backend.paper_subscriptions import SubscriptionStore
from skills.research import arxiv_search

URL = '/api/proactive/paper-scans'
READ = '/api/proactive/paper-reading'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path/'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG', str(tmp_path/'arxiv_daily.json'))
    store = SubscriptionStore()
    store.save('真实流程测试', {'keywords': 'dense retrieval', 'revision': store.read()['revision']}, create=True)
    monkeypatch.setattr(arxiv_search, 'run', lambda **kw: [
        {'arxiv_id': '1706.03762v1', 'title': 'Fixture paper', 'arxiv_url': 'https://arxiv.org/abs/1706.03762v1'}])
    from app.backend import chat
    monkeypatch.setattr(chat, 'build_llm_client', lambda: pytest.fail('历史和阅读不应调用模型'))
    app = FastAPI(); register_proactive_routes(app)
    client = TestClient(app)
    yield client, tmp_path
    worker = scans._WORKERS.get(str((tmp_path/'paper_scans.db').resolve()))
    if worker and worker.thread.is_alive():
        worker.stop.set(); worker.thread.join(3)
        assert not worker.thread.is_alive()


def run(client, token='1'):
    r = client.post(URL, json={'request_id': token*32, 'analyze': False, 'force': True})
    assert r.status_code == 202, r.text
    id = r.json()['job']['id']
    deadline = time.monotonic()+3
    while time.monotonic() < deadline:
        job = client.get(URL+'/'+id).json()['job']
        if job['state'] not in scans._ACTIVE:
            return id
        time.sleep(.01)
    pytest.fail('隔离扫描未结束')


def body(id, **fields):
    value = dict(scan_id=id, paper_id='arxiv:1706.03762v1', is_read=True, revision=0)
    value.update(fields); return value


def view(client, id):
    r = client.get(URL+'/'+id+'/papers'); assert r.status_code == 200, r.text
    return r.json()


def test_actual_history_survives_new_empty_result_and_read_restart(setup, monkeypatch):
    client, path = setup; first = run(client); second = run(client, '2')
    assert client.get('/api/proactive/paper-alerts').json()['alerts'] == []
    history = client.get(URL+'/history').json()
    assert [j['id'] for j in history['items']] == [second, first]
    assert history['items'][0]['result_status'] == 'no_new'
    old = view(client, first)
    assert old['scan_id'] == first and old['alerts'][0]['reading'] == dict(status='ok', is_read=False, revision=0, marked_at=None)
    monkeypatch.setattr(arxiv_search, 'run', lambda **kw: pytest.fail('查看旧扫描不能重新抓取'))
    saved = client.put(READ, json=body(first)); assert saved.status_code == 200, saved.text
    reading = saved.json()['reading']; assert reading['is_read'] is True and reading['revision'] == 1 and reading['marked_at'] > 0
    assert ReadingStore().overlay(old)['alerts'][0]['reading'] == reading
    assert view(client, first)['alerts'][0]['reading'] == reading
    assert client.get(URL).json()['job']['id'] == second
    assert json.loads((path/'paper_scan_results'/f'{first}.json').read_text())['papers'][0].get('reading') is None
    cleared = client.put(READ, json=body(first, is_read=False, revision=1))
    assert cleared.status_code == 200 and cleared.json()['reading']['revision'] == 2
    assert view(client, first)['alerts'][0]['reading']['is_read'] is False


def test_pagination_uses_admission_order_even_if_clock_moves_back(setup):
    client, path = setup; ids = [run(client, str(n)) for n in range(1, 5)]
    # 改真实日志时间，保留受理序号；时钟倒退不能把旧任务冒充最新任务。
    with sqlite3.connect(path/'paper_scans.db') as con:
        con.execute('UPDATE paper_scans SET started_at=99999999999 WHERE id=?', (ids[0],))
    page = client.get(URL+'/history?limit=2').json()
    assert [j['id'] for j in page['items']] == ids[::-1][:2]
    assert page['next_cursor'] == 3
    next_page = client.get(URL+f"/history?limit=2&before={page['next_cursor']}").json()
    assert [j['id'] for j in next_page['items']] == ids[::-1][2:] and next_page['next_cursor'] is None
    assert client.get(URL).json()['job']['id'] == ids[-1]
    assert view(client, ids[0])['scan_id'] == ids[0]
    assert client.get(URL).json()['job']['id'] == ids[-1]


@pytest.mark.parametrize('query', ['limit=0', 'limit=51', 'limit=true', 'before=0', 'before=-1', 'before=wat'])
def test_invalid_history_query_rejected(setup, query):
    assert setup[0].get(URL+'/history?'+query).status_code == 422


@pytest.mark.parametrize('changes', [dict(is_read='true'), dict(is_read=1), dict(revision=True),
    dict(revision=-1), dict(revision=1.2), dict(scan_id='../daily_papers'), dict(paper_id=''), dict(extra='field')])
def test_strict_reading_input_does_not_write(setup, changes):
    client, path = setup; id = run(client)
    assert client.put(READ, json=body(id, **changes)).status_code == 422
    assert not (path/'assistant_state.db').exists()


def test_requires_actual_paper_id_not_unversioned_guess(setup):
    client, _ = setup; id = run(client)
    assert client.put(READ, json=body(id, paper_id='arxiv:1706.03762')).status_code == 404
    assert client.put(READ, json=body('f'*32)).status_code == 404


def test_two_clients_cannot_overwrite_revision(setup):
    client, _ = setup; id = run(client); barrier = threading.Barrier(2)
    def save(_):
        with TestClient(client.app) as other:
            barrier.wait(2); return other.put(READ, json=body(id))
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(save, range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    actual = view(client, id)['alerts'][0]['reading']
    assert actual['is_read'] is True and actual['revision'] == 1
    same = client.put(READ, json=body(id, revision=1))
    assert same.status_code == 200 and same.json()['reading'] == actual
    assert client.put(READ, json=body(id, revision=0, is_read=False)).status_code == 409
    assert view(client, id)['alerts'][0]['reading'] == actual


@pytest.mark.parametrize('damage', ['missing', 'json', 'identity', 'papers'])
def test_unavailable_or_wrong_archive_is_not_empty_success(setup, damage):
    client, path = setup; id = run(client); file = path/'paper_scan_results'/f'{id}.json'
    result = json.loads(file.read_text())
    if damage == 'missing': file.unlink()
    elif damage == 'json': file.write_text('{broken')
    else:
        result['scan_id' if damage == 'identity' else 'papers'] = 'f'*32 if damage == 'identity' else 'not a list'
        file.write_text(json.dumps(result))
    expected = 404 if damage == 'missing' else 503
    for suffix in ['/papers', '/result']:
        r = client.get(URL+'/'+id+suffix)
        assert r.status_code == expected and 'alerts' not in r.json(), r.text
    assert client.put(READ, json=body(id)).status_code == expected


def test_corrupt_journal_identity_rejected(setup):
    client, path = setup; id = run(client)
    with sqlite3.connect(path/'paper_scans.db') as con:
        payload = json.loads(con.execute('SELECT payload FROM paper_scans WHERE id=?', (id,)).fetchone()[0])
        payload['id'] = 'f'*32
        con.execute('UPDATE paper_scans SET payload=? WHERE id=?', (json.dumps(payload), id))
    for route in [URL, URL+'/history', URL+'/'+id+'/papers']:
        assert client.get(route).status_code == 503


def test_reading_store_failure_keeps_actual_papers_and_does_not_fake_unread(setup):
    client, path = setup; id = run(client)
    (path/'assistant_state.db').write_bytes(b'broken database')
    for route in ['/api/proactive/paper-alerts', URL+'/'+id+'/papers']:
        payload = client.get(route).json()
        assert payload['status'] == 'ok' and len(payload['alerts']) == 1
        assert payload['alerts'][0]['title'] == 'Fixture paper'
        assert payload['reading_status'] == 'unavailable' and payload['alerts'][0]['reading'] is None
        assert 'DatabaseError' in payload['reading_reason']
    assert client.put(READ, json=body(id)).status_code == 503


def test_failed_update_rolls_back_without_losing_saved_reading(setup):
    client, path = setup; id = run(client); saved = client.put(READ, json=body(id)).json()['reading']
    with sqlite3.connect(path/'assistant_state.db') as con:
        con.execute("CREATE TRIGGER deny_reading BEFORE INSERT ON paper_feedback BEGIN SELECT RAISE(ABORT,'disk simulation'); END")
    assert client.put(READ, json=body(id, is_read=False, revision=1)).status_code == 503
    assert view(client, id)['alerts'][0]['reading'] == saved


def test_legacy_latest_can_be_marked_without_inventing_scan_history(setup):
    client, path = setup
    daily.store_path().write_text(json.dumps({'status': 'ok', 'papers': [{'id': 'arxiv:1706.03762v1', 'title': 'Legacy'}]}))
    assert client.get(URL+'/history').json()['items'] == []
    r = client.put(READ, json=body(None)); assert r.status_code == 200, r.text
    assert client.get('/api/proactive/paper-alerts').json()['alerts'][0]['reading']['is_read'] is True
    assert client.get(URL).json()['job'] is None


def test_missing_archive_route_and_corrupt_latest_are_errors(setup):
    client, _ = setup
    assert client.get(URL+'/../papers').status_code == 404
    daily.store_path().write_text('{bad')
    assert client.put(READ, json=body(None)).status_code == 503


def test_reading_wait_does_not_block_other_actual_routes(setup, monkeypatch):
    client, _ = setup; entered = threading.Event(); release = threading.Event(); finished = threading.Event()
    original = ReadingStore.overlay
    def blocked(store, payload):
        entered.set()
        try:
            assert release.wait(2), '读取应在线程池等待，事件循环继续响应其他请求'
            return original(store, payload)
        finally:
            finished.set()
    monkeypatch.setattr(ReadingStore, 'overlay', blocked)
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url='http://isolated') as other:
            pending = asyncio.create_task(other.get('/api/proactive/paper-alerts'))
            try:
                assert await asyncio.to_thread(entered.wait, 1)
                response = await asyncio.wait_for(other.get(URL), .5)
                assert response.status_code == 200 and not finished.is_set()
            finally:
                release.set(); result = await pending
            assert result.json()['status'] == 'never_scanned'
    asyncio.run(exercise())


def test_reading_ignores_legacy_store_and_uses_shared_count_and_timestamp(setup):
    from contextlib import closing
    from mcp_server.state import add_feedback, connect_state
    client, path = setup
    id = run(client)
    # 旧文件不再读取，即使损坏也不影响反馈账本。
    legacy = path / 'paper_reading.db'
    legacy.write_bytes(b'untouched legacy database')
    with closing(connect_state(path / 'assistant_state.db')) as con:
        add_feedback(con, '1706.03762v1', 'read', ts='2026-01-01T00:00:00+00:00')
        add_feedback(con, '1706.03762v1', 'read', on=False, ts='2026-01-02T00:00:00+00:00')
    reading = view(client, id)['alerts'][0]['reading']
    assert reading == dict(status='ok', is_read=False, revision=2, marked_at=1767312000.0)
    assert client.put(READ, json=body(id)).status_code == 409
    response = client.put(READ, json=body(id, revision=2))
    assert response.status_code == 200 and response.json()['reading']['revision'] == 3
    assert legacy.read_bytes() == b'untouched legacy database'


def test_reading_works_on_unmigrated_feedback_schema(setup):
    client, path = setup
    id = run(client)
    with sqlite3.connect(path / 'assistant_state.db') as con:
        con.execute("""CREATE TABLE paper_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('saved','read','hidden','rating')),
            on_value INTEGER, rating INTEGER, ts TEXT NOT NULL, actor TEXT, search_id INTEGER)""")
    saved = client.put(READ, json=body(id))
    assert saved.status_code == 200 and saved.json()['reading']['revision'] == 1
    assert view(client, id)['alerts'][0]['reading'] == saved.json()['reading']
    with sqlite3.connect(path / 'assistant_state.db') as con:
        assert len(con.execute('PRAGMA table_info(paper_feedback)').fetchall()) == 8
        assert con.execute('SELECT paper_id,state,on_value FROM paper_feedback').fetchall() == [('1706.03762v1', 'read', 1)]
