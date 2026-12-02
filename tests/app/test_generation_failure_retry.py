"""生产客户端、SSE、持久化、范围绑定与事务负控；不访问真实服务或用户库。"""
import io
import json
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import chat, session, claim_review, llm_runtime
from app.backend.generation_attempts import FAILED_TEXT, public_failure
from app.backend.session import SessionStore, message_snapshot
from core import cli_agents as cli
from tests.app.test_chat_responsiveness import wired, client_for  # noqa: F401


# ⚠⚠ 2026-10-22（清 F811）：参数名 `wired` **必须**与 fixture 名一致
#   （pytest 按**参数名**去解析 fixture）⇒ 模块级那份 import 不能删、
#   参数名也不能改 ⇒ 保留这份遮蔽，用 noqa 抑制注释（规则 F811）记下理由。
@pytest.fixture
def recovery(wired, monkeypatch):  # noqa: F811
    store, measured = wired
    monkeypatch.setattr(session, '_store', store)
    state = {'calls': [], 'status': 429, 'callback': None, 'mode': 'complete', 'model':'probe'}
    source = {'n': 1, 'paper_id': 'bound-paper', 'chunk_id': 18, 'title': 'Research evidence', 'snippet': 'BLEU was 28.4 in this experiment.'}
    retrieval = []
    def retrieve(*args, **kwargs):
        retrieval.append(kwargs)
        return [source], {'state': chat.RETR_OK}
    monkeypatch.setattr(chat, 'retrieve_sources_detailed', retrieve)
    def build():
        target = llm_runtime.LLMTarget('openai',state['model'],'http://127.0.0.1:18776','local-probe-key')
        return target.build_client()
    monkeypatch.setattr(chat, 'build_llm_client', build)
    def response(request, **kwargs):
        state['calls'].append(json.loads(request.data))
        if state['callback']:
            state['callback']()
        if state['status']:
            raise urllib.error.HTTPError(request.full_url, state['status'], 'Rejected', {},
                io.BytesIO(b'{"error":{"message":"private-diagnostic-token stream_options quota exceeded"}}'))
        delta = {'reasoning_content': '尚未完成的推理'} if state['mode'] == 'thinking' else {'content': 'BLEU 为28.4 [1]。'}
        if state['mode'] == 'empty':delta = {}
        payload = {'choices': [{'delta': delta, 'finish_reason': 'stop' if state['mode'] in {'complete','empty'} else None}]}
        ending = 'data: [DONE]\n\n' if state['mode'] in {'complete','empty'} else ''
        return io.BytesIO(('data: ' + json.dumps(payload) + '\n\n' + ending).encode())
    monkeypatch.setattr(urllib.request, 'urlopen', response)
    api = FastAPI(); chat.register_chat_routes(api); session.register_session_routes(api); claim_review.register_claim_review_routes(api)
    with TestClient(api) as client:
        yield client, store, measured, state, retrieval


def ask(client, **extra):
    body = dict(session_id='recover', message='实验结果是什么？', thinking='default', paper_id='bound-paper', section='Results', ccf_only=True)
    body.update(extra)
    response = client.post('/api/chat/stream', json=body)
    assert response.status_code == 200
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


def binding(store):
    message = store.load('recover')['messages'][-1]
    return {'index': 1, 'expected': message_snapshot(message), 'expected_request': message['generation_request']}


