"""共享笔记接口只读临时状态库，历史版本和坏 JSON 都有明确结果。"""
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.paper_notes_api import register_paper_notes_routes
from mcp_server.state import add_note, connect_state


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    app = FastAPI()
    register_paper_notes_routes(app)
    with TestClient(app) as client:
        yield client, tmp_path


def test_latest_per_kind_counts_and_prefix_normalization(setup):
    client, root = setup
    path = root / 'assistant_state.db'
    with closing(connect_state(path)) as conn:
        add_note(conn, 'p', 'four-part', '{"tldr":"旧版"}', created_at='2026-11-27')
        add_note(conn, 'p', 'four-part', '{"tldr":"新版"}', {'version': 'four-part@v2'}, '2026-11-26')
        add_note(conn, 'p', 'deep-dive', '# 旧精读')
        add_note(conn, 'p', 'deep-dive', '# 中间精读')
        add_note(conn, 'p', 'deep-dive', '# 最新精读', {'run_id': 'r'}, '2026-11-25')
        add_note(conn, 'other', 'four-part', '{}')
    before = path.read_bytes()
    response = client.get('/api/paper-notes/arxiv:p')
    assert response.status_code == 200
    result = response.json()
    assert result['status'] == 'ok' and result['paper_id'] == 'p'
    deep, four = result['notes']
    assert deep == {'kind': 'deep-dive', 'content': '# 最新精读', 'provenance': {'run_id': 'r'},
                    'created_at': '2026-11-25', 'older_versions': 2}
    assert four == {'kind': 'four-part', 'content': '{"tldr":"新版"}',
                    'content_json': {'tldr': '新版'}, 'provenance': {'version': 'four-part@v2'},
                    'created_at': '2026-11-26', 'older_versions': 1}
    assert client.get('/api/paper-notes/p').json() == result
    assert path.read_bytes() == before
    assert client.get('/api/paper-notes/missing').json()['notes'] == []


def test_bad_four_part_json_preserves_original(setup):
    client, root = setup
    with closing(connect_state(root / 'assistant_state.db')) as conn:
        add_note(conn, 'p', 'four-part', '坏 JSON 原文')
    result = client.get('/api/paper-notes/p').json()
    assert result['status'] == 'ok'
    note, = result['notes']
    assert note['content'] == '坏 JSON 原文' and note['content_json'] is None
    assert note['older_versions'] == 0


@pytest.mark.parametrize('corrupt', [False, True])
def test_missing_or_corrupt_state_is_unavailable_without_creation(setup, corrupt):
    client, root = setup
    path = root / 'assistant_state.db'
    if corrupt:
        path.write_bytes(b'not sqlite')
    response = client.get('/api/paper-notes/arxiv:p')
    assert response.status_code == 200
    result = response.json()
    assert result['status'] == 'unavailable' and result['notes'] == [] and result['reason']
    assert path.exists() is corrupt
    if corrupt:
        assert path.read_bytes() == b'not sqlite'


def test_paper_id_with_slash_uses_path_route(setup):
    client, root = setup
    with closing(connect_state(root / 'assistant_state.db')) as conn:
        add_note(conn, 'hep-th/9901001v2', 'deep-dive', '# 旧编号精读')
    response = client.get('/api/paper-notes/arxiv:hep-th/9901001v2')
    assert response.status_code == 200
    assert response.json()['paper_id'] == 'hep-th/9901001v2'
    assert response.json()['notes'][0]['content'] == '# 旧编号精读'


def test_absent_parent_is_not_created(setup, monkeypatch):
    client, root = setup
    path = root / 'absent'
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(path))
    assert client.get('/api/paper-notes/p').json()['status'] == 'unavailable'
    assert not path.exists()
