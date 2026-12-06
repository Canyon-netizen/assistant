"""安装器与 GPU 子进程边界回归；所有远端调用均替换为假进程。"""
import asyncio
import io
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import installer as api, gpu_cluster_api as gpu
from app.installer import ollama


@pytest.fixture
def client():
    app = FastAPI()
    api.register_installer_routes(app)
    api.register_throughput_routes(app)
    api.register_embed_probe_routes(app)
    return TestClient(app)


@pytest.mark.parametrize('name', ['-rf', '--help', 'a b', 'a;rm', 'a\nb', '../x', '', 'x'*201])
def test_bad_names(client, monkeypatch, name):
    run = Mock(side_effect=AssertionError('不得启动进程'))
    monkeypatch.setattr(subprocess, 'run', run)
    with pytest.raises(ValueError, match='model 名称不合法'):
        ollama.validate_model_name(name)
    assert api.remove_model(name) == {'ok': False, 'output': 'model 名称不合法'}
    assert client.post('/api/llm/pull', json={'model': name}).json()['error'] == 'model 名称不合法'
    assert client.post('/api/llm/benchmark', json={'model': name}).json()['error'] == 'model 名称不合法'
    events = []
    assert not ollama.pull_model(name, on_progress=events.append)
    assert events[-1].status == 'error'
    assert client.delete('/api/llm/models/-rf').json()['error'] == 'model 名称不合法'
    run.assert_not_called()


@pytest.mark.parametrize('name', ['qwen3:8b', 'hf.co/org/model:Q4_K_M'])
def test_good_names(monkeypatch, name):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout='ok', stderr=''))
    monkeypatch.setattr(subprocess, 'run', run)
    monkeypatch.setattr(api, '_ollama_exe', lambda: 'ollama')
    assert ollama.validate_model_name(' '+name+' ') == name
    assert api.remove_model(name)['ok']
    assert run.call_args.args[0][-1] == name


def test_local_models_read_disk_without_starting_ollama(client, monkeypatch, tmp_path):
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path))
    unexpected = Mock(side_effect=AssertionError("只读磁盘清单"))
    monkeypatch.setattr(subprocess, "run", unexpected)
    monkeypatch.setattr(subprocess, "check_output", unexpected)
    monkeypatch.setattr(api, "list_models", unexpected)
    assert client.get("/api/llm/models/local").json() == {"models": []}

    manifests = tmp_path / "manifests"
    for name in (
        "registry.ollama.ai/library/qwen3/8b",
        "registry.ollama.ai/thirdparty/research/latest",
        "registry.example/dev/sandbox/staging",
        "registry.ollama.ai/library/qwen3/.temporary",
    ):
        record = manifests / name
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text("{}", encoding="utf-8")

    response = client.get("/api/llm/models/local")
    assert response.status_code == 200
    assert response.json() == {"models": ["qwen3:8b", "registry.example/dev/sandbox:staging", "thirdparty/research:latest"]}
    unexpected.assert_not_called()


def fake_process():
    p = Mock()
    p.poll.return_value = None
    p.stdout = io.StringIO('')
    p.stderr = io.StringIO('')
    p.returncode = 0
    p.__enter__ = Mock(return_value=p)
    p.__exit__ = Mock(return_value=False)
    return p


def test_cancel_and_late_attach(monkeypatch):
    task = api.PullTask('qwen3:8b')
    p = fake_process()
    task.attach_process(p)
    assert task.cancel() and task.should_cancel()
    p.terminate.assert_called_once()
    p.wait.assert_called()
    late = fake_process()
    task.attach_process(late)
    late.wait.assert_called()
    api._run_pull(task)
    assert task.status == 'cancelled'


def test_progress_after_cancel_and_legacy_signature(monkeypatch):
    task = api.PullTask('qwen3:8b')
    def pull(model, on_progress):
        task.cancel()
        on_progress(ollama.PullProgress(model=model, status='success', percent=100))
        return True
    monkeypatch.setattr(ollama, 'pull_model', pull)
    api._run_pull(task)
    assert task.status == 'cancelled' and task.percent == 0


def test_pull_attaches_and_reaps(monkeypatch):
    p = fake_process()
    monkeypatch.setattr(ollama, 'find_ollama_exe', lambda: 'ollama')
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: p)
    attached = []
    assert not ollama.pull_model('qwen3:8b', on_process=attached.append, should_cancel=lambda: True)
    assert attached == [p, None]
    p.terminate.assert_called_once()
    p.wait.assert_called()
    assert p.stdout.closed


def test_install_concurrency(monkeypatch):
    monkeypatch.setattr(api, '_install_registry', api.TaskRegistry())
    start = Mock()
    # 保留线程池本身的真实 Thread，仅替换安装入口创建的线程。
    original = threading.Thread
    def thread(*a, **kw):
        return SimpleNamespace(start=start) if kw.get('target') is api._run_install else original(*a, **kw)
    monkeypatch.setattr(threading, 'Thread', thread)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: api.start_install(), range(20)))
    assert sum(r['ok'] for r in results) == 1
    start.assert_called_once()


def test_thread_start_failure(monkeypatch):
    monkeypatch.setattr(api, '_install_registry', api.TaskRegistry())
    monkeypatch.setattr(threading.Thread, 'start', Mock(side_effect=RuntimeError('线程失败')))
    assert not api.start_install()['ok']
    assert api.start_pull('qwen3:8b').status == 'error'