@pytest.mark.parametrize('status', [401, 403, 404, 429, 500])
def test_failure_is_one_request_not_an_answer_or_raw_diagnostic(recovery, status):
    client, store, measured, state, _ = recovery;state['status'] = status
    frames = ask(client);saved = store.load('recover')['messages'][-1]
    assert len(state['calls']) == 1  # 429 正文提到 stream_options 也不能触发兼容重试。
    assert saved['content'] == FAILED_TEXT and saved['generation_status'] == 'failed'
    assert saved['generation_error']['http_status'] == status
    assert saved['sources'][0]['chunk_id'] == 18 and saved['scoped_paper'] == 'bound-paper'
    assert saved['generation_request']['section'] == 'Results' and saved['generation_request']['ccf_only'] is True
    assert all(f['type'] not in {'delta', 'perf'} for f in frames)
    assert frames[-1]['error'] and saved['citation_audit']['checked'] == 0
    assert 'private-diagnostic-token' not in json.dumps(saved)
    assert 'private-diagnostic-token' not in json.dumps(list(measured.errors))
    target = llm_runtime.LLMTarget('openai',state['model'],'http://127.0.0.1:18776','local-probe-key')
    observed = llm_runtime.runtime_status(target, {'status':'ok'})
    assert observed['status'] == 'error' and observed['evidence'] == 'generation'
    if status == 429:assert '429' in observed['reason']
    body = {'session_id': 'recover', 'index': 1, 'expected': message_snapshot(saved)}
    assert client.post('/api/chat/claim-review/run', json=body).status_code == 400
    assert SessionStore(store.dir).load('recover')['messages'][-1] == saved


@pytest.mark.parametrize(('reason', 'code', 'message', 'attempts'), [
    ('Token Plan 用量上限 (2056)', 'quota_exhausted',
     '模型服务额度已用尽（配额上限），请等待重置或切换模型后手动重试。', 1),
    ('unknown model', 'not_found', '当前配置的模型名不被该服务识别，请在设置中重新选择可用模型。', 1),
    ('HTTP 429', 'rate_limited', '服务限流或请求过于频繁，请稍后手动重试。', 1),
    ('database is locked', 'busy', '本地 CLI 会话库正忙（并发锁冲突），请稍后手动重试。', 4),
])
def test_minimax_failure_is_safe_in_sse_and_saved_session(recovery, monkeypatch, reason, code, message, attempts):
    from app.backend.config import config

    client, store, _, state, _ = recovery
    monkeypatch.setattr(cli, 'find_agent_binary', lambda _: '/fixtures/mcode')
    monkeypatch.setattr(cli, '_stagger_minimax_launch', lambda: None)
    monkeypatch.setattr(cli.random, 'uniform', lambda *_: -4)
    monkeypatch.setenv('RA_DISABLE_USAGE_ANALYTICS', '1')
    model = cli.CLIAgentClient('minimax_code')
    monkeypatch.setattr(config.llm, 'provider', model.provider)
    monkeypatch.setattr(config.llm, 'llm_model', model.model)
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (model, ''))
    calls = []

    def fail(cmd, **_kwargs):
        calls.append(cmd)
        stdout = json.dumps({'type': 'turn.failed', 'error': {'message': f'{reason} synthetic-stdout-diagnostic'}})
        return 4, stdout, 'synthetic-stderr-diagnostic. Retry after the connection recovers.', False

    monkeypatch.setattr(cli, '_run_subprocess', fail)
    frames = ask(client)
    saved = SessionStore(store.dir).load('recover')['messages'][-1]
    assert len(calls) == attempts and not state['calls']
    assert saved['content'] == FAILED_TEXT and saved['generation_status'] == 'failed'
    error = saved['generation_error']
    assert error['code'] == code and error['http_status'] is None
    assert error['message'].splitlines()[0] == message
    if code == 'not_found':
        assert f'当前配置：{model.provider} · {model.model}。' in error['message']
    assert frames[-1]['error'] == error['message']
    assert all(frame['type'] not in {'delta', 'perf'} for frame in frames)
    assert 'synthetic-stdout-diagnostic' not in json.dumps([saved, frames])
    assert 'synthetic-stderr-diagnostic' not in json.dumps([saved, frames])


@pytest.mark.parametrize(('detail', 'code'), [
    ('quota_exceeded', 'quota_exhausted'), ('配额已达上限', 'quota_exhausted'),
    ('rate_limited', 'rate_limited'), ('触发限流', 'rate_limited'),
    ('invalid_model', 'not_found'), ('未提供请求的模型配置', 'not_found'),
    ('sqlite_busy', 'busy'), ('database is locked', 'busy'),
])
def test_public_failure_maps_minimax_reasons_without_returning_private_diagnostics(detail, code):
    failure = public_failure(RuntimeError(f'{detail} synthetic-private-diagnostic'))
    assert failure.summary['code'] == code and failure.summary['http_status'] is None
    assert 'synthetic-private-diagnostic' not in failure


