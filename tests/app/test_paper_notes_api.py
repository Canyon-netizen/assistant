"""共享笔记接口只读临时状态库，历史版本和坏 JSON 都有明确结果。"""
from contextlib import closing
import sqlite3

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


def test_workbench_note_versions_and_claim_source(setup, monkeypatch):
    from app.backend import paper_reading_workbench as workbench

    client, root = setup
    papers = root / 'papers.db'
    monkeypatch.setenv('PAPERS_DB', str(papers))
    paper_id = 'hep-th/9901001v2'
    quote = 'The observed values depend on the ambient temperature.'
    with closing(sqlite3.connect(papers)) as connection, connection:
        connection.execute('CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, meta_json TEXT)')
        connection.execute('INSERT INTO papers VALUES (?, ?, ?)', (paper_id, 'Verified paper', '{}'))
    monkeypatch.setattr(workbench.library, 'get_fulltext', lambda paper_id, section: {
        'status': 'ok', 'paper_id': paper_id, 'text': quote, 'sections': ['Methods'],
        'section': section, 'source_path': '/private/must-not-leak.txt',
    })
    params = {'paper_id': paper_id, 'section': 'Methods'}
    fulltext = client.get('/api/paper-reading/fulltext', params=params)
    assert fulltext.json()['section'] == 'Methods' and 'source_path' not in fulltext.json()

    draft = {'paper_id': paper_id, 'kind': 'deep-dive', 'content': 'A first note', 'base_created_at': None}
    assert client.post('/api/paper-reading/notes', json=draft, headers={'Origin': 'https://other.example'}).status_code == 403
    initial = client.post('/api/paper-reading/notes', json=draft)
    assert initial.status_code == 200
    assert client.post('/api/paper-reading/notes', json=draft).status_code == 409
    later = {**draft, 'content': 'A revised note', 'base_created_at': initial.json()['created_at']}
    assert client.post('/api/paper-reading/notes', json=later).status_code == 200
    note, = client.get('/api/paper-reading/notes', params={'paper_id': paper_id}).json()['notes']
    assert note['content'] == 'A revised note' and note['older_versions'] == 1

    payload = {**params, 'claim': 'Temperature changes the measured values.', 'quotation': quote}
    report = client.post('/api/paper-reading/claims/check', json=payload)
    assert report.json()['location'] == 'located' and report.json()['verdict'] == 'unknown'
    payload['quotation'] = 'The temperature was sixty degrees.'
    assert client.post('/api/paper-reading/claims/check', json=payload).json()['location'] == 'not_found'


def test_workbench_pdf_is_local_only(setup, monkeypatch):
    from app.backend import paper_reading_workbench as workbench

    client, _ = setup
    monkeypatch.setattr(workbench, '_paper', lambda paper_id: {'id': paper_id})

    def unavailable(paper, *, allow_fetch):
        assert paper['id'] == 'p' and allow_fetch is False
        return None, {'reason': 'pdf_unavailable_offline'}

    monkeypatch.setattr(workbench.paper_pdf, 'resolve_pdf', unavailable)
    route = '/api/paper-reading/pdf-page?paper_id=p'
    assert client.get(route).json() == {'status': 'unavailable', 'reason': 'pdf_unavailable_offline'}
    assert client.get(route + '&page=81').status_code == 422


PROJECT_NOTES = '/api/paper-reading/project-notes'
PROJECT_VERSION = '/api/paper-reading/project-note-version'
FULLTEXT = '/api/paper-reading/fulltext'
PAPER = 'hep-th/9901001v2'
PROJ_A, PROJ_B = 'a' * 32, 'b' * 32
ABSTRACT = 'The study describes a fixed evaluation protocol.'
METHODS = 'The measurements were repeated three times before aggregation.'


@pytest.fixture
def project_reading(setup, monkeypatch):
    from app.backend.project_papers import PaperShelfStore
    from app.backend.research_projects import ProjectStore
    from db import connect

    client, root = setup
    database = root / 'active-library.db'
    monkeypatch.setenv('PAPERS_DB', str(database))
    with closing(connect(str(database))) as conn, conn:
        conn.execute('INSERT INTO papers (id,title,abstract) VALUES (?,?,?)',
                     (PAPER, 'A shared paper', ABSTRACT))
        conn.execute('INSERT INTO chunks (paper_id,seq,section,text) VALUES (?,?,?,?)',
                     (PAPER, 0, 'Methods', METHODS))
    with closing(connect_state(root / 'assistant_state.db')) as conn:
        add_note(conn, PAPER, 'deep-dive', 'Legacy note')
    for pid, rid in ((PROJ_A, '1' * 32), (PROJ_B, '2' * 32)):
        ProjectStore().create({'request_id': pid, 'title': 'Project ' + pid[0], 'objective': 'Compare methods'})
        PaperShelfStore().change(pid, {'request_id': rid, 'revision': 1, 'action': 'add', 'paper_id': PAPER})
    return client, database