def test_routes_offload(client, monkeypatch):
    calls = []
    async def offload(fn, *args):
        calls.append(fn)
        return fn(*args)
    monkeypatch.setattr(asyncio, 'to_thread', offload)
    status = Mock(return_value=SimpleNamespace(installed=False, running=False, version=None,
                  models=[], error=None, install_hint=''))
    monkeypatch.setattr(ollama, 'check_status', status)
    # check_status 在注册时绑定，重新注册以观察调用。
    app = FastAPI()
    api.register_installer_routes(app)
    monkeypatch.setattr(api, 'list_models', Mock(return_value=[]))
    monkeypatch.setattr(api, 'remove_model', Mock(return_value={'ok': True, 'output': ''}))
    with TestClient(app) as c:
        for path in ['/api/llm/ollama/status', '/api/llm/models']:
            assert c.get(path).status_code == 200
        assert c.delete('/api/llm/models/qwen3:8b').status_code == 200
    assert calls == [status, api.list_models, api.remove_model]


@pytest.mark.parametrize('method,path', [('post', '/api/llm/ollama/install'),
    ('post', '/api/llm/ollama/install/x/cancel'), ('post', '/api/llm/pull'),
    ('post', '/api/llm/pulls/x/cancel'), ('post', '/api/llm/pulls/x/resume'),
    ('delete', '/api/llm/models/qwen3:8b'), ('post', '/api/llm/benchmark')])
def test_cross_origin(client, method, path):
    assert client.request(method, path, json={}, headers={'Origin': 'https://evil.test'}).status_code == 403


@pytest.mark.parametrize('kwargs', [{'base': 'file:///etc/passwd'}, {'base': 'http://'},
    {'timeout': 0}, {'timeout': 601}, {'timeout': True}])
def test_probe_boundary(monkeypatch, kwargs):
    monkeypatch.setattr(api, 'detect_backend', Mock(side_effect=AssertionError('禁止 I/O')))
    for fn in [api.probe_throughput, api.probe_embed_backend]:
        result = fn(**kwargs)
        assert result['state'] == 'other' and result['error']


@pytest.mark.parametrize('n', [0, 2049, True, 1.2])
def test_predict_boundary(n):
    assert api.probe_throughput(num_predict=n)['state'] == 'other'


@pytest.mark.parametrize('windows', [True, False])
@pytest.mark.parametrize('cancel', [True, False])
def test_ssh_cleanup(monkeypatch, windows, cancel):
    p = fake_process()
    event = threading.Event()
    def communicate(**kw):
        if cancel:
            event.set()
        raise subprocess.TimeoutExpired(['fake'], 0.1)
    p.communicate.side_effect = communicate
    p.wait.side_effect = [subprocess.TimeoutExpired(['fake'], .3), None]
    popen = Mock(return_value=p)
    monkeypatch.setattr(gpu.subprocess, 'Popen', popen)
    # 不修改全局 os.name，隔离模拟平台与进程组调用。
    killpg = Mock()
    monkeypatch.setattr(gpu, 'os', SimpleNamespace(name='nt' if windows else 'posix', **({} if windows else {'killpg': killpg})))
    with pytest.raises(gpu._ProbeCancelled if cancel else subprocess.TimeoutExpired):
        gpu._interruptible_ssh(['fake'], timeout=0.01, cancel_event=event)
    assert popen.call_args.kwargs['start_new_session'] is (not windows)
    if windows:
        p.terminate.assert_called_once()
        p.kill.assert_called_once()
    else:
        assert killpg.call_count == 2
    assert p.wait.call_count == 2
    assert p.stdout.closed and p.stderr.closed


@pytest.mark.parametrize('url', ['/api/llm/throughput?base=file:///x',
    '/api/llm/embed/health?base=file:///x', '/api/llm/throughput?num_predict=2049',
    '/api/llm/embed/health?timeout=601'])
def test_probe_routes_reject_limits(client, url):
    result = client.get(url).json()
    assert result['state'] == 'other' and result['error']


def test_pull_timeout_kills_stubborn_process(monkeypatch):
    p = fake_process()
    p.wait.side_effect = [subprocess.TimeoutExpired(['fake'], 5), None]
    monkeypatch.setattr(ollama, 'find_ollama_exe', lambda: 'ollama')
    monkeypatch.setattr(subprocess, 'Popen', Mock(return_value=p))
    events = []
    assert not ollama.pull_model('qwen3:8b', timeout=-1, on_progress=events.append)
    assert events[-1].detail == 'timeout'
    p.kill.assert_called_once()
    assert p.wait.call_count == 2 and p.stdout.closed


def test_process_group_permission_fallback(monkeypatch):
    p = fake_process()
    p.wait.side_effect = [subprocess.TimeoutExpired(['fake'], .3), None]
    monkeypatch.setattr(gpu, 'os', SimpleNamespace(name='posix', killpg=Mock(side_effect=PermissionError)))
    gpu._terminate_process_tree(p)
    p.terminate.assert_called_once()
    p.kill.assert_called_once()
    assert p.wait.call_count == 2 and p.stderr.closed


def test_process_group_still_kills_straggler_after_leader_exits(monkeypatch):
    p = fake_process()
    p.pid = 4242
    p.poll.return_value = 0  # 组长已退出，代理子进程仍可能滞留同进程组
    p.wait.return_value = 0
    killpg = Mock()
    monkeypatch.setattr(gpu, 'os', SimpleNamespace(name='posix', killpg=killpg))
    gpu._terminate_process_tree(p)
    assert [call.args for call in killpg.call_args_list] == [
        (4242, gpu.signal.SIGTERM),
        (4242, gpu.signal.SIGKILL),
    ]
    assert p.stdout.closed and p.stderr.closed
