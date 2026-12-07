"""反馈 HTTP 接口只用隔离状态库与课题库，不需要 papers.db。"""
import sqlite3
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import paper_feedback as feedback
from app.backend.research_projects import ProjectStore

PID = 'a' * 32
URL = '/api/paper-feedback'
BASE = dict.fromkeys(('saved', 'read', 'hidden', 'rating'))


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    app = FastAPI()
    feedback.register_paper_feedback_routes(app)
    with TestClient(app) as client:
        yield client, tmp_path


def make_old(path):
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE paper_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('saved','read','hidden','rating')),
            on_value INTEGER, rating INTEGER, ts TEXT NOT NULL, actor TEXT, search_id INTEGER)""")


def test_get_post_normalizes_once_and_preserves_requested_keys_without_papers_db(setup):
    client, root = setup
    assert client.get(URL, params={'ids': 'arxiv:p,p'}).json() == {
        'status': 'ok', 'feedback': {'arxiv:p': BASE, 'p': BASE}}
    response = client.post(URL, json={'paper_id': 'arxiv:p', 'state': 'read'})
    assert response.status_code == 200, response.text
    assert response.json()['user_state']['read']
    result = client.get(URL, params={'ids': 'arxiv:p,p,missing'}).json()['feedback']
    assert result['arxiv:p'] == result['p'] == response.json()['user_state']
    assert result['missing'] == BASE
    response = client.post(URL, json={'paper_id': 'arxiv:arxiv:p', 'state': 'saved'})
    assert response.status_code == 200
    with sqlite3.connect(root / 'assistant_state.db') as conn:
        assert conn.execute('SELECT paper_id,actor,source FROM paper_feedback ORDER BY id').fetchall() == [
            ('p', 'app', 'app'), ('arxiv:p', 'app', 'app')]
    assert not (root / 'papers.db').exists()


def test_new_states_reason_project_and_cancellations(setup):
    client, _ = setup
    ProjectStore().create({'request_id': PID, 'title': '课题', 'objective': '测试'})
    response = client.post(URL, json={'paper_id': 'p', 'state': 'project', 'project_id': PID})
    assert response.status_code == 200 and response.json()['user_state']['projects'] == [PID]
    response = client.post(URL, json={'paper_id': 'p', 'state': 'project', 'project_id': PID, 'on': False})
    assert response.status_code == 200 and response.json()['user_state']['projects'] == []
    response = client.post(URL, json={'paper_id': 'p', 'state': 'not_interested', 'reason': 'too_theoretical'})
    assert response.status_code == 200
    assert response.json()['user_state']['not_interested_reason'] == 'too_theoretical'
    response = client.post(URL, json={'paper_id': 'p', 'state': 'not_interested', 'on': False})
    assert response.status_code == 200 and response.json()['user_state']['not_interested'] is None
    response = client.post(URL, json={'paper_id': 'p', 'state': 'meeting'})
    assert response.status_code == 200 and response.json()['user_state']['meeting']
    response = client.post(URL, json={'paper_id': 'p', 'state': 'rating', 'rating': 5})
    assert response.status_code == 200 and response.json()['user_state']['rating'] == 5


@pytest.mark.parametrize('project_id', [PID, PID.upper()])
def test_project_must_exist_and_missing_project_does_not_write_feedback(setup, project_id):
    client, root = setup
    response = client.post(URL, json={'paper_id': 'p', 'state': 'project', 'project_id': project_id})
    assert response.status_code == 404
    assert not (root / 'assistant_state.db').exists()


@pytest.mark.parametrize('values', [
    {'state': 'bad'}, {'state': 'project'}, {'state': 'project', 'project_id': 'not-id'},
    {'state': 'read', 'reason': 'other'}, {'state': 'not_interested', 'reason': 'bad'},
    {'on': 1}, {'rating': True, 'state': 'rating'}, {'paper_id': 'arxiv:'},
    {'paper_id': ''}, {'paper_id': ' p'}, {'paper_id': 1}, {'extra': 'unknown'},
])
def test_invalid_post_has_no_feedback_write(setup, values):
    client, root = setup
    response = client.post(URL, json={'paper_id': 'p', 'state': 'read', **values})
    assert response.status_code == 422
    assert not (root / 'assistant_state.db').exists()


@pytest.mark.parametrize('ids', ['', 'arxiv:', ',p', ','.join(str(n) for n in range(101))])
def test_invalid_ids_and_limit(setup, ids):
    client, root = setup
    assert client.get(URL, params={'ids': ids}).status_code == 422
    assert not (root / 'assistant_state.db').exists()


def test_get_limit_100(setup):
    client, _ = setup
    response = client.get(URL, params={'ids': ','.join(str(n) for n in range(100))})
    assert response.status_code == 200 and len(response.json()['feedback']) == 100


def test_old_schema_get_stays_four_keys_and_post_instructs_migration(setup):
    client, root = setup
    make_old(root / 'assistant_state.db')
    assert client.get(URL, params={'ids': 'p'}).json()['feedback']['p'] == BASE
    for state in ('not_interested', 'meeting', 'saved'):
        response = client.post(URL, json={'paper_id': 'p', 'state': state})
        # 新接口始终写 source='app'，旧结构连旧状态也须先迁移；兼容阅读接口仍能写 read。
        assert response.status_code == 409
        assert 'python -m scripts.ops.migrate_feedback --apply' in response.json()['detail']
    with sqlite3.connect(root / 'assistant_state.db') as conn:
        assert conn.execute('SELECT count(*) FROM paper_feedback').fetchone()[0] == 0


@pytest.mark.parametrize('damage', ['corrupt', 'directory', 'unopenable'])
def test_database_failure_is_503_not_empty_success(setup, monkeypatch, damage):
    client, root = setup
    if damage == 'corrupt':
        (root / 'assistant_state.db').write_bytes(b'not sqlite')
    elif damage == 'directory':
        (root / 'assistant_state.db').mkdir()
    else:
        monkeypatch.setattr(feedback, 'connect_state', Mock(side_effect=OSError('permission denied')))
    for response in (client.get(URL, params={'ids': 'p'}),
                     client.post(URL, json={'paper_id': 'p', 'state': 'read'})):
        assert response.status_code == 503
        assert '论文反馈库不可用' in response.json()['detail']
        assert 'feedback' not in response.json()


def test_server_registers_non_greedy_feedback_route(setup):
    from app.backend.server import create_app
    methods = set()
    for route in create_app().routes:
        if getattr(route, "path", None) == URL:
            methods |= set(getattr(route, "methods", None) or ())
    assert {"GET", "POST"} <= methods
