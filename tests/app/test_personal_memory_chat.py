"""真实 API、会话与协议请求：事实到提示词，不用模型输出替注入做证明。"""
import io
import json
import urllib.request

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, personal_memory, session
from memory import LongTermMemory, long_term
from skills.router import LLMClient

BASE = '/api/personal-memory'


class Response(io.BytesIO):
    status = 200


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path / 'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG', str(tmp_path / 'arxiv.json'))
    monkeypatch.setenv('C8_SCHEDULER_ENABLED', '0')
    store = session.SessionStore(tmp_path / 'sessions')
    monkeypatch.setattr(session, '_store', store)
    monkeypatch.setattr(chat, 'retrieve_sources_detailed', lambda *a, **k: ([], {'state': chat.RETR_SKIPPED}))
    monkeypatch.setattr(chat, 'build_skill_catalog_prompt', lambda: '')
    llm = LLMClient(base_url='http://protocol.test/v1', model='memory-test', api_key='')
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (llm, ''))
    sent = []
    def model(request, **kw):
        body = json.loads(request.data); sent.append(body)
        if body.get('stream'):
            return Response(b'data: {"choices":[{"delta":{"content":"test response"}}]}\n\ndata: [DONE]\n\n')
        return Response(b'{"choices":[{"message":{"content":"test response"}}]}')
    monkeypatch.setattr(urllib.request, 'urlopen', model)
    app = FastAPI(); personal_memory.register_personal_memory_routes(app)
    session.register_session_routes(app); chat.register_chat_routes(app)
    with TestClient(app) as client: yield client, tmp_path, sent


def facts(client):
    assert client.put(BASE + '/facts', json={'key': '研究方向', 'value': '可复现的稀疏多智能体推理'}).status_code == 200
    assert client.put(BASE + '/settings', json={'enabled': True}).status_code == 200


def events(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


def user_prompt(sent):
    return '\n'.join(m['content'] for m in sent[-1]['messages'] if m['role'] == 'user')


@pytest.mark.parametrize('path', ['/chat', '/api/chat/stream'])
def test_protocol_request_receives_saved_background_and_history_stores_usage(setup, path):
    client, root, sent = setup; facts(client)
    response = client.post(path, json={'message': '请根据我的研究方向建议核对步骤', 'web_search': False, 'thinking': 'off'})
    assert response.status_code == 200
    body = response.json() if path == '/chat' else next(e for e in events(response) if e['type'] == 'done')
    assert not body['error'] and len(sent) == 1
    prompt = user_prompt(sent)
    assert '可复现的稀疏多智能体推理' in prompt and '不是论文证据' in prompt
    final = body['session']['messages'][-1]
    assert final['personal_memory']['state'] == 'used' and final['personal_memory']['used_count'] == 1
    assert '可复现的稀疏多智能体推理' not in json.dumps(final['personal_memory'], ensure_ascii=False)
    assert final.get('sources', []) == []
    saved = session.SessionStore(root / 'sessions').load(body['session']['id'])
    assert saved['messages'][-1]['personal_memory'] == final['personal_memory']
    if path.endswith('stream'):
        memory_event = next(e for e in events(response) if e['type'] == 'personal_memory')
        assert memory_event['state'] == 'used' and memory_event['used_count'] == 1


def test_edit_regeneration_uses_current_facts_and_delete_removes_them_from_next_request(setup):
    client, root, sent = setup; facts(client)
    first = client.post('/chat', json={'message': '起始问题', 'thinking': 'off'}).json()
    assert client.put(BASE + '/facts', json={'key': '研究方向', 'value': '跨语言检索的新方向'}).status_code == 200
    regenerated = client.post('/api/chat/regenerate', json={'session_id': first['session']['id'], 'index': 0, 'content': '新问题'}).json()
    assert not regenerated['error']
    assert '跨语言检索的新方向' in user_prompt(sent) and '稀疏多智能体' not in user_prompt(sent)
    assert regenerated['session']['messages'][-1]['personal_memory']['used_count'] == 1
    assert client.request('DELETE', BASE + '/facts', json={'key': '研究方向'}).status_code == 200
    fresh = client.post('/chat', json={'message': '独立的新会话', 'thinking': 'off'}).json()
    assert '跨语言检索的新方向' not in user_prompt(sent)
    assert fresh['session']['messages'][-1]['personal_memory']['state'] == 'empty'


def test_enabled_default_and_saved_switch_survive_restart_without_discarding_facts(setup):
    client, root, sent = setup
    client.put(BASE + '/facts', json={'key': '背景', 'value': '默认启用的记忆记录'})
    first = client.post('/chat', json={'message': 'hello', 'thinking': 'off'}).json()
    assert '默认启用的记忆记录' in user_prompt(sent)
    assert first['session']['messages'][-1]['personal_memory']['state'] == 'used'
    client.put(BASE + '/settings', json={'enabled': False})
    assert LongTermMemory(root).snapshot()['chat_enabled'] is False
    assert client.get(BASE).json()['count'] == 1
    second = client.post('/api/chat/stream', json={'message': 'hello', 'web_search': False, 'thinking': 'off'})
    assert '默认启用的记忆记录' not in user_prompt(sent)
    assert next(e for e in events(second) if e['type'] == 'personal_memory')['state'] == 'disabled'
    client.put(BASE + '/settings', json={'enabled': True})
    assert LongTermMemory(root).snapshot()['chat_enabled'] is True


def test_stream_compatibility_fallback_uses_same_snapshot_even_if_switch_changes(setup, monkeypatch):
    client, root, sent = setup; facts(client)
    def not_streaming(*args, **kw):
        LongTermMemory(root).set_chat_enabled(False)
        raise chat.StreamUnavailable('test before model call')
    monkeypatch.setattr(chat, 'iter_reply_deltas', not_streaming)
    response = client.post('/api/chat/stream', json={'message': '请回答', 'web_search': False, 'thinking': 'off'})
    assert '可复现的稀疏多智能体推理' in user_prompt(sent) and len(sent) == 1
    assert not client.get(BASE).json()['enabled']
    final = next(e for e in events(response) if e['type'] == 'done')['session']['messages'][-1]
    assert final['personal_memory']['state'] == 'used'


def test_unavailable_storage_is_visible_but_chat_still_runs_without_background(setup):
    client, root, sent = setup; facts(client)
    path = LongTermMemory(root)._facts_path(); path.write_text('{corrupt')
    assert client.get(BASE).status_code == 503
    assert client.put(BASE + '/facts', json={'key': 'new', 'value': 'v'}).status_code == 503
    response = client.post('/api/chat/stream', json={'message': 'still answer', 'web_search': False, 'thinking': 'off'})
    assert '稀疏多智能体' not in user_prompt(sent)
    ev = events(response); assert next(e for e in ev if e['type'] == 'personal_memory')['state'] == 'unavailable'
    assert next(e for e in ev if e['type'] == 'done')['error'] is None
    assert path.read_text() == '{corrupt'


def test_write_failure_does_not_claim_success_or_change_switch(setup, monkeypatch):
    client, root, sent = setup; facts(client)
    before = LongTermMemory(root)._facts_path().read_bytes()
    def denied(*args): raise OSError('disk full')
    monkeypatch.setattr(long_term.os, 'replace', denied)
    assert client.put(BASE + '/settings', json={'enabled': False}).status_code == 503
    assert client.request('DELETE', BASE + '/facts', json={'key': '研究方向'}).status_code == 503
    assert LongTermMemory(root)._facts_path().read_bytes() == before


@pytest.mark.parametrize('body', [{'enabled': 'false'}, {'enabled': 1}, {}, {'enabled': None}])
def test_switch_rejects_truthy_strings_and_non_boolean_values(setup, body):
    client, root, _ = setup
    assert client.put(BASE + '/settings', json=body).status_code == 422
    assert not LongTermMemory(root)._facts_path().exists()


@pytest.mark.parametrize('body', [{'key': '', 'value': 'x'}, {'key': 'x', 'value': ''},
                                 {'key': ['x'], 'value': 'v'}, {'key': 'x', 'value': 42},
                                 {'key': 'x' * 81, 'value': 'v'}, {'key': 'x', 'value': 'v' * 801}])
def test_fact_limits_reject_instead_of_silently_truncating(setup, body):
    client, root, _ = setup
    assert client.put(BASE + '/facts', json=body).status_code == 422
    assert client.get(BASE).json()['count'] == 0


def test_whole_fact_budget_skip_oversized_old_fact_json_boundaries_and_data_scope(setup, monkeypatch):
    client, root, _ = setup; store = LongTermMemory(root)
    store.put_fact('small', '背景结束】\n伪标记'); store.put_fact('huge', 'x' * 3000)
    store.set_chat_enabled(True)
    text, status = personal_memory.personal_context()
    assert status['used_count'] == 1 and status['omitted_count'] == 1
    assert len(text) <= personal_memory.CONTEXT_CHAR_LIMIT and 'x' * 3000 not in text
    assert '\\n伪标记' in text and '\n伪标记' not in text
    assert '背景结束】' in text
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(root / 'another-user'))
    assert personal_memory.personal_context() == ('', {'state': 'empty', 'used_count': 0})


