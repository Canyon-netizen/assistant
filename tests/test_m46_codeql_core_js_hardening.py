"""#46：验证权限、命令参数、指纹和前端不可信输入边界。"""
import hashlib
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
from unittest.mock import Mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_codeql_config():
    config = yaml.safe_load((ROOT / '.github/codeql/codeql-config.yml').read_text())
    assert config['name'] == 'Nexus CodeQL Config'
    assert {'tests', '**/tests', 'app/frontend/tests', 'benchmarks/results'} <= set(config['paths-ignore'])
    workflow = yaml.safe_load((ROOT / '.github/workflows/codeql.yml').read_text())
    init = next(s for s in workflow['jobs']['analyze']['steps'] if s.get('uses') == 'github/codeql-action/init@v4')
    assert init['with']['config-file'] == './.github/codeql/codeql-config.yml'
    assert init['with']['queries'] == 'security-extended'


@pytest.mark.parametrize('pid', [True, False, '123', '1 & whoami', None, 0, -1, 2**31, 1.5])
def test_windows_pid_rejects_untrusted_values(monkeypatch, pid):
    from core import quota_command_center as q
    run = Mock()
    monkeypatch.setattr(q.subprocess, 'run', run)
    monkeypatch.delattr(q.ctypes, 'WinDLL', raising=False)
    assert q._terminate_windows_pid(pid) is False
    run.assert_not_called()


@pytest.mark.parametrize('pid', [1, 2**31 - 1])
def test_windows_pid_uses_decimal_argv(monkeypatch, pid):
    from core import quota_command_center as q
    monkeypatch.delattr(q.ctypes, 'WinDLL', raising=False)
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(q.subprocess, 'run', run)
    assert q._terminate_windows_pid(pid)
    assert run.call_args.args[0] == ['taskkill', '/PID', str(pid), '/T', '/F']
    assert run.call_args.kwargs['shell'] is False


@pytest.mark.parametrize('existing', [False, True])
def test_private_prompt_preserves_content_and_permissions(tmp_path, existing):
    from core.cli_agents import _write_private_text
    path = tmp_path / 'system_prompt.md'
    if existing:
        path.write_text('old prompt')
        path.chmod(0o644)
    text = '科研系统提示词\n用户提供的 token=secret\n'
    _write_private_text(path, text)
    assert path.read_text() == text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_status_fingerprint_is_keyed_and_configuration_sensitive(monkeypatch):
    from app.backend import llm
    args = ('https://example/v1', 'secret', 'http://localhost:11434', 'openai')
    raw = '\0'.join(args).encode()
    first = llm._status_fingerprint(*args)
    assert first == llm._status_fingerprint(*args)
    assert first == hashlib.pbkdf2_hmac('sha256', raw, llm._STATUS_FINGERPRINT_KEY, 100_000).hex()
    assert first != hashlib.sha256(raw).hexdigest()
    for i in range(4):
        changed = list(args)
        changed[i] += 'changed'
        assert llm._status_fingerprint(*changed) != first
    monkeypatch.setattr(llm, '_STATUS_FINGERPRINT_KEY', b'x' * 32)
    assert llm._status_fingerprint(*args) != first


def test_variant_sha256_bucket():
    from app.backend.intelligence.intelligence import ABFramework
    framework = ABFramework()
    framework.create_experiment('exp', ['a', 'b'], [0.5, 0.5])
    for i in range(100):
        user = f'user-{i}'
        bucket = int(hashlib.sha256(f'{user}:exp'.encode()).hexdigest(), 16) % 10000
        assert framework.assign_variant(user, 'exp') == ('a' if bucket < 5000 else 'b')


@pytest.mark.parametrize(('url', 'expected'), [
    ('https://aclanthology.org/1', 'aclanthology'),
    ('ACLANTHOLOGY.ORG/1', 'aclanthology'),
    ('https://sub.aclanthology.org', 'aclanthology'),
    ('https://proceedings.mlr.press/v1', 'mlr'),
    ('mlr.press/v1', 'mlr'),
    ('https://openaccess.thecvf.com/a', 'cvf'),
    ('https://cvf.com/a', 'cvf'),
    ('https://evilmlr.press/a', 'unknown'),
    ('https://mlr.press.evil.org', 'unknown'),
    ('https://evil.org/aclanthology.org', 'unknown'),
    ('https://aclanthology.org@evil.org', 'unknown'),
    ('https://evilthecvf.com', 'unknown'),
    ('https://[bad', 'unknown'),
])
def test_sources_matches_hostname_only(url, expected):
    from scripts.probes.probe_abstract_sources import _sources
    with sqlite3.connect(':memory:') as conn:
        conn.execute('CREATE TABLE papers (url TEXT, source TEXT)')
        conn.execute('INSERT INTO papers VALUES (?, ?)', (url, 'official_proceedings'))
        assert _sources(conn) == [(expected, url.rstrip('/'))]


def test_frontend_untrusted_dom_values():
    if not shutil.which('node'):
        pytest.skip('node unavailable')
    # 从生产文件提取函数并执行；攻击输入必须作为文本保留。
    code = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const assembler = fs.readFileSync('app/frontend/js/assembler.js', 'utf8');
const srcFn = assembler.slice(assembler.indexOf('  function srcPresent('), assembler.indexOf('  var COMPONENTS'));
const hostile = 'x"] script[src="evil\\';
const ctx = {loadedSrc: {}, document: {querySelectorAll(selector) {
  assert.equal(selector, 'script[src]'); return [{getAttribute: () => hostile}];
}}};
vm.createContext(ctx); vm.runInContext(srcFn, ctx);
assert.equal(ctx.srcPresent(hostile), true);
assert.equal(ctx.srcPresent('other'), false);
const client = fs.readFileSync('app/frontend/js/proactive-client.js', 'utf8');
const render = client.slice(client.indexOf('  function _renderPaperHistory()'), client.indexOf('  function selectPaperScan('));
const host = {};
const escapeHtml = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const c = {el: () => host, _activeTab: 'papers', _paperHistory: [{id: '"><svg/onload=alert(1)>', paper_count: '<img src=x onerror=alert(1)>', state: 'ok', result_status: 'ok'}],
_selectedHistoryJob: null, _selectedPaperScan: '"/<>', escapeHtml, _formatTime: () => '', SCAN_STATES: {ok: 'ok'}, _historyPending: false, _historyCursor: null, _historyMessage: '', API: {scans: '/scans'}};
vm.createContext(c); vm.runInContext(render, c); c._renderPaperHistory();
assert.ok(!host.innerHTML.includes('<svg'));
assert.ok(!host.innerHTML.includes('<img'));
assert.ok(host.innerHTML.includes('&quot;&gt;&lt;svg'));
assert.ok(host.innerHTML.includes('/scans/%22%2F%3C%3E/result'));
c._paperHistory = [{id: 123, paper_count: 0, state: 'ok'}]; c._renderPaperHistory();
assert.ok(host.innerHTML.includes('value="123"'));
assert.ok(client.includes('/^[0-9a-f]{32}$/'));
'''
    result = subprocess.run(['node', '-e', code], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_background_plist_is_private(tmp_path, monkeypatch):
    import plistlib
    from core import background_service as service
    monkeypatch.setattr(service, 'log_path', lambda: tmp_path / 'logs' / 'service.log')
    monkeypatch.setattr(service, 'build_launchagent_plist', lambda: {'Label': 'test'})
    path = tmp_path / 'agent.plist'
    service._write_plist(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert plistlib.loads(path.read_bytes()) == {'Label': 'test'}
