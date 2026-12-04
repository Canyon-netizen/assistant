"""更新偏好与版本接口的离线回归。"""
import plistlib
import re
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import config as cfg
from app.backend import update


NEXT_VERSION = f"{update.CURRENT_VERSION_STR.split('.')[0]}.{int(update.CURRENT_VERSION_STR.split('.')[1]) + 1}.0"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, 'CONFIG_PATH', tmp_path / 'config.json')
    monkeypatch.setattr(cfg, 'config', cfg.AppConfig())
    monkeypatch.setattr(update, 'UPDATE_CHECK_URL', update.DEFAULT_UPDATE_CHECK_URL)
    remote = Mock(return_value={'version': f'v{NEXT_VERSION}', 'changelog': '更新',
                               'download_url': update.RELEASE_PAGE_URL, 'published_at': '2026-12-04'})
    monkeypatch.setattr(update, '_fetch_latest_remote', remote)
    app = FastAPI()
    cfg.register_config_routes(app)
    update.register_update_routes(app)
    with TestClient(app) as result:
        yield result, remote


def test_version(client):
    with (Path(__file__).resolve().parents[2] / 'packaging/macos/Info.plist').open('rb') as f:
        info = plistlib.load(f)
    ver, build = info['CFBundleShortVersionString'], info['CFBundleVersion']
    assert re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', ver) and build.isdigit()
    assert update._resolve_app_version() == (ver, build)
    data = client[0].get('/api/update/version').json()
    assert data['name'] == 'Nexus' and data['version'] == ver and data['build'] == build
    assert data['auto_check_update'] is True and data['skip_update_version'] == ''
    assert data['release_url'] == update.RELEASE_PAGE_URL and data['check_url_configured'] is True


def test_preferences_disable_and_force(client):
    api, remote = client
    assert api.put('/api/update/preferences', json={'auto_check_update': False}).json()['auto_check_update'] is False
    assert cfg.load_config().general.auto_check_update is False
    assert api.get('/api/update/check').json()['auto_check_disabled'] is True
    remote.assert_not_called()
    assert api.get('/api/update/check?force=1').json()['has_update'] is True
    remote.assert_called_once()
    assert api.put('/api/settings/general/auto_check_update', json={'value': 'true'}).status_code == 200
    assert cfg.load_config().general.auto_check_update is True
    assert api.put('/api/settings/general', json={'auto_check_update': 'false'}).status_code == 200
    assert cfg.load_config().general.auto_check_update is False
    assert api.get('/api/update/version').json()['auto_check_update'] is False
    assert api.post('/api/update/preferences', json={'auto_check_update': True}).json()['auto_check_update'] is True


def test_skip_persists_and_force_overrides(client):
    api, _ = client
    assert api.post('/api/update/skip', json={'version': f' {NEXT_VERSION} '}).json() == {'ok': True, 'skipped': NEXT_VERSION}
    assert cfg.load_config().general.skip_update_version == NEXT_VERSION
    data = api.get('/api/update/check').json()
    assert data['skipped'] is True and data['has_update'] is False and data['latest'] == NEXT_VERSION
    assert 'checked_at' in data
    assert api.get('/api/update/check?force=1').json()['has_update'] is True


@pytest.mark.parametrize('version,expected', [(NEXT_VERSION, True), (update.CURRENT_VERSION_STR, False), (None, False)])
def test_remote_results(client, version, expected):
    api, remote = client
    remote.return_value = {'version': version, 'download_url': 'https://example.org', 'published_at': 'today'} if version else None
    data = api.get('/api/update/check').json()
    assert data['has_update'] is expected
    if version:
        assert data['latest'] == version and data['download_url'] == 'https://example.org'
        assert 'checked_at' in data
    else:
        assert 'error' in data


def test_frozen_version_priority(monkeypatch, tmp_path):
    exe = tmp_path / 'Nexus.app/Contents/MacOS/Nexus'
    exe.parent.mkdir(parents=True)
    (exe.parent.parent / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleShortVersionString': '2.0.0', 'CFBundleVersion': '200'}))
    monkeypatch.setattr(update.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(update.sys, 'executable', str(exe))
    assert update._resolve_app_version() == ('2.0.0', '200')
