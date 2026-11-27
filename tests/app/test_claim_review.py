"""证据核查 HTTP、持久化、并发编辑和原子写入；只写隔离会话。"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, claim_review as review, session


QUOTE = 'Accuracy was 12% on the held-out dataset.'


class Model:
    model = 'controlled-fixture'
    calls = 0
    callback = None
    def chat_full(self, **kwargs):
        self.calls += 1
        assert QUOTE in kwargs['user']
        assert '准确率为 12%' in kwargs['user']
        if self.callback:
            self.callback()
        return {'text': json.dumps({'items': [{'id': 1, 'verdict': 'supported', 'reason': '片段报告该数值',
                                              'evidence': [{'n': 7, 'quote': QUOTE}], 'parts': [{'text':'准确率为 12% [7]。', 'verdict':'supported', 'reason':'片段报告该数值', 'evidence':[1]}]}]})}


@pytest.fixture
def app(tmp_path, monkeypatch):
    store = session.SessionStore(tmp_path / 'sessions')
    monkeypatch.setattr(session, '_store', store)
    store.create(session_id='fixture')
    store.append_message('fixture', 'user', '评估结果是什么？')
    saved = store.append_message('fixture', 'assistant', '准确率为 12% [7]。',
                                sources=[{'n': 7, 'paper_id': 'fixture-paper', 'chunk_id': 19,
                                          'title': 'Study', 'snippet': QUOTE}])
    body = {'session_id': 'fixture', 'index': 1, 'expected': session.message_snapshot(saved['messages'][1])}
    model = Model()
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (model, ''))
    api = FastAPI()
    review.register_claim_review_routes(api)
    session.register_session_routes(api)
    return TestClient(api), store, body, model


def test_status_run_reopen_export_share_exact_reply_and_source(app):
    client, store, body, model = app
    assert client.post('/api/chat/claim-review/status', json=body).json()['report'] is None
    assert model.calls == 0
    result = client.post('/api/chat/claim-review/run', json=body).json()
    assert result['status'] == 'ok'
    report = result['report']
    assert report['entries'][0]['verdict'] == 'supported' and report['model_reviewed'] == 1
    assert '未认证论文真实性' in report['scope'] and 'passed' not in json.dumps(report)
    restarted = session.SessionStore(store.dir)
    assert restarted.load('fixture')['messages'][1]['claim_review'] == report
    assert client.post('/api/chat/claim-review/status', json=body).json()['report'] == report
    exported = client.post('/api/chat/claim-review/export', json=dict(body, report_id=report['report_id']))
    assert exported.status_code == 200 and QUOTE in exported.text and 'fixture-paper' in exported.text
    assert '回复绑定' in exported.text and '提示词' in exported.text
    assert client.post('/api/chat/claim-review/export', json=dict(body, report_id='old')).status_code == 409
    assert model.calls == 1


@pytest.mark.parametrize('mutate', [lambda s: s.delete('fixture'), lambda s: s.edit_user_message('fixture', 0, '新问题')])
def test_deleted_or_edited_during_review_cannot_resurrect_reply(app, mutate):
    client, store, body, model = app
    model.callback = lambda: mutate(store)
    result = client.post('/api/chat/claim-review/run', json=body).json()
    assert result['status'] == 'changed' and 'report' not in result
    saved = store.load('fixture')
    assert saved is None or len(saved['messages']) == 1


@pytest.mark.parametrize('field,new_value', [('content', '不同结论 [7]。'), ('ts', 'different'), ('message_id', 'different'),
                                          ('sources', [])])
def test_snapshot_rejects_wrong_reply_before_model_call(app, field, new_value):
    client, store, body, model = app
    body['expected'][field] = new_value
    assert client.post('/api/chat/claim-review/run', json=body).status_code == 409
    assert model.calls == 0


def test_source_change_during_model_call_rejects_report(app):
    client, store, body, model = app
    def change():
        saved = store.load('fixture'); saved['messages'][1]['sources'][0]['snippet'] = 'Other evidence'
        store.save(saved)
    model.callback = change
    assert client.post('/api/chat/claim-review/run', json=body).json()['status'] == 'changed'
    assert 'claim_review' not in store.load('fixture')['messages'][1]


def test_append_and_rename_during_model_call_preserve_both_changes_and_report(app):
    client, store, body, model = app
    def change():
        store.append_message('fixture', 'user', '后续问题')
        store.rename('fixture', '修改标题')
    model.callback = change
    assert client.post('/api/chat/claim-review/run', json=body).json()['status'] == 'ok'
    saved = store.load('fixture')
    assert saved['title'] == '修改标题' and saved['messages'][-1]['content'] == '后续问题'
    assert saved['messages'][1]['claim_review']['model_reviewed'] == 1


def test_write_failure_is_not_saved_and_keeps_previous_file(app, monkeypatch):
    client, store, body, model = app
    original = (store.dir / 'fixture.json').read_bytes()
    monkeypatch.setattr(session.os, 'replace', lambda *a: (_ for _ in ()).throw(OSError('fixture failure')))
    result = client.post('/api/chat/claim-review/run', json=body).json()
    assert result['status'] == 'storage_error' and result['report']['model_reviewed'] == 1
    assert (store.dir / 'fixture.json').read_bytes() == original
    assert list(store.dir.glob('.session-*')) == []
    assert store.append_message('fixture', 'user', '不得报保存成功') is None


def test_same_message_duplicate_requests_are_busy(app):
    client, store, body, model = app
    entered, release = threading.Event(), threading.Event()
    model.callback = lambda: (entered.set(), release.wait(5))
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(review.run_review, body, store)
        assert entered.wait(3)
        assert review.run_review(body, store)['status'] == 'busy'
        release.set()
        assert first.result(timeout=3)['status'] == 'ok'
    assert model.calls == 1 and not review._running


def test_root_shared_lock_does_not_drop_concurrent_messages(app):
    _, store, _, _ = app
    second = session.SessionStore(store.dir)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda n: (store if n % 2 else second).append_message('fixture', 'user', str(n)), range(24)))
    assert all(results)
    messages = store.load('fixture')['messages']
    assert len(messages) == 26 and len({m['message_id'] for m in messages}) == 26


def test_atomic_write_never_publishes_partial_json(app, monkeypatch):
    _, store, _, _ = app
    original = (store.dir / 'fixture.json').read_bytes()
    replace = session.os.replace
    observed = []
    def inspect(src, dst):
        observed.append(json.loads((store.dir / 'fixture.json').read_bytes()))
        assert (store.dir / 'fixture.json').read_bytes() == original
        assert json.loads(src.read_text())['messages'][-1]['content'] == '新消息'
        replace(src, dst)
    monkeypatch.setattr(session.os, 'replace', inspect)
    assert store.append_message('fixture', 'user', '新消息') and len(observed) == 1


def test_missing_model_persists_unknown_and_is_retriable(app, monkeypatch):
    client, store, body, model = app
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (None, 'not configured'))
    result = client.post('/api/chat/claim-review/run', json=body).json()
    assert result['status'] == 'ok' and result['report']['state'] == 'unknown'
    assert result['report']['entries'][0]['verdict'] == 'unknown' and model.calls == 0
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (model, ''))
    retry = client.post('/api/chat/claim-review/run', json=body).json()['report']
    assert retry['state'] == 'advisory' and retry['report_id'] != result['report']['report_id']


@pytest.mark.parametrize('sources,reason', [([], '缺失'), ([{'n': 7, 'paper_id': 'x', 'title': 'Study', 'snippet': 'Study'}], '只有标题'),
    ([{'n': 7, 'paper_id': 'x', 'snippet': ''}], '缺少可读'), ([{'n': 7, 'snippet': QUOTE}], '缺少可读'),
    ([{'n': 7, 'paper_id': 'x', 'snippet': QUOTE}] * 2, '重复')])
def test_non_evidence_never_calls_model(sources, reason, monkeypatch):
    claims, valid, _ = review.prepare({'content': '结论 [7]。', 'sources': sources})
    assert reason in claims[0]['reason'] and not valid


def test_segmentation_masks_code_links_and_keeps_decimal_and_exact_spans():
    text = '```python\na[7]\n```\n准确率 0.12 [7]。[7](https://example.test)\n无来源。\n`x[9]`'
    claims, _, _ = review.prepare({'content': text, 'sources': [{'n': 7, 'paper_id': 'x', 'snippet': QUOTE}]})
    assert len(claims) == 2 and claims[0]['citations'] == [7] and claims[1]['citations'] == []
    assert all(text[slice(*c['span'])] == c['text'] for c in claims)


def test_coverage_bounds_candidates_text_and_sources(monkeypatch):
    monkeypatch.setattr(review, 'MAX_TEXT', 100)
    monkeypatch.setattr(review, 'MAX_CLAIMS', 2)
    monkeypatch.setattr(review, 'MAX_SOURCE', 20)
    claims, sources, coverage = review.prepare({'content': '结论 [7]。' * 40,
        'sources': [{'n': 7, 'paper_id': 'x', 'snippet': QUOTE}]})
    assert len(claims) == 2 and len(sources[7]['snippet']) == 20
    assert coverage['state'] == 'partial' and coverage['omitted_candidates'] > 0 and coverage['omitted_characters'] > 0


def test_only_needed_sources_are_forwarded():
    claims, sources, _ = review.prepare({'content': '结论 [7]。', 'sources': [
        {'n': 7, 'paper_id': 'x', 'snippet': QUOTE}, {'n': 1, 'paper_id': 'private', 'snippet': 'NEVER-SEND'}]})
    assert list(sources) == [7]


@pytest.mark.parametrize('body', [{}, {'session_id': '../secret', 'index': 0, 'expected': {}},
    {'session_id': 'fixture', 'index': True, 'expected': {}}, {'session_id': 'fixture', 'index': -1, 'expected': {}}])
def test_bad_targets_never_run_model(app, body):
    client, _, _, model = app
    assert client.post('/api/chat/claim-review/run', json=body).status_code in {400, 409}
    assert model.calls == 0
