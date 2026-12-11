"""从实际 HTTP 路由验证草稿生成与课题存储隔离。"""
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import objective_drafting as drafting
from app.backend.config import config
from app.backend.project_papers import PaperShelfStore
from app.backend.research_projects import register_research_project_routes

PROJECTS = '/api/research-projects'
API = PROJECTS + '/objective-draft'
PID = 'a' * 32
OBJECTIVE = '1. 研究背景与核心痛点\n研究街景与航拍图的视角互补性。'
HIGHLIGHTS = ['界定多视角输入', '补充重建质量评估']


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path / 'papers.db'))
    monkeypatch.setattr(config.llm, 'provider', 'ollama')
    monkeypatch.setattr(config.llm, 'ollama_model', 'test-model')
    app = FastAPI()
    register_research_project_routes(app)
    with TestClient(app) as client:
        yield client, tmp_path


@pytest.fixture
def model(monkeypatch):
    class Model:
        raw = json.dumps({'objective': OBJECTIVE, 'highlights': HIGHLIGHTS}, ensure_ascii=False)

        def __init__(self):
            self.calls = []
            self.observations = []

        def chat_full(self, system, user, *, temperature):
            self.calls.append((system, json.loads(user), temperature))
            return {'text': self.raw}

    instance = Model()

    def build(target, *, max_tokens):
        assert target.provider == 'ollama' and target.model == 'test-model'
        assert max_tokens == 2048
        return instance, ''

    monkeypatch.setattr(drafting.LLMTarget, 'build_client', build)
    monkeypatch.setattr(drafting, 'record_client_result',
                        lambda client, *result: client.observations.append(result))
    return instance


def create_project(client):
    result = client.post(PROJECTS, json={
        'request_id': PID, 'title': '建筑三维重建', 'objective': '比较多视角输入',
    })
    assert result.status_code == 201
    return result.json()['project']


def test_drafts_objective_from_configured_model(setup, model):
    client, root = setup
    result = client.post(API, json={'draft_text': '  结合街景和航拍图重建建筑  ',
                                   'title': '建筑三维重建', 'focus_hint': '控制视角变化'})
    assert result.status_code == 200
    assert result.json() == {'status': 'ok', 'objective': OBJECTIVE, 'highlights': HIGHLIGHTS,
                             'provider': 'ollama', 'model': 'test-model'}
    assert model.calls == [(drafting.OBJECTIVE_DRAFT_SYSTEM, {
        'draft_text': '结合街景和航拍图重建建筑', 'title': '建筑三维重建',
        'focus_hint': '控制视角变化', 'stage': 'literature', 'papers': [],
    }, 0.3)]
    assert model.observations == [(True,)]
    assert not (root / 'research_projects.db').exists()


@pytest.mark.parametrize('wrapper', ['```json\n{}\n```', '以下是草稿。\n```json\n{}\n```\n请查收。'])
def test_accepts_wrapped_json(setup, model, wrapper):
    client, _ = setup
    model.raw = wrapper.format(model.raw)
    response = client.post(API, json={'draft_text': '试验', 'stage': '', 'project_id': ''})
    assert response.status_code == 200
    assert response.json()['objective'] == OBJECTIVE
    assert response.json()['highlights'] == HIGHLIGHTS


def test_chat_only_client_and_plain_chinese_fallback(setup, monkeypatch):
    client, _ = setup
    prose = '本研究拟对比街景和航拍图在建筑三维重建中的信息互补作用，明确数据输入与实验边界。\n'
    plain_text = prose * 80

    class ChatOnly:
        def chat(self, system, user, *, temperature):
            assert system == drafting.OBJECTIVE_DRAFT_SYSTEM
            assert temperature == 0.3
            return '<think>忽略这一段</think>\n' + plain_text

    monkeypatch.setattr(drafting, 'build_client', lambda target: (ChatOnly(), ''))
    response = client.post(API, json={'draft_text': '试验'})
    assert response.status_code == 200
    assert response.json()['objective'] == plain_text[:2800]
    assert response.json()['highlights'] == []


