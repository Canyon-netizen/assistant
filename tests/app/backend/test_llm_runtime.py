"""配置、目录与生成观测分别验；HTTP 夹具跑真实客户端，不打桩成功结论。"""
import asyncio
import http.client
import json
import socket
import threading
import urllib.request
import urllib.response
from contextlib import contextmanager
from email.message import Message
from http.server import BaseHTTPRequestHandler
from io import BytesIO
from types import SimpleNamespace

import pytest

from app.backend import chat, config, llm, llm_runtime as runtime
from app.backend.health import HealthChecker


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("probe", ["test_connection", "probe_chat_path"])
@pytest.mark.parametrize("location, code, same_origin", [
    ("/redirected", 307, True),
    ("https://Provider.Example:443/redirected", 308, True),
    ("https://other.example/redirected", 308, False),
    ("https://provider.example:8443/redirected", 307, False),
    ("http://provider.example:443/redirected", 307, False),
    ("ftp://provider.example/redirected", 307, False),
])
def test_probe_redirect_only_forwards_auth_to_same_origin(monkeypatch, provider, probe, location, code, same_origin):
    requests = []
    final_body = {
        "data": [{"id": "m"}],
        "choices": [{"message": {"content": "OK"}}],
        "content": [{"type": "text", "text": "OK"}],
    }

    def transport(_handler, _connection_type, req, **_):
        requests.append(req)
        first = len(requests) == 1
        headers = Message()
        if first:
            headers["Location"] = location
        body = BytesIO(b"" if first else json.dumps(final_body).encode())
        response = urllib.response.addinfourl(body, headers, req.full_url, code if first else 200)
        response.msg = "Redirect" if first else "OK"
        return response

    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", transport)
    result = asyncio.run(getattr(llm.LLMStatus, probe)(
        provider, "https://provider.example", "synthetic-test-key", "m",
    ))
    auth = {"x-api-key": "synthetic-test-key"}
    if provider == "openai":
        auth["authorization"] = "Bearer synthetic-test-key"

    def credentials(req):
        return {name.lower(): value for name, value in req.header_items()
                if name.lower() in {"authorization", "x-api-key"}}

    assert credentials(requests[0]) == auth
    if location.startswith("ftp:"):
        assert len(requests) == 1 and result["status"] == "error"
    else:
        assert len(requests) == 2 and result["status"] == "ok"
        original, redirected = requests
        assert credentials(redirected) == (auth if same_origin else {})
        assert redirected.get_method() == original.get_method()
        assert redirected.data == original.data
        assert redirected.full_url.endswith("/redirected")


@pytest.fixture(autouse=True)
def clean():
    runtime.clear_observations()
    llm.invalidate_llm_status_cache()
    yield
    runtime.clear_observations()
    llm.invalidate_llm_status_cache()


