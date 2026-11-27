"""真实 SDK 包装入口与安装流程衔接；权重替身只检验文件位置，不验证模型。"""
from pathlib import Path
from types import SimpleNamespace
import pytest
from app.backend import modelscope_api as api
from app.installer import modelscope as ms


@pytest.fixture
def installation(tmp_path, monkeypatch):
    sdk = pytest.importorskip('modelscope.hub.snapshot_download')
    sdk_api = pytest.importorskip('modelscope.hub.api')
    root = tmp_path / 'app-data'
    monkeypatch.setattr(api, 'data_root', lambda: root)
    monkeypatch.setattr(ms, '_check_dependency', lambda: 'sdk')
    monkeypatch.setattr(sdk_api, 'HubApi', lambda: object())
    monkeypatch.setattr(sdk, 'find_reusable_legacy_repo_dir', lambda *a, **kw: None)
    state = {'mode': 'ok', 'commands': [], 'downloaded': None, 'task': None}
    def transfer(*, model_id=None, cache_dir=None, local_dir=None, **kw):
        # 仅替换网络/文件传输，保留已安装 SDK 的实际参数包装与冷缓存语义。
        if state['mode'] == 'download_error': raise OSError('offline download')
        dest = Path(local_dir) if local_dir else Path(cache_dir) / 'models--Test--Model' / 'snapshots' / 'revision'
        dest.mkdir(parents=True, exist_ok=True)
        (dest / 'weights.gguf').write_bytes(b'GGUF-installation-fixture-only')
        state['downloaded'] = dest
        if state['mode'] == 'cancel': state['task'].cancel()
        return str(dest)
    monkeypatch.setattr(sdk, '_compat_snapshot_download', transfer)
    original_which = ms.shutil.which
    monkeypatch.setattr(ms.shutil, 'which', lambda name: '/fixture/ollama' if name == 'ollama' else original_which(name))
    def create(cmd, **kw):
        assert cmd[:2] == ['/fixture/ollama', 'create']
        modelfile = Path(cmd[cmd.index('-f') + 1])
        source = next(line[5:] for line in modelfile.read_text().splitlines() if line.startswith('FROM '))
        assert Path(source).read_bytes() == b'GGUF-installation-fixture-only'
        state['commands'].append(cmd)
        return SimpleNamespace(returncode=1 if state['mode'] == 'create_error' else 0, stderr='creation unavailable')
    monkeypatch.setattr(ms.subprocess, 'run', create)
    return root, state


@pytest.mark.parametrize("seed_old", [False, True])
def test_cold_sdk_download_is_imported_from_actual_install_destination(installation, seed_old):
    root, state = installation
    task = state['task'] = api.InstallTask('Test/Model', 'test-model:fixture')
    target = root / api.MODELS_DIRNAME / 'Test__Model'
    if seed_old:
        target.mkdir(parents=True)
        (target / 'weights.gguf').write_bytes(b'GGUF-stale-file-must-not-rescue-download')
    api._run_install(task)
    assert task.status == 'success', task.error
    target = root / api.MODELS_DIRNAME / 'Test__Model'
    assert state['downloaded'] == target
    assert (target / 'weights.gguf').is_file()
    assert len(state['commands']) == 1 and state['commands'][0][2] == task.tag
    assert task.finished_at is not None and task.percent == 100


@pytest.mark.parametrize('mode', ['download_error', 'create_error', 'cancel'])
def test_unsuccessful_or_cancelled_install_never_claims_model_ready(installation, mode):
    root, state = installation
    task = state['task'] = api.InstallTask('Test/Model', 'test-model:fixture')
    target = root / api.MODELS_DIRNAME / 'Test__Model';target.mkdir(parents=True)
    (target / 'weights.gguf').write_bytes(b'GGUF-stale-file-must-not-rescue-download')
    state['mode'] = mode
    api._run_install(task)
    if mode == 'cancel':
        assert task.status == 'cancelled' and state['commands'] == []
    elif mode == 'download_error':
        assert task.status == 'error' and task.stage == 'download' and state['commands'] == []
    else:
        assert task.status == 'error' and task.stage == 'convert'
        assert len(state['commands']) == 1
        assert '已下载' in task.error
    assert not any('安装完成' in line for line in task.log)