def test_project_context_uses_at_most_five_active_papers(setup, model):
    client, root = setup
    project = create_project(client)
    store = PaperShelfStore()
    with store.connection() as conn:
        for n in range(7):
            conn.execute('INSERT INTO project_papers VALUES (?,?,?,?,?,?,?,?)',
                         (PID, f'paper-{n}', f'入架标题 {n}', '不发送的备注', 'unread',
                          'removed' if n == 6 else 'active', n + 1, n + 1))
        conn.commit()

    with closing(sqlite3.connect(root / 'papers.db')) as db, db:
        db.execute('CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT)')
        db.executemany('INSERT INTO papers VALUES (?,?,?)',
                       [(f'paper-{n}', f'原论文 {n}', '摘要' * 160) for n in range(7)])

    body = {'draft_text': '改进多视角重建', 'project_id': PID}
    assert client.post(API, json=body).status_code == 200
    assert model.calls[-1][1]['papers'] == [
        {'title': f'原论文 {n}', 'abstract': '摘要' * 150} for n in range(5, 0, -1)
    ]
    current = client.get(PROJECTS + '/' + PID).json()['project']
    assert current['revision'] == project['revision'] and current['objective'] == project['objective']

    (root / 'papers.db').unlink()
    assert client.post(API, json=body).status_code == 200
    assert model.calls[-1][1]['papers'] == []
    assert not (root / 'papers.db').exists()


def test_missing_project_store_does_not_create_it(setup, model):
    client, root = setup
    assert client.post(API, json={'draft_text': '草稿', 'project_id': PID}).status_code == 200
    assert model.calls[-1][1]['papers'] == []
    assert not (root / 'research_projects.db').exists()


@pytest.mark.parametrize('body', [
    {}, {'draft_text': ''}, {'draft_text': ' \t\n '}, {'draft_text': '字' * 3001}, {'draft_text': 123},
    {'draft_text': '草稿', 'other': True}, {'draft_text': '草稿', 'title': '字' * 121},
    {'draft_text': '草稿', 'focus_hint': '字' * 501}, {'draft_text': '草稿', 'focus_hint': None},
    {'draft_text': '草稿', 'stage': 'done'}, {'draft_text': '草稿', 'stage': None},
    {'draft_text': '草稿', 'project_id': 'A' * 32}, {'draft_text': '草稿', 'project_id': False},
])
def test_rejects_invalid_body_before_invoking_model(setup, model, body):
    client, _ = setup
    assert client.post(API, json=body).status_code == 422
    assert model.calls == []


def test_unconfigured_returns_503(setup, monkeypatch):
    client, _ = setup
    monkeypatch.setattr(config.llm, 'ollama_model', '')
    response = client.post(API, json={'draft_text': '草稿'})
    assert response.status_code == 503
    detail = response.json()['detail']
    assert '未选择' in detail and 'Ollama' in detail and '模型' in detail


def test_model_exception_returns_public_503_and_records_failure(setup, model, monkeypatch):
    client, _ = setup

    def unavailable(*args, **kwargs):
        raise RuntimeError('Connection refused: private-model-key, /private/stack')

    monkeypatch.setattr(model, 'chat_full', unavailable)
    response = client.post(API, json={'draft_text': '草稿'})
    assert response.status_code == 503
    assert '连不上模型服务' in response.json()['detail']
    assert 'private' not in response.text
    assert model.observations == [(False, 'connection_failed')]


def test_static_post_is_registered_before_dynamic_get(setup, model):
    client, _ = setup
    paths = [(route.path, route.methods) for route in client.app.routes]
    assert paths.index((API, {'POST'})) < paths.index((PROJECTS + '/{project_id}', {'GET'}))
    create_project(client)
    assert client.post(API, json={'draft_text': '草稿'}).status_code == 200
    assert client.get(PROJECTS + '/' + PID).json()['project']['id'] == PID