def test_retry_uses_saved_question_and_scope_not_current_input_and_does_not_repeat_failure_context(recovery):
    client, store, _, state, retrieval = recovery
    ask(client);retry = binding(store);state.update(status=0, model='restored-model')
    response = client.post('/api/chat/stream', json={'session_id': 'recover', 'retry': retry,
        'message': '不能借这个问题', 'paper_id': 'different-paper', 'section': 'wrong', 'thinking': 'ultra'})
    assert response.status_code == 200
    frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    assert len(state['calls']) == 2
    assert state['calls'][-1]['model'] == 'restored-model'
    assert retrieval[-1]['paper_id'] == 'bound-paper' and retrieval[-1]['section'] == 'Results'
    assert retrieval[-1]['exclude_chunks'] == []  # 失败不推进已读块。
    sent = state['calls'][-1]['messages'][-1]['content']
    assert FAILED_TEXT not in sent and '不能借这个问题' not in sent
    messages = store.load('recover')['messages']
    assert len(messages) == 4 and messages[2]['content'] == messages[0]['content']
    assert 'generation_status' not in messages[-1] and frames[-1]['error'] is None
    assert frames[-1]['session']['messages'] == messages
    # 已有后续消息的旧按钮不能再次发送，且加载/导出不请求模型。
    assert client.post('/api/chat/stream', json={'session_id': 'recover', 'retry': retry}).status_code == 409
    assert client.get('/api/chat/sessions/recover').status_code == 200 and len(state['calls']) == 2


@pytest.mark.parametrize('change', ['delete', 'edit', 'sources', 'request'])
def test_changed_target_is_rejected_before_retry_request(recovery, change):
    client, store, _, state, _ = recovery;ask(client);retry = binding(store)
    if change == 'delete':store.delete('recover')
    elif change == 'edit':store.edit_user_message('recover', 0, '新问题')
    else:
        data = store.load('recover')
        if change == 'sources':data['messages'][1]['sources'] = []
        else:data['messages'][1]['generation_request']['paper_id'] = 'different'
        store.save(data)
    assert client.post('/api/chat/stream', json={'session_id': 'recover', 'retry': retry}).status_code == 409
    assert len(state['calls']) == 1


def test_duplicate_retry_append_is_a_transaction_not_two_model_questions(recovery):
    client, store, _, state, _ = recovery;ask(client);retry = binding(store)
    def append():
        try:return store.append_retry_user('recover', retry)
        except LookupError:return None
    with ThreadPoolExecutor(2) as pool:results = list(pool.map(lambda _: append(), range(2)))
    assert sum(r is not None for r in results) == 1
    assert len(store.load('recover')['messages']) == 3 and len(state['calls']) == 1


@pytest.mark.parametrize('mode', ['partial', 'thinking', 'empty'])
def test_protocol_eof_or_empty_completion_is_not_success_or_automatic_retry(recovery, mode):
    client, store, _, state, retrieval = recovery
    state.update(status=0, mode=mode)
    frames = ask(client);saved = store.load('recover')['messages'][-1]
    assert len(state['calls']) == 1 and frames[-1]['error']
    assert saved['generation_status'] == ('failed' if mode == 'empty' else 'interrupted')
    if mode == 'partial':assert saved['content'].startswith('BLEU 为28.4')
    if mode == 'thinking':assert saved['thinking'] == '尚未完成的推理'
    state['mode'] = 'complete'
    assert client.post('/api/chat/stream', json={'session_id':'recover', 'retry':binding(store)}).status_code == 200
    assert len(state['calls']) == 2 and retrieval[-1]['exclude_chunks'] == []
    sent = state['calls'][-1]['messages'][-1]['content']
    assert '尚未完成的推理' not in sent and '回答中途断开' not in sent