def test_project_reading_shares_exact_evidence_with_mcp_and_keeps_independent_versions(project_reading):
    from mcp_server.server import Service

    client, database = project_reading
    scope = {'project_id': PROJ_A, 'paper_id': PAPER}
    other = dict(scope, project_id=PROJ_B)
    view = client.get(FULLTEXT, params={**scope, 'section': 'Methods'}).json()
    agent = Service(database).papers_get(PAPER, part='fulltext', section='Methods')
    assert {key: agent[key] for key in ('paper_id', 'text', 'section', 'source')} == {
        key: view[key] for key in ('paper_id', 'text', 'section', 'source')
    }
    assert view['text'] == METHODS and agent['untrusted_text']
    assert 'source_path' not in view and 'source_path' not in agent
    assert client.get(FULLTEXT, params=dict(scope, paper_id='arxiv:' + PAPER)).status_code == 404
    assert client.get(PROJECT_NOTES, params=scope).json()['notes'] == []

    first = dict(scope, kind='deep-dive', content='My evidence', base_version=None, source=view['text_ref'])
    assert client.post(PROJECT_NOTES, json=first, headers={'Origin': 'https://example.com'}).status_code == 403
    assert client.post(PROJECT_NOTES, json=dict(first, source={'kind': 'abstract', 'sha256': '0'*64})).status_code == 412
    saved = client.post(PROJECT_NOTES, json=first)
    assert saved.status_code == 200, saved.text
    assert saved.json()['version'] == 1 and saved.json()['source'] == view['text_ref']
    assert client.get(PROJECT_NOTES, params=other).json()['notes'] == []
    assert client.get(PROJECT_VERSION, params=dict(other, kind='deep-dive', version=1)).status_code == 404
    unrelated = client.post(PROJECT_NOTES, json=dict(first, **other, content='Other project'))
    assert unrelated.status_code == 200 and unrelated.json()['version'] == 1
    assert client.get('/api/paper-reading/notes', params={'paper_id': PAPER}).json()['notes'][0]['content'] == 'Legacy note'

    opened = client.get(FULLTEXT, params=dict(scope, section=view['text_ref']['section'])).json()
    assert opened['text_ref'] == saved.json()['source']
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("UPDATE chunks SET text='Replacement methods text for this paper.'")
    assert client.post(PROJECT_NOTES, json=dict(first, base_version=1, content='Draft with old source')).status_code == 412
    assert client.get(PROJECT_VERSION, params=dict(scope, kind='deep-dive', version=1)).json() == saved.json()