@contextmanager
def service(directory=200, generation='ok'):
    state = {'directory': directory, 'generation': generation, 'requests': [], 'base': 'http://127.0.0.1:1'}
    threads = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, body, kind='application/json'):
            raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            state['requests'].append(('GET', self.path, None))
            data = {'models': [{'name': 'local-model'}]} if self.path.endswith('/api/tags') else {'data': [{'id': 'cloud-model'}]}
            self.send(state['directory'], data)

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['requests'].append(('POST', self.path, data))
            mode = state['generation']
            if mode == 'failure':
                return self.send(503, {'error': 'unavailable'})
            if mode == 'html':
                return self.send(200, '<html>API homepage</html>', 'text/html')
            content = '' if mode == 'empty' else '这是有效回复。'
            if data.get('stream'):
                text = 'data: '+json.dumps({'choices': [{'delta': {'content': content}}]})+'\n\n'
                if mode != 'eof':
                    text += 'data: '+json.dumps({'choices': [{'delta': {}, 'finish_reason': 'stop'}]})+'\n\ndata: [DONE]\n\n'
                return self.send(200, text, 'text/event-stream')
            if self.path.endswith('/v1/messages'):
                return self.send(200, {'content': [{'type': 'text', 'text': content}], 'stop_reason': 'end_turn'})
            self.send(200, {'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}]})

    def respond(peer):
        with peer:
            Handler(peer, ("127.0.0.1", 1), None)

    class SocketPairConnection(http.client.HTTPConnection):
        def connect(self):
            self.sock, peer = socket.socketpair()
            self.sock.settimeout(self.timeout)
            thread = threading.Thread(target=respond, args=(peer,), daemon=True)
            threads.append(thread)
            thread.start()

    do_open = urllib.request.AbstractHTTPHandler.do_open

    def transport(handler, _connection_type, req, **kwargs):
        assert req.host == "127.0.0.1:1", "模型夹具只处理自己的地址"
        return do_open(handler, SocketPairConnection, req, **kwargs)

    # 保留 urllib 请求与 HTTP/SSE 字节解析，同时让夹具可在禁止监听端口的环境中运行。
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(urllib.request.AbstractHTTPHandler, "do_open", transport)
        try:
            yield state
        finally:
            for thread in threads:
                thread.join(timeout=2)
                assert not thread.is_alive()


def configure(monkeypatch, base, provider='openai', model='cloud-model'):
    settings = {'provider': provider, 'llm_base_url': base, 'llm_api_key': 'test-key',
                'llm_model': model, 'ollama_model': 'local-model'}
    for k, v in settings.items():
        monkeypatch.setattr(config.config.llm, k, v)
    return runtime.LLMTarget.from_settings(settings)


def status(target):
    return asyncio.run(llm.LLMStatus.check_all(
        llm_base_url=target.base_url, llm_api_key=target.api_key,
        llm_model=target.model, provider=target.provider))


@pytest.mark.parametrize('provider,suffix,model', [('openai','/v1','cloud-model'), ('ollama','/v1','local-model'), ('anthropic','/v1/messages','cloud-model')])
def test_selected_target_and_generation_even_when_directory_missing(monkeypatch, provider, suffix, model):
    with service(directory=501) as http:
        target = configure(monkeypatch, http['base']+suffix, provider)
        client, reason = chat.build_llm_client()
        assert not reason
        assert client.base_url == target.base_url and client.model == model
        before = status(target)
        assert before['active'] is None and before['runtime']['reachable'] is None
        assert len(http['requests']) == 1 and http['requests'][0][0] == 'GET'
        reply, error, _ = chat.generate_reply_full([{'role':'user','content':'回复一条科研任务说明'}])
        assert reply == '这是有效回复。' and error is None
        after = status(target)
        assert after['active'] == provider
        assert after['runtime']['evidence'] == 'generation'
        assert chat.llm_status()['reachable'] is True
        assert HealthChecker().check_llm_service()['status'] == 'ok'
        path = target.base_url+('/v1/messages' if provider == 'anthropic' else '/chat/completions')
        assert [r[1] for r in http['requests'] if r[0] == 'POST'] == [path.removeprefix(http['base'])]
        assert http['requests'][-1][2]['model'] == model
        assert sum(r[0] == 'GET' for r in http['requests']) == 1


@pytest.mark.parametrize('generation', ['failure', 'empty', 'html'])
def test_directory_success_does_not_hide_failed_reply(monkeypatch, generation):
    with service(generation=generation) as http:
        target = configure(monkeypatch, http['base']+'/v1')
        before = status(target)
        assert before['openai']['status'] == 'ok'
        assert before['active'] is None and before['runtime']['status'] == 'unknown'
        reply, _, _ = chat.generate_reply_full([{'role':'user','content':'测试任务'}])
        assert 'ollama serve' not in reply
        assert '当前没有可用的 LLM' not in reply
        after = status(target)
        assert after['active'] is None and after['runtime']['status'] == 'error'
        assert chat.llm_status()['reachable'] is False
        assert HealthChecker().check_llm_service()['status'] == 'error'


@pytest.mark.parametrize('mode,expected', [('ok','ok'), ('empty','error'), ('failure','error'), ('eof','error')])
def test_real_stream_requires_visible_text_and_observed_completion(monkeypatch, mode, expected):
    with service(generation=mode) as http:
        target = configure(monkeypatch, http['base']+'/v1')
        if mode != 'ok':
            with pytest.raises(Exception):
                list(chat.iter_reply_deltas([{'role':'user','content':'测试流式任务'}]))
        else:
            events = list(chat.iter_reply_deltas([{'role':'user','content':'测试流式任务'}]))
            if mode == 'ok':
                assert ''.join(e.get('text','') for e in events) == '这是有效回复。'
        assert runtime.runtime_status(target)['status'] == expected


def test_user_cancellation_does_not_record_server_failure(monkeypatch):
    target = configure(monkeypatch, 'https://example.invalid/v1')
    client, _ = target.build_client()
    runtime.record_client_result(client, True)
    def pieces(*args, **kwargs):
        yield {'text':'尚在回复'}
        yield {'text':'下一部分','done':True}
    monkeypatch.setattr(client, 'iter_chat_full', pieces)
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (client,''))
    stream = chat.iter_reply_deltas([{'role':'user','content':'任务'}])
    next(stream)
    stream.close()
    assert runtime.runtime_status(target)['status'] == 'ok'


def test_another_healthy_service_cannot_override_selected_provider(monkeypatch):
    calls = []
    async def directory(url, **kwargs):
        calls.append(url)
        return {'data': []} if not url.endswith('/api/tags') else {'models': []}
    monkeypatch.setattr(llm, '_fetch_json', directory)
    target = configure(monkeypatch, 'https://chosen.invalid/v1')
    result = status(target)
    assert calls == ['https://chosen.invalid/v1/models']
    assert result['ollama']['status'] == 'not_selected' and result['active'] is None
    assert result['configured_provider'] == 'openai'


@pytest.mark.parametrize('changed', ['provider','model','base_url','api_key'])
def test_old_client_result_cannot_prove_new_configuration(changed):
    target = runtime.LLMTarget('openai','m','https://h/v1','key')
    client, _ = target.build_client()
    values = dict(provider=target.provider, model=target.model, base_url=target.base_url, api_key=target.api_key)
    values[changed] += '-changed'
    newer = runtime.LLMTarget(**values)
    runtime.record_client_result(client, True)
    assert runtime.runtime_status(target)['status'] == 'ok'
    assert runtime.runtime_status(newer)['status'] == 'unknown'


def test_observations_expire_and_remain_bounded_without_secrets(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(runtime.time, 'monotonic', lambda: now[0])
    targets = [runtime.LLMTarget('openai',f'm{i}','https://h/v1','private-test-key') for i in range(10)]
    for target in targets:
        client, _ = target.build_client()
        runtime.record_client_result(client, False, 'private-test-key request contents')
    assert len(runtime._observations) == runtime.MAX_OBSERVATIONS
    assert runtime.runtime_status(targets[0])['status'] == 'unknown'
    assert 'private-test-key' not in repr(runtime._observations)
    assert 'request contents' not in repr(runtime._observations)
    assert runtime.runtime_status(targets[-1])['status'] == 'error'
    now[0] += runtime.OBSERVATION_TTL
    assert runtime.runtime_status(targets[-1])['status'] == 'unknown'


def test_passive_result_without_directory_cache_is_read_only(monkeypatch):
    target = configure(monkeypatch, 'https://example.invalid/v1')
    client, _ = target.build_client()
    runtime.record_client_result(client, True)
    def no_network(*args, **kwargs):
        pytest.fail('同步状态读取不应发网络请求')
    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", no_network)
    assert chat.llm_status()['reachable'] is True
    assert HealthChecker().check_llm_service()['status'] == 'ok'
    from app.backend.monitor import get_monitor
    assert get_monitor().health()['checks']['llm']['state'] == 'ok'


@pytest.mark.parametrize('provider', ['openai','anthropic','ollama'])
@pytest.mark.parametrize('mode,expected', [('ok','ok'), ('empty','error'), ('html','error'), ('failure','error')])
def test_manual_probe_uses_only_actual_chat_target(provider, mode, expected):
    with service(generation=mode) as http:
        base = http['base']+('/v1/messages' if provider == 'anthropic' else '/v1')
        result = asyncio.run(llm.LLMStatus.probe_chat_path(provider,base,'test-key','m'))
        assert result['status'] == expected
        path = '/v1/messages' if provider == 'anthropic' else '/v1/chat/completions'
        assert len(http['requests']) == 1 and http['requests'][0][:2] == ('POST',path)
        assert http['requests'][0][2]['model'] == 'm'


@pytest.mark.parametrize('data', [{}, {'data': 'wrong'}, {'data':[None]}, {'data':[{'id':42}]}])
def test_malformed_directory_is_not_a_positive_observation(monkeypatch, data):
    async def invalid(*args, **kwargs): return data
    monkeypatch.setattr(llm, '_fetch_json', invalid)
    result = asyncio.run(llm.LLMStatus.check_all('https://h/v1','key','m',provider='openai'))
    assert result['openai']['status'] != 'ok'
    assert result['runtime']['reachable'] is None and result['active'] is None


def test_anthropic_directory_uses_get_and_version_header(monkeypatch):
    seen = []
    async def directory(url, headers, timeout):
        seen.append((url,headers))
        return {'data': []}
    monkeypatch.setattr(llm,'_fetch_json',directory)
    result = asyncio.run(llm.LLMStatus.check_all('https://h/v1/messages','key','m',provider='anthropic'))
    assert seen == [('https://h/v1/models', {'x-api-key':'key','anthropic-version':llm.ANTHROPIC_VERSION})]
    assert result['runtime']['status'] == 'unknown' and result['active'] is None


def test_health_unknown_never_counts_as_healthy():
    checker = HealthChecker()
    checker.checks = [{'name':'LLM 服务','status':'unknown'}]
    summary = checker.summary()
    assert summary['unknown'] == 1 and summary['healthy'] is False


def test_invalid_configuration_is_not_ready_and_url_secrets_not_returned():
    bad = runtime.LLMTarget.from_settings({'provider':'openai','llm_base_url':'https://h:wrong/v1','llm_api_key':'key','llm_model':'m'})
    assert runtime.runtime_status(bad)['status'] == 'unconfigured'
    target = runtime.LLMTarget('openai','m','https://user:password@h/v1?token=private','private-key')
    text = json.dumps(runtime.runtime_status(target))
    assert target.public_base_url == 'https://h/v1'
    assert all(secret not in text for secret in ['password','token=','private-key','user:'])


@pytest.mark.parametrize('provider', ['openai','anthropic','ollama'])
def test_recovery_hint_is_scoped_to_configured_channel(monkeypatch, provider):
    configure(monkeypatch, 'http://127.0.0.1:9876',provider)
    text = chat._degraded_hint()
    assert provider in text and '当前没有可用的 LLM' not in text
    assert '不依赖模型的操作仍可使用' in text
    if provider != 'ollama':
        assert '下载' not in text and '本地模型服务' not in text
    else:
        assert '127.0.0.1:9876' in text and '下载' in text


@pytest.mark.parametrize('provider,thinking,effort,expected',[
 ('llama_cpp',False,'high',{'chat_template_kwargs':{'enable_thinking':False}}),
 ('llama_cpp',True,'high',{'chat_template_kwargs':{'enable_thinking':True},'reasoning_effort':'high'}),
 ('llama_cpp',True,'none',{'chat_template_kwargs':{'enable_thinking':True}}),
 ('ollama',False,'high',{'reasoning_effort':'none'}),
 ('ollama',True,None,{'reasoning_effort':'high'}),
 ('openai',False,None,{'thinking':{'type':'disabled'}}),
])
def test_configured_protocol_controls_sync_and_stream_payloads_without_url_guessing(monkeypatch,provider,thinking,effort,expected):
 with service() as http:
  target=configure(monkeypatch,http['base'],provider);client,reason=chat.build_llm_client();assert not reason
  client.chat_full(system='s',user='u',thinking=thinking,reasoning_effort=effort,max_tokens=4096)
  list(client.iter_chat_full(system='s',user='u',thinking=thinking,reasoning_effort=effort,max_tokens=4096))
  posted=[r[2] for r in http['requests'] if r[0]=='POST'];assert len(posted)==2
  for body in posted:
   fields={k:body[k] for k in ['thinking','reasoning_effort','chat_template_kwargs'] if k in body}
   assert fields==expected and body['max_tokens']==4096
  assert target.provider==provider


def test_explicit_llama_cpp_allows_keyless_server_and_normalizes_target_path():
 target=runtime.LLMTarget.from_settings(dict(provider='llama_cpp',llm_model='server-model',llm_base_url='http://fixture:9999/v1/chat/completions',llm_api_key=''))
 assert not target.reason and target.base_url=='http://fixture:9999/v1' and target.model=='server-model'
 client,reason=target.build_client();assert not reason and client._runtime_provider=='llama_cpp'
 assert runtime.LLMTarget.from_settings(dict(provider='llama_cpp',llm_model='m')).reason=='未配置 Base URL'


@pytest.mark.parametrize('provider,control',[('llama_cpp',{'chat_template_kwargs':{'enable_thinking':False}}),('ollama',{'reasoning_effort':'none'})])
def test_explicit_connection_probe_disables_reasoning_on_known_servers(provider,control):
 with service() as http:
  r=asyncio.run(llm.LLMStatus.probe_chat_path(provider,http['base'],'','cloud-model'))
  assert r['status']=='ok'
  sent=next(x[2] for x in http['requests'] if x[0]=='POST')
  assert all(sent[k]==v for k,v in control.items())
