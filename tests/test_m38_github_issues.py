"""Issue 子系统的离线契约测试，所有外部通道默认封闭。"""
import io
import json
import subprocess
import urllib.error
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core import github_issues as gh
from app.backend.github_issues_api import register_github_issues_routes


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    for key in ('RA_GITHUB_ISSUE_TOKEN', 'GITHUB_TOKEN', 'GH_TOKEN', 'RA_GITHUB_ISSUE_REPO'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(gh.shutil, 'which', lambda _: None)
    def forbidden(*args, **kwargs):
        raise AssertionError('测试禁止外部调用')
    monkeypatch.setattr(gh.urllib.request, 'urlopen', forbidden)
    monkeypatch.setattr(gh.subprocess, 'run', forbidden)
    monkeypatch.setattr(gh, '_ROOT', tmp_path)


def test_redaction():
    values = [
        'gho_abc', 'ghp_abc', 'ghu_abc', 'ghs_abc', 'github_pat_abc', 'sk-abcdefgh',
        'Bearer abc.def', 'api_key=abc', 'app_secret:abc', 'password=abc',
        '{"api_key": "abc", "app_secret": "abc123"}', "{'token': 'abc', 'bot_token': 'abc'}",
        '-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----',
        '-----BEGIN PRIVATE KEY-----abc-----END PRIVATE KEY-----',
        '-----BEGIN OPENSSH PRIVATE KEY-----\nabc',
    ]
    for value in values:
        assert 'abc' not in gh.redact_sensitive_text(value), value
    assert '"api_key": "[REDACTED]"' in gh.redact_sensitive_text('{"api_key": "abc"}')
    assert gh.redact_sensitive_text('/Users/alice/a /home/bob/b C:\\Users\\charlie\\c') == '~/a ~/b ~\\c'


@pytest.mark.parametrize('url', ['https://github.com/foo/bar.git', 'git@github.com:foo/bar.git'])
def test_repo(tmp_path, monkeypatch, url):
    assert gh.resolve_target_repo() == gh.DEFAULT_GITHUB_REPO
    (tmp_path / '.git').mkdir()
    (tmp_path / '.git/config').write_text(f'[remote "origin"]\n url = {url}\n')
    assert gh.resolve_target_repo() == 'foo/bar'
    (tmp_path / 'github_issues_config.json').write_text('{"repo":"config/repo"}')
    assert gh.resolve_target_repo() == 'config/repo'
    monkeypatch.setenv('RA_GITHUB_ISSUE_REPO', 'env/repo')
    assert gh.resolve_target_repo() == 'env/repo'
    monkeypatch.setenv('RA_GITHUB_ISSUE_REPO', '../invalid/path')
    assert gh.resolve_target_repo() == 'config/repo'


def submit(**kwargs):
    return gh.submit_github_issue('测试标题', '问题描述内容', **kwargs)


def test_api_retry(monkeypatch):
    monkeypatch.setenv('GH_TOKEN', 'private-value')
    calls = []
    def urlopen(request, timeout):
        calls.append(json.loads(request.data))
        assert timeout == 15
        assert request.get_header('Authorization') == 'Bearer private-value'
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 422, 'labels missing', {}, None)
        return io.BytesIO(b'{"html_url":"https://github.com/foo/bar/issues/12","number":12}')
    monkeypatch.setattr(gh.urllib.request, 'urlopen', urlopen)
    result = submit()
    assert result['status'] == 'created' and result['issue_number'] == 12
    assert 'labels' in calls[0] and 'labels' not in calls[1]
    assert 'private-value' not in json.dumps(result)


def test_gh_retry(monkeypatch):
    monkeypatch.setattr(gh.shutil, 'which', lambda _: '/bin/gh')
    calls = []
    def run(args, **kwargs):
        if args[1] == 'auth':
            assert kwargs['timeout'] == 5
            return subprocess.CompletedProcess(args, 0)
        calls.append(args)
        assert kwargs['input'].startswith('## 问题描述') and kwargs['timeout'] == 20
        return subprocess.CompletedProcess(args, 1 if '--label' in args else 0, stdout='https://github.com/foo/bar/issues/9\n')
    monkeypatch.setattr(gh.subprocess, 'run', run)
    result = submit()
    assert result['mode'] == 'gh_cli' and result['issue_number'] == 9
    assert '--label' in calls[0] and '--label' not in calls[1]


def test_fallback_history(tmp_path):
    for _ in range(52):
        result = gh.submit_github_issue('草稿标题', '长描述内容' * 1000)
    assert result['status'] == 'fallback'
    from urllib.parse import urlparse, parse_qs
    body = parse_qs(urlparse(result['fallback_url']).query)['body'][0]
    assert len(body) <= 1800 and '完整内容见本机' in body
    assert len(gh.list_issue_history(limit=100)) == 50
    records = json.loads((tmp_path / 'github_issues_history.json').read_text())
    assert len(records) == 50 and len(records[0]['body']) > 1800


def test_dry_run(tmp_path, monkeypatch):
    monkeypatch.setenv('GH_TOKEN', 'private-value')
    result = submit(dry_run=True, extra_context='api_key=abc')
    assert result['status'] == 'dry_run' and result['title'].startswith('[Bug]')
    assert not list(tmp_path.iterdir()) and 'abc' not in result['body']


@pytest.mark.parametrize('kwargs', [{'title':'x'}, {'description':'x'}, {'category':'invalid'}])
def test_validation(kwargs):
    with pytest.raises(ValueError):
        gh.submit_github_issue(**{'title':'标题', 'description':'问题描述', **kwargs})