def test_section_session_uses_verified_evidence_and_reserves_a_distinct_scope(project_reading):
    from concurrent.futures import ThreadPoolExecutor

    from app.backend.research_projects import ProjectStore
    from mcp_server.server import Service

    client, database = project_reading
    scope = {'project_id': PROJ_A, 'paper_id': PAPER}
    route = '/api/paper-reading/project-session'
    chapter = {'section': 'Methods', 'exact_section': True}
    source = client.get(FULLTEXT, params={**scope, **chapter}).json()['text_ref']
    whole = client.post(route, json=scope).json()
    selected = dict(scope, source=source)

    def reserve():
        response = client.post(route, json=selected)
        assert response.status_code == 200, response.text
        return response.json()

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.submit(reserve), workers.submit(reserve)
        methods = first.result()
        assert methods == second.result()
    assert methods['section'] == 'Methods'
    assert methods['session_id'] != whole['session_id']
    assert client.post(route, json=scope).json() == whole

    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute('UPDATE chunks SET text=? WHERE paper_id=?', ('The observations were recorded on four days.', PAPER))
    stale = client.post(route, json=selected)
    assert stale.status_code == 409 and stale.json()['code'] == 'reading-section-changed'
    updated = client.get(FULLTEXT, params={**scope, **chapter}).json()['text_ref']
    assert updated['sha256'] != source['sha256']
    assert client.post(route, json=dict(scope, source=updated)).json() == methods

    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute('UPDATE chunks SET section=?, text=? WHERE paper_id=?', ('Appendix Methods', METHODS, PAPER))
    indexed = client.get(FULLTEXT, params={**scope, **chapter}).json()
    assert indexed['section_missing'] and not indexed['text'] and 'text_ref' not in indexed
    assert client.post(route, json=selected).status_code == 409
    service = Service(database)
    exact = service.papers_get(PAPER, part='fulltext', section='Methods', exact_section=True)
    assert exact['section_missing'] and not exact['text']
    assert service.papers_get(PAPER, part='fulltext', section='Methods')['text'] == METHODS

    projects = ProjectStore()
    projects.update(PROJ_A, {'revision': 2, 'status': 'archived'})
    projects.delete(PROJ_A, expected_revision=3)
    with closing(sqlite3.connect(projects.path)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM project_paper_section_sessions').fetchone()[0] == 0


def test_project_note_conflict_history_abstract_and_offline_reopen(project_reading):
    from concurrent.futures import ThreadPoolExecutor

    from app.backend.research_projects import ProjectStore
    from mcp_server.server import Service

    client, database = project_reading
    scope = {'project_id': PROJ_A, 'paper_id': PAPER}
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute('DELETE FROM chunks WHERE paper_id=?', (PAPER,))
    view = client.get(FULLTEXT, params=scope).json()
    agent = Service().papers_get(PAPER, part='fulltext')
    assert view['status'] == agent['status'] == 'unavailable'
    assert view['abstract'] == agent['abstract'] == ABSTRACT
    draft = dict(scope, kind='deep-dive', content='Abstract insight', source=view['abstract_ref'], base_version=None)
    saved = client.post(PROJECT_NOTES, json=draft).json()
    assert saved['version'] == 1

    def write(content):
        return client.post(PROJECT_NOTES, json=dict(draft, content=content, base_version=1))

    with ThreadPoolExecutor(2) as pool:
        attempts = list(pool.map(write, ('Edit from window A', 'Edit from window B')))
    assert sorted(attempt.status_code for attempt in attempts) == [200, 409]
    latest = next(attempt.json() for attempt in attempts if attempt.status_code == 200)
    assert latest['version'] == 2
    assert client.get(PROJECT_NOTES, params=scope).json()['notes'] == [latest]
    database.rename(database.with_suffix('.offline'))
    assert client.get(FULLTEXT, params=scope).json()['reason'] == 'library_unavailable'
    assert client.get(PROJECT_VERSION, params=dict(scope, kind='deep-dive', version=1)).json() == saved
    assert client.get(PROJECT_NOTES, params=scope).json()['notes'] == [latest]
    assert client.post(PROJECT_NOTES, json=dict(draft, content='Offline hand-written note',
                                               base_version=2, source=None)).json()['version'] == 3

    projects = ProjectStore()
    projects.update(PROJ_A, {'revision': 2, 'status': 'archived'})
    assert client.get(PROJECT_NOTES, params=scope).json()['read_only']
    assert client.post(PROJECT_NOTES, json=dict(draft, source=None, base_version=3)).status_code == 409
    projects.delete(PROJ_A, expected_revision=3)
    with closing(sqlite3.connect(projects.path)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM project_paper_notes').fetchone()[0] == 0


def test_project_session_reservation_retry_and_agent_note_scope(project_reading):
    from concurrent.futures import ThreadPoolExecutor

    from app.backend.research_projects import ProjectStore
    from mcp_server.server import Service

    session_route = '/api/paper-reading/project-session'
    client, database = project_reading
    alpha = {'project_id': PROJ_A, 'paper_id': PAPER}
    beta = dict(alpha, project_id=PROJ_B)
    assert client.post(session_route, json=alpha, headers={'Origin': 'https://example.com'}).status_code == 403
    assert client.post(session_route, json=dict(alpha, paper_id='arxiv:' + PAPER)).status_code == 404

    def reserve():
        response = client.post(session_route, json=alpha)
        assert response.status_code == 200
        return response.json()

    with ThreadPoolExecutor(2) as workers:
        first, second = [future.result() for future in (workers.submit(reserve), workers.submit(reserve))]
    assert first == second == reserve()
    assert first['project_id'] == PROJ_A and first['paper_id'] == PAPER
    assert first['session_id'].startswith('session-')
    assert client.post(session_route, json=beta).json()['session_id'] != first['session_id']

    draft = dict(alpha, kind='deep-dive', content='A note for the Alpha session', base_version=None)
    saved = client.post(PROJECT_NOTES, json=draft).json()
    service = Service()
    assert service.notes_get(PAPER)['notes'][0]['content'] == 'Legacy note'
    database.rename(database.with_suffix('.offline'))
    alpha_notes = service.notes_get(PAPER, project_id=PROJ_A)
    assert alpha_notes['notes'] == [saved] and alpha_notes['untrusted_text']
    assert service.notes_get(PAPER, project_id=PROJ_B)['notes'] == []
    assert not database.exists()
    projects = ProjectStore()
    projects.update(PROJ_A, {'revision': 2, 'status': 'archived'})
    assert client.post(session_route, json=alpha).status_code == 409
    projects.delete(PROJ_A, expected_revision=3)
    with closing(sqlite3.connect(projects.path)) as conn:
        rows = conn.execute('SELECT project_id FROM project_paper_sessions').fetchall()
        assert rows == [(PROJ_B,)]