def test_unconfigured_model_is_a_safe_failed_record_without_a_provider_call(recovery, monkeypatch):
    client, store, _, state, _ = recovery
    monkeypatch.setattr(chat, 'build_llm_client', lambda:(None, '请先配置模型'))
    frames = ask(client);saved = store.load('recover')['messages'][-1]
    assert not state['calls'] and frames[-1]['error']
    assert saved['generation_status'] == 'failed' and saved['generation_error']['code'] == 'unconfigured'


def test_compatibility_rejection_followed_by_429_reports_terminal_status(recovery, monkeypatch):
    client, store, _, state, _ = recovery
    def response(request, **kwargs):
        state['calls'].append(json.loads(request.data))
        status = 400 if len(state['calls']) == 1 else 429
        raise urllib.error.HTTPError(request.full_url,status,'Rejected',{},io.BytesIO(b'stream_options rejected'))
    monkeypatch.setattr(urllib.request,'urlopen',response)
    ask(client);saved = store.load('recover')['messages'][-1]
    assert len(state['calls']) == 2 and all(c['stream'] for c in state['calls'])
    assert 'stream_options' in state['calls'][0] and 'stream_options' not in state['calls'][1]
    assert saved['generation_error']['http_status'] == 429


def test_unspecified_generation_defaults_are_captured_before_settings_change(recovery, monkeypatch):
    client, store, _, state, _ = recovery
    from app.backend import config
    monkeypatch.setattr(config.config.llm,'temperature',0.23)
    frames = ask(client, thinking=None)
    saved = store.load('recover')['messages'][-1]
    assert saved['generation_request']['temperature'] == 0.23
    assert saved['generation_request']['thinking'] == 'default'
    monkeypatch.setattr(config.config.llm,'temperature',0.9)
    monkeypatch.setattr(chat,'_config_reasoning_mode',lambda:'ultra')
    state['status'] = 0
    response = client.post('/api/chat/stream',json={'session_id':'recover','retry':binding(store)})
    assert response.status_code == 200 and len(state['calls']) == 2
    assert state['calls'][-1]['temperature'] == 0.23
    assert state['calls'][-1]['thinking']['type'] == 'disabled'


@pytest.mark.parametrize('path', ['sync','edit'])
def test_sync_and_edit_paths_save_failure_without_raw_provider_details(recovery, path):
    _, store, _, state, _ = recovery
    store.create(session_id='sync')
    if path == 'edit':
        store.append_message('sync','user','旧问题')
        store.append_message('sync','assistant','旧回答')
        result = chat.edit_and_regenerate('sync',0,'编辑后的问题')
    else:result = chat.send_message('sync','原问题',thinking='default')
    saved = store.load('sync')['messages'][-1]
    assert len(state['calls']) == 1 and result['error']
    assert saved['content'] == FAILED_TEXT and saved['generation_error']['http_status'] == 429
    assert saved['generation_status'] == 'failed' and 'private-diagnostic-token' not in json.dumps(saved)


def test_sync_thinking_without_answer_is_retained_as_incomplete(recovery, monkeypatch):
    _, store, _, _, _ = recovery
    class Empty:
        def chat_full(self,*args,**kwargs):return {'text':'','thinking':'还在推理'}
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Empty(),''))
    store.create(session_id='thinking')
    result = chat.send_message('thinking','测试正文为空')
    saved = store.load('thinking')['messages'][-1]
    assert result['error'] and saved['thinking'] == '还在推理'
    assert saved['generation_status'] == 'interrupted'


@pytest.mark.parametrize('change', ['delete', 'edit'])
def test_generation_finishing_after_edit_or_delete_does_not_resurrect(recovery, change):
    client, store, _, state, _ = recovery;ask(client);retry = binding(store);state['status'] = 0
    state['callback'] = lambda: store.delete('recover') if change == 'delete' else store.edit_user_message('recover', 2, '修改的问题')
    response = client.post('/api/chat/stream', json={'session_id': 'recover', 'retry': retry})
    frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    assert '未保存' in frames[-1]['error'] and frames[-1]['session'] is None
    saved = store.load('recover')
    assert saved is None if change == 'delete' else saved['messages'][-1]['content'] == '修改的问题'