def test_routes():
    app = FastAPI()
    register_github_issues_routes(app)
    client = TestClient(app)
    status = client.get('/api/github-issues/status')
    assert status.status_code == 200 and status.json()['mode'] == 'web_fallback'
    assert status.headers['cache-control'] == 'no-store'
    payload = {'title':'问题标题', 'description':'问题描述'}
    result = client.post('/api/github-issues', json=payload)
    assert result.json()['status'] == 'fallback' and result.headers['cache-control'] == 'no-store'
    for bad in ({**payload, 'include_diagnostics':'true'}, {**payload,'title':12}, {**payload,'category':'other'}, {**payload,'title':'x'}):
        assert client.post('/api/github-issues', json=bad).status_code == 422
    for headers in ({'Origin':'https://evil.example'}, {'Sec-Fetch-Site':'cross-site'}, {'Sec-Fetch-Site':'same-site'}):
        assert client.get('/api/github-issues/status', headers=headers).status_code == 403
        assert client.post('/api/github-issues', json=payload, headers=headers).status_code == 403


def test_failure_fallback_is_sanitized(monkeypatch):
    monkeypatch.setenv('GH_TOKEN', 'ghp_secret123')
    monkeypatch.setattr(gh.shutil, 'which', lambda _: '/bin/gh')
    def fail(*args, **kwargs):
        raise OSError('ghp_secret123 /Users/private/key')
    monkeypatch.setattr(gh.urllib.request, 'urlopen', fail)
    monkeypatch.setattr(gh.subprocess, 'run', fail)
    result = submit()
    assert result['status'] == 'fallback'
    assert 'secret123' not in json.dumps(result) and '/Users/private' not in json.dumps(result)


def test_error_headers_and_disk_failure(monkeypatch):
    app = FastAPI()
    register_github_issues_routes(app)
    client = TestClient(app)
    for response in (client.post('/api/github-issues', json={'title':False}), client.get('/api/github-issues/status', headers={'Origin':'https://evil.example'})):
        assert response.headers['cache-control'] == 'no-store'
    def fail(*args):
        raise OSError('secret disk path')
    monkeypatch.setattr(gh, 'atomic_json_write', fail)
    result = client.post('/api/github-issues', json={'title':'标题', 'description':'问题描述'})
    assert result.status_code == 503 and 'secret disk path' not in result.text
    assert result.headers['cache-control'] == 'no-store'


def test_reviewed_submission_is_redacted_and_idempotent(monkeypatch):
    app = FastAPI()
    register_github_issues_routes(app)
    client = TestClient(app)
    monkeypatch.setenv('GH_TOKEN', 'fixture-token')
    sent = []

    def deliver(repo, title, body, labels, token):
        sent.append((repo, title, body, labels))
        return 'https://github.com/example/repo/issues/11', 11

    monkeypatch.setattr(gh, '_submit_via_api', deliver)
    payload = {'title': 'Nexus panel issue', 'description': 'token=private-value /Users/private/work'}
    preview = client.post('/api/github-issues/preview', json=payload)
    assert preview.status_code == 200
    assert preview.headers['cache-control'] == 'no-store'
    review = preview.json()
    assert 'private-value' not in review['body'] and '/Users/private' not in review['body']
    assert 'diagnostics' not in review['body'] and '环境诊断信息' not in review['body']
    assert sent == [] and gh.list_issue_history() == []

    confirmation = {'review_id': review['review_id']}
    assert client.post('/api/github-issues/confirm', json={**confirmation, 'body': 'changed'}).status_code == 422
    assert client.post('/api/github-issues/confirm', json=confirmation, headers={'Origin': 'https://evil.example'}).status_code == 403
    result = client.post('/api/github-issues/confirm', json=confirmation)
    assert result.status_code == 200 and result.json()['status'] == 'created'
    assert client.post('/api/github-issues/confirm', json=confirmation).json() == result.json()
    assert sent == [(review['repo'], review['title'], review['body'], ['bug'])]
    assert len(gh.list_issue_history()) == 1


def test_review_expires_without_delivery(monkeypatch):
    from app.backend import github_issues_api

    app = FastAPI()
    register_github_issues_routes(app)
    client = TestClient(app)
    clock = [1000]
    monkeypatch.setattr(github_issues_api, 'monotonic', lambda: clock[0])
    preview = client.post('/api/github-issues/preview', json={'title': 'Bug', 'description': 'Test expires'})
    clock[0] += 601
    result = client.post('/api/github-issues/confirm', json={'review_id': preview.json()['review_id']})
    assert result.status_code == 409
    assert gh.list_issue_history() == []


def test_uncertain_github_response_stops_automatic_delivery(monkeypatch):
    monkeypatch.setenv('GH_TOKEN', 'fixture-token')
    deliver = Mock(side_effect=urllib.error.HTTPError('https://api.github.com/', 502, 'Unavailable', {}, None))
    monkeypatch.setattr(gh.urllib.request, 'urlopen', deliver)
    monkeypatch.setattr(gh.shutil, 'which', lambda _: '/bin/gh')
    gh_cli = Mock()
    monkeypatch.setattr(gh, '_submit_via_gh_cli', gh_cli)
    result = submit()
    assert result['status'] == 'fallback' and result['submission_uncertain'] is True
    deliver.assert_called_once()
    gh_cli.assert_not_called()