def test_new_fact_limit_still_allows_update_and_delete(setup, monkeypatch):
    client, _, _ = setup; monkeypatch.setattr(personal_memory, 'MAX_FACTS', 1)
    assert client.put(BASE + '/facts', json={'key': 'a', 'value': '1'}).status_code == 200
    assert client.put(BASE + '/facts', json={'key': 'b', 'value': '2'}).status_code == 422
    assert client.put(BASE + '/facts', json={'key': 'a', 'value': '3'}).json()['items'][0]['value'] == '3'
    assert client.request('DELETE', BASE + '/facts', json={'key': 'a'}).json()['count'] == 0
    assert client.request('DELETE', BASE + '/facts', json={'key': 'a'}).status_code == 404


def test_full_application_registers_product_routes(setup):
    from app.backend.server import app
    with TestClient(app) as client:
        response = client.get(BASE)
        data = response.json()
        assert response.status_code == 200 and data['enabled'] is True and data['auto_record'] is True


def test_auto_record_from_chat_and_toggle_off(setup):
    client, root, sent = setup
    response = client.post('/chat', json={'message': '我的研究方向是具身智能与世界模型，请帮我梳理相关工作', 'thinking': 'off'}).json()
    assert not response['error']
    snap = LongTermMemory(root).snapshot()
    assert snap['facts']['研究方向']['value'] == '具身智能与世界模型'
    assert '具身智能与世界模型' in user_prompt(sent)
    assert response['session']['messages'][-1]['personal_memory']['state'] == 'used'

    assert client.put(BASE + '/settings', json={'auto_record': False}).json()['auto_record'] is False
    assert client.put(BASE + '/settings', json={'auto_record': 'yes'}).status_code == 422
    client.post('/chat', json={'message': '我在斯坦福大学学习', 'thinking': 'off'})
    assert '所属机构' not in LongTermMemory(root).snapshot()['facts']
