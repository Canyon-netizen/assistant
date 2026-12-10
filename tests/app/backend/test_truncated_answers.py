"""生产协议到落盘和评分；合成响应仅验证装置，不作论文理解成绩。"""
import asyncio
import io
import json
import urllib.request

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, llm_runtime, session
from app.backend.chat_prejudge import judge_web_search_need
from app.backend.generation_attempts import prompt_messages
from app.backend.session import SessionStore, message_snapshot
from benchmarks.paper_qa_review import build_review_report, build_review_template, generation_state
from scripts.probes.evaluate_local_paper_qa import collect_stream
from skills.router import LLMClient
from tests.app.test_chat_responsiveness import wired  # noqa: F401


def frames(text):
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith('data: ')]


# ⚠⚠ 2026-10-22（清 F811）：参数名 `wired` **必须**与 fixture 名一致
#   （pytest 按**参数名**去解析 fixture）⇒ 模块级那份 import 不能删、
#   参数名也不能改 ⇒ 保留这份遮蔽，用 noqa 抑制注释（规则 F811）记下理由。
@pytest.fixture
def limited(wired, monkeypatch):  # noqa: F811
    store, _ = wired
    store.create(session_id='cut')
    monkeypatch.setattr(session, '_store', store)
    source = {'n': 1, 'paper_id': 'fixture-paper', 'chunk_id': 18, 'title': 'Fixture', 'snippet': '十个代理的模拟。'}
    retrieval = []
    def retrieve(*a, **kw):
        retrieval.append(kw)
        return [source], {'state': chat.RETR_OK}
    monkeypatch.setattr(chat, 'retrieve_sources_detailed', retrieve)
    state = {'calls': [], 'finish': 'length', 'provider': 'openai', 'empty': False, 'done': True}
    def build():
        target = llm_runtime.LLMTarget(state['provider'], 'fixture-only', 'http://127.0.0.1:9', 'fixture-key')
        return target.build_client()
    monkeypatch.setattr(chat, 'build_llm_client', build)
    def response(request, **kwargs):
        body = json.loads(request.data)
        state['calls'].append(body)
        text = '' if state['empty'] else '合成回答未完成 [1]。'
        if body.get('stream'):
            events = [{'choices': [{'delta': {} if state['empty'] else {'content': text, 'reasoning_content': '合成思考'}}]},
                {'choices': [{'delta': {}, 'finish_reason': state['finish']}]},
                {'choices': [], 'usage': {'prompt_tokens': 10, 'completion_tokens': 7}}]
            raw = ''.join('data: '+json.dumps(e)+'\n\n' for e in events)
            if state['done']:raw += 'data: [DONE]\n\n'
        elif state['provider'] == 'anthropic':
            raw = json.dumps({'content': [{'type': 'text', 'text': text}], 'stop_reason': 'max_tokens' if state['finish'] == 'length' else 'end_turn'})
        else:
            raw = json.dumps({'choices': [{'message': {'content': text}, 'finish_reason': state['finish']}]})
        return io.BytesIO(raw.encode())
    monkeypatch.setattr(urllib.request, 'urlopen', response)
    api = FastAPI(); chat.register_chat_routes(api); session.register_session_routes(api)
    with TestClient(api) as client:
        yield client, store, state, retrieval


def ask(client, **extra):
    body = {'session_id': 'cut', 'message': '说明论文的方法', 'paper_id': 'fixture-paper', 'section': 'Results', 'thinking': 'deep', 'web_search': False}
    body.update(extra)
    result = client.post('/api/chat/stream', json=body)
    assert result.status_code == 200
    return frames(result.text)


def assert_saved(store, done):
    saved = store.load('cut')['messages'][-1]
    assert done['error'] and saved['generation_status'] == 'truncated'
    assert saved['generation_error']['code'] == 'output_limit'
    assert saved['content'].startswith('合成回答未完成 [1]。')
    assert '输出长度上限' in saved['content'] and 'Ultra' not in saved['content']
    assert saved['sources'][0]['chunk_id'] == 18
    assert done['session']['messages'][-1] == saved
    assert SessionStore(store.dir).load('cut')['messages'][-1] == saved
    return saved


@pytest.mark.parametrize('done', [True, False])
def test_real_stream_length_survives_done_or_eof_with_late_usage(limited, done):
    client, store, state, _ = limited;state['done'] = done
    events = ask(client);saved = assert_saved(store, events[-1])
    assert len(state['calls']) == 1
    assert ''.join(e['text'] for e in events if e['type'] == 'delta') == '合成回答未完成 [1]。'
    assert saved['thinking'] == '合成思考'
    assert saved['generation_request']['paper_id'] == 'fixture-paper'
    assert saved['generation_request']['section'] == 'Results'
    perf = next(e for e in events if e['type'] == 'perf')
    assert perf['output_tokens'] == 7
    target = llm_runtime.LLMTarget('openai', 'fixture-only', 'http://127.0.0.1:9', 'fixture-key')
    observed = llm_runtime.runtime_status(target)
    assert observed['status'] == 'unknown' and observed['reachable'] is None
    assert observed['evidence'] == 'generation_limited' and '输出上限' in observed['reason']


