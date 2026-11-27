"""方向版本事务、幂等与 HTTP 错误映射。"""
import sqlite3
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import project_directions as directions
from app.backend.research_projects import ProjectStore, ProjectConflict, ProjectStorageError

PID = 'a'*32
URL = '/api/research-projects/'+PID+'/directions'


def body(tag='RL'):
    return {'directions':[dict(tag=tag, description='强化学习', categories=['cs.LG'],
                               lanes=[dict(query_en='reinforcement learning', requirement='理论')], exclude=[])]}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    projects = ProjectStore()
    projects.create(dict(title='课题', objective='目标', request_id=PID))
    app = FastAPI()
    directions.register_direction_routes(app)
    with TestClient(app) as client:
        yield projects, directions.DirectionStore(projects), client


def test_draft_edit_versions_confirmation_and_cancel(setup):
    projects, store, client = setup
    first = store.create_draft(PID, body(), source='user', request_id='b'*32)
    assert first['version'] == 1 and not first['replayed']
    assert projects.get(PID)['revision'] == 1
    edited = store.edit_draft(PID, 1, body('changed'), 1)
    assert edited['body']['directions'][0]['tag'] == 'changed'
    assert projects.get(PID)['revision'] == 1
    confirmed = store.confirm(PID, 1, 1)
    assert confirmed['status'] == 'active' and confirmed['confirmed_at']
    assert projects.get(PID)['revision'] == 2
    store.create_draft(PID, body('second'), source='user', request_id='c'*32)
    conflict = client.post(URL+'/2/confirm', json={'revision':1})
    assert conflict.status_code == 409 and store.get(PID, 1)['status'] == 'active'
    store.confirm(PID, 2, 2)
    assert store.get(PID, 1)['status'] == 'superseded'
    assert store.get(PID, 2)['status'] == 'active' and projects.get(PID)['revision'] == 3
    with pytest.raises(ProjectConflict):
        store.edit_draft(PID, 1, body(), 3)
    with pytest.raises(ProjectConflict):
        store.confirm(PID, 2, 3)
    store.create_draft(PID, body(), source='user', request_id='d'*32)
    assert store.cancel(PID, 3)['status'] == 'cancelled'
    listing = store.list(PID)
    assert listing['active']['version'] == 2 and listing['draft'] is None
    assert [v['version'] for v in listing['versions']] == [3,2,1]


def test_request_receipt_survives_edits_and_fifty_version_limit(setup):
    projects, store, client = setup
    store.create_draft(PID, body(), source='user', request_id='b'*32)
    store.edit_draft(PID, 1, body('edited'), 1)
    replay = store.create_draft(PID, body(), source='user', request_id='b'*32)
    assert replay['replayed'] and replay['version'] == 1
    assert replay['body']['directions'][0]['tag'] == 'edited'
    with pytest.raises(ProjectConflict):
        store.create_draft(PID, body('different'), source='user', request_id='b'*32)
    for i in range(2, 51):
        assert store.create_draft(PID, body(), source='user', request_id=f'{i:032x}')['version'] == i
    with pytest.raises(ValueError, match='50'):
        store.create_draft(PID, body(), source='user', request_id='f'*32)
    assert store.create_draft(PID, body(), source='user', request_id='b'*32)['replayed']


def test_archive_and_database_unique_active_index(setup):
    projects, store, client = setup
    store.create_draft(PID, body(), source='user', request_id='b'*32)
    store.confirm(PID, 1, 1)
    store.create_draft(PID, body(), source='user', request_id='c'*32)
    with pytest.raises(sqlite3.IntegrityError):
        with projects.connection() as conn:
            conn.execute("UPDATE project_directions SET status='active' WHERE version=2")
    projects.update(PID, dict(status='archived', revision=2))
    with pytest.raises(ProjectConflict):
        store.create_draft(PID, body(), source='user', request_id='d'*32)
    assert client.post(URL+'/2/confirm', json={'revision':3}).status_code == 409


def test_routes_and_storage_error_codes(setup, monkeypatch):
    projects, store, client = setup
    invalid_ai = client.post(URL+'/draft', json={'mode':'ai'})
    assert invalid_ai.status_code == 422 and 'text' in invalid_ai.json()['detail']
    assert client.post(URL+'/draft', json={'mode':'manual','request_id':'bad','body':body()}).status_code == 422
    assert client.get(URL+'/1').status_code == 404
    response = client.post(URL+'/draft', json={'mode':'manual','request_id':'b'*32,'body':body()})
    assert response.status_code == 201 and response.json()['status'] == 'ok'
    assert client.patch(URL+'/1', json={'body':body('new'),'revision':1}).status_code == 200
    assert client.get(URL).json()['draft']['body']['directions'][0]['tag'] == 'new'
    assert client.get(URL+'/1').json()['direction']['version'] == 1
    assert client.post(URL+'/1/cancel').status_code == 200
    assert client.post(URL+'/1/confirm', json={'revision':1}).status_code == 409
    monkeypatch.setattr(directions.DirectionStore, 'list', Mock(side_effect=ProjectStorageError('损坏')))
    assert client.get(URL).status_code == 503
