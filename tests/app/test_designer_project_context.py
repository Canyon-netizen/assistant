"""方案生成接课题背景、背景 stale 与「存为计划草稿」的判据。

全程离线：模型是注入的假客户端；课题与计划用真实 SQLite（tmp 数据目录）；
本地论文用真实 schema 的临时 papers.db。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import designer as api
from app.backend.design_store import DesignStore
from app.backend.research_plans import PlanStore
from app.backend.research_projects import ProjectStore

SCHEMA_SQL = (_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")
PID = 'a' * 32
PAPER_ID = '2607.00001v1'
PROPOSALS = [{'id': 'p1', 'title': '双编码器方案', 'content': '假设：双编码器能提升召回；方法：对照实验；验收：可检查的召回提升。'}]


def make_project(objective='比较本地论文检索与重排'):
    return ProjectStore().create({'request_id': PID, 'title': '论文阅读课题',
                                  'objective': objective, 'stage': 'idea'})['id']


def make_papers_db(path, abstract='We propose a dual encoder with cross attention.'):
    con = sqlite3.connect(path)
    try:
        con.executescript(SCHEMA_SQL)
        con.execute("INSERT INTO papers(id,title,abstract,year,source,meta_json) VALUES(?,?,?,?,?,?)",
                    (PAPER_ID, 'Dual Encoder for Reading', abstract, 2026, 'arxiv', '{}'))
        con.commit()
    finally:
        con.close()


class FakeClient:
    model = 'design-context-model'

    def __init__(self, n=1):
        self.n = n
        self.calls = []

    def chat_full(self, system='', user='', **kwargs):
        self.calls.append({'system': system, 'user': user})
        return {'text': json.dumps(PROPOSALS[:self.n], ensure_ascii=False)}


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    from app.backend import chat
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path / 'papers.db'))
    client = FakeClient()
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (client, None))
    app = FastAPI()
    api.register_designer_routes(app)
    return TestClient(app), tmp_path, client


def vote(c, client, **extra):
    body = {'prompt': '为课题设计一个可验证的实验方案', 'n': 1}
    body.update(extra)
    return c.post('/api/design/vote', json=body).json()


def test_project_background_injected_and_saved(setup):
    c, root, client = setup
    make_project()
    r = vote(c, client, project_id=PID)
    assert r['status'] == 'ok', r
    assert client.calls, '模型应被真实调用一次'
    system = client.calls[0]['system']
    assert '比较本地论文检索与重排' in system
    assert '不是论文证据' in system and 'L1' in system
    background = r['background']
    assert background['project']['id'] == PID
    assert background['project']['objective_sha256'] and len(background['sha256']) == 64
    stored = c.get('/api/design/runs/' + r['run_id']).json()
    assert stored['project_id'] == PID
    assert stored['background']['sha256'] == background['sha256']
    assert stored['stale'] is False
    history = c.get('/api/design/history').json()['runs']
    assert history[0]['project_id'] == PID and history[0]['stale'] is False


def test_unknown_or_archived_project_rejected_without_model(setup, monkeypatch):
    c, root, client = setup
    bad = vote(c, client, project_id='b' * 32)
    assert bad['status'] == 'error' and '科研项目不存在' in bad['error']
    assert not client.calls
    make_project()
    ProjectStore().update(PID, {'revision': 1, 'status': 'archived'})
    archived = vote(c, client, project_id=PID)
    assert archived['status'] == 'error' and '归档' in archived['error']
    assert not client.calls
    assert not (root / 'designer.sqlite3').exists()


def test_literature_requires_valid_project_snapshot(setup):
    c, root, client = setup
    no_project = vote(c, client, literature={'packet': {}, 'sha256': '0' * 64})
    assert no_project['status'] == 'error' and 'project_id' in no_project['error']
    make_project()
    bad = vote(c, client, project_id=PID, literature={'packet': {}, 'sha256': '0' * 64})
    assert bad['status'] == 'error' and '文献材料' in bad['error']
    assert not client.calls


def test_local_papers_background_stale_after_change(setup, tmp_path):
    c, root, client = setup
    make_papers_db(tmp_path / 'papers.db')
    r = vote(c, client, paper_ids=[PAPER_ID])
    assert r['status'] == 'ok', r
    system = client.calls[0]['system']
    assert 'Dual Encoder for Reading' in system
    assert 'dual encoder with cross attention' in system
    assert r['background']['papers'][0]['paper_id'] == PAPER_ID
    stored = c.get('/api/design/runs/' + r['run_id']).json()
    assert stored['stale'] is False
    con = sqlite3.connect(tmp_path / 'papers.db')
    try:
        con.execute('UPDATE papers SET abstract=? WHERE id=?',
                    ('Completely rewritten abstract.', PAPER_ID))
        con.commit()
    finally:
        con.close()
    changed = c.get('/api/design/runs/' + r['run_id']).json()
    assert changed['stale'] is True
    assert '本地论文' in changed['stale_reason']


def test_to_plan_saves_draft_and_is_idempotent(setup):
    c, root, client = setup
    make_project()
    r = vote(c, client, project_id=PID)
    body = {'project_id': PID, 'proposal_id': 'p1'}
    first = c.post('/api/design/runs/%s/to-plan' % r['run_id'], json=body).json()
    assert first['status'] == 'ok', first
    plan = first['plan']
    assert plan['state'] == 'draft'
    assert plan['body']['steps'][0]['workflow'] == 'manual'
    assert r['run_id'] in plan['body']['rationale']
    assert len(plan['body']['steps']) == 1
    again = c.post('/api/design/runs/%s/to-plan' % r['run_id'], json=body).json()
    assert again['status'] == 'ok' and again['plan']['id'] == plan['id'], '双击不能建第二份草稿'
    assert len(PlanStore().list(PID)) == 1


def test_to_plan_rejected_after_project_change(setup):
    c, root, client = setup
    make_project()
    r = vote(c, client, project_id=PID)
    ProjectStore().update(PID, {'revision': 1, 'objective': '新的课题目标'})
    out = c.post('/api/design/runs/%s/to-plan' % r['run_id'],
                 json={'project_id': PID, 'proposal_id': 'p1'}).json()
    assert out['status'] == 'error' and '背景已变化' in out['error']
    assert PlanStore().list(PID) == []


def test_to_plan_rejected_for_prompt_only_run(setup):
    c, root, client = setup
    make_project()
    r = vote(c, client)
    out = c.post('/api/design/runs/%s/to-plan' % r['run_id'],
                 json={'project_id': PID, 'proposal_id': 'p1'}).json()
    assert out['status'] == 'error' and '没有该课题的背景' in out['error']


def test_bad_vote_parameters_never_start(setup, monkeypatch):
    c, root, client = setup
    for extra in ({'project_id': 'not-an-id'}, {'unknown': 1},
                  {'paper_ids': []}, {'paper_ids': ['x'] * 6}):
        r = vote(c, client, **extra)
        assert r['status'] == 'error'
    assert not client.calls