@pytest.mark.parametrize('route', ['sync', 'edit', 'fallback'])
@pytest.mark.parametrize('provider', ['openai', 'anthropic'])
def test_blocking_paths_preserve_partial_reply_and_mark_truncated(limited, monkeypatch, route, provider):
    client, store, state, _ = limited;state['provider'] = provider
    if route == 'fallback':
        if provider == 'openai':monkeypatch.setattr(LLMClient, 'iter_chat_full', None)
        body = ask(client)[-1]
    else:
        # The responsiveness fixture skips unscoped retrieval, but these routes need a source.
        monkeypatch.setattr(chat, 'judge_web_search_need', judge_web_search_need)
        if route == 'sync':
            body = client.post('/chat', json={'session_id': 'cut', 'message': '原问题'}).json()
        else:
            store.append_message('cut', 'user', '旧问题')
            body = client.post('/api/chat/regenerate', json={'session_id': 'cut', 'index': 0, 'content': '编辑的问题'}).json()
    saved = assert_saved(store, body)
    assert len(state['calls']) == 1
    assert saved['generation_request']['message'] == ('编辑的问题' if route == 'edit' else '原问题' if route == 'sync' else '说明论文的方法')


def test_latest_truncation_manual_retry_keeps_scope_and_excludes_incomplete_context(limited):
    client, store, state, retrieval = limited
    ask(client);saved = store.load('cut')['messages'][-1]
    assert client.get('/api/chat/sessions/cut').status_code == 200 and len(state['calls']) == 1
    retry = {'index': 1, 'expected': message_snapshot(saved), 'expected_request': saved['generation_request']}
    state['finish'] = 'stop'
    response = client.post('/api/chat/stream', json={'session_id': 'cut', 'retry': retry, 'message': '不能借这个新问题', 'paper_id': 'other'})
    assert response.status_code == 200 and frames(response.text)[-1]['error'] is None
    assert len(state['calls']) == 2 and retrieval[-1]['paper_id'] == 'fixture-paper'
    assert retrieval[-1]['section'] == 'Results' and retrieval[-1]['exclude_chunks'] == []
    assert '合成回答未完成' not in state['calls'][-1]['messages'][-1]['content']
    assert client.post('/api/chat/stream', json={'session_id': 'cut', 'retry': retry}).status_code == 409
    assert len(state['calls']) == 2


@pytest.mark.parametrize('finish,empty,status', [('stop',False,None), (None,False,'interrupted'), ('length',True,'failed')])
def test_normal_completion_missing_finish_and_empty_text_do_not_borrow_length(limited, finish, empty, status):
    client, store, state, _ = limited;state.update(finish=finish,empty=empty,done=bool(finish))
    events = ask(client);saved = store.load('cut')['messages'][-1]
    assert saved.get('generation_status') == status and len(state['calls']) == 1
    assert bool(events[-1]['error']) == bool(status)


@pytest.mark.parametrize('error', [None, 'output_limit'])
def test_collector_and_review_do_not_grade_saved_truncation(error):
    async def stream():
        for event in [{'type':'delta','text':'partial'}, {'type':'done','reply':'partial','error':error,
                'sources':[{'snippet':'evidence'}], 'session':{'messages':[{'generation_status':'truncated'}]}}]:
            yield ('data: '+json.dumps(event)+'\n\n').encode()
    result = asyncio.run(collect_stream(stream()))
    assert result['generation_status'] == generation_state(result) == 'truncated'
    assert result['error'] and result['sources'][0]['snippet'] == 'evidence'
    cases = [{'id':'q','paper_id':'p','question':'why','expected':['actual criterion']}]
    result.update(id='q',paper_id='p',question='why',mode='scoped')
    metadata = {'model':'fixture','provider':'fixture'}
    review = build_review_template(cases, [result], metadata)
    report = build_review_report(cases, [result], metadata, review)
    assert report['overall_understanding_score'] is None
    assert report['normal_scoped']['reviewed_checks'] == 0
    check = review['questions'][0]['checks'][0]
    check.update(verdict='pass',rationale='fixture',answer_quote='partial',source_quote='evidence')
    review['reviewer'] = {'kind':'human','id':'fixture'}
    with pytest.raises(ValueError):build_review_report(cases, [result], metadata, review)


def test_truncated_assistant_is_not_established_context_or_read_progress():
    partial = {'role':'assistant','content':'partial','generation_status':'truncated','sources':[{'paper_id':'p','chunk_id':18}]}
    complete = dict(partial, generation_status='complete', content='actual')
    assert prompt_messages([partial,complete]) == [complete]
    assert chat.prior_shown_chunks([partial], 'p') == []
