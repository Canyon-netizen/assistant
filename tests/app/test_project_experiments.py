from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.project_experiments import register_project_experiment_routes
from app.backend.research_projects import ProjectStore
from mcp_server.state import connect_state
from reading.topic_explorer import HISTORY

ALPHA, BETA = 'a' * 32, 'b' * 32
PILOT, SURVEY = '1' * 32, '2' * 32
CARD = '3' * 32
QUESTION = 'Does stratification reduce evaluation variance for this dataset?'
PROTOCOL = {
    'data_and_split': 'Use the same fixed split for both arms.',
    'baseline_and_controls': 'Compare random assignment with stratified assignment.',
    'primary_metric': 'Compare the absolute label-frequency gap in percentage points.',
    'steps': ['Run the baseline.', 'Run the variant on the same data.'],
    'budget': 'At most one minute on a CPU.',
    'advance': 'Gap declines above repeat-run variation.',
    'stop': 'The baseline already achieves a gap of zero.',
    'inconclusive': 'Evidence is too sparse to estimate the gap.',
    'follow_up': 'Repeat on a second dataset.',
}


def path(pid=ALPHA):
    return '/api/research-projects/' + pid + '/experiments'


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    projects = ProjectStore()
    projects.create({'request_id': ALPHA, 'title': 'Alpha'})
    projects.create({'request_id': BETA, 'title': 'Beta'})
    report = {
        'exploration_id': PILOT, 'title': 'Stratification', 'status': 'pilot', 'analysis': 'complete',
        'directions': [{'question': QUESTION, 'hypothesis': 'Stratification reduces the gap.', 'evidence_ids': ['P1']}],
        'findings': [{'evidence_id': 'P1', 'quote': 'Both arms used the same dataset.',
                      'section': 'Methods', 'excerpt_type': 'body', 'scope': 'direct'}],
        'papers': [{'evidence_id': 'P1', 'title': 'Reproducible evaluation', 'url': 'https://example.com/paper'}],
        'experiment': PROTOCOL,
    }
    with closing(connect_state()) as state:
        HISTORY.save(state, report)
        HISTORY.save(state, dict(report, exploration_id=SURVEY, status='survey', experiment=None))
    app = FastAPI()
    register_project_experiment_routes(app)
    with TestClient(app) as api:
        yield api


def test_import_only_evidence_qualified_pilot_and_keep_project_identity(client):
    params = {'exploration_id': PILOT, 'request_id': CARD}
    assert client.get(path()).json() == {'cards': [], 'read_only': False}
    assert client.post(path(), json=params, headers={'Origin': 'https://example.com'}).status_code == 403
    assert client.post(path(), json=dict(params, exploration_id=SURVEY)).status_code == 409
    assert client.post(path(), json=dict(params, exploration_id='9' * 32)).status_code == 404
    created = client.post(path(), json=params)
    assert created.status_code == 201, created.text
    card = created.json()
    assert card['protocol']['question'] == QUESTION
    assert card['state'] == 'draft' and card['revision'] == 1
    assert card['protocol']['repetitions'] is None and card['protocol']['code_version'] == ''
    assert card['evidence'][0]['quote'] == 'Both arms used the same dataset.'
    assert client.post(path(), json=params).json() == card
    assert client.post(path(BETA), json=params).status_code == 409
    assert client.get(path(BETA)).json()['cards'] == []
    assert client.get(path()).json()['cards'] == [card]


def test_draft_confirmation_retries_immutable_version_and_archive(client):
    card = client.post(path(), json={'exploration_id': PILOT, 'request_id': CARD}).json()
    url = path() + '/' + CARD
    draft = {'revision': 1, 'state': 'draft', 'protocol': dict(card['protocol'], budget='Thirty CPU seconds.')}
    incomplete = client.patch(url, json=dict(draft, state='confirmed'))
    assert incomplete.status_code == 422 and 'data_version' in incomplete.json()['detail']
    saved = client.patch(url, json=draft).json()
    assert saved['revision'] == 2 and saved['protocol']['budget'] == 'Thirty CPU seconds.'
    assert client.patch(url, json=draft).json() == saved
    assert client.patch(url, json=dict(draft, protocol=dict(draft['protocol'], budget='Stale edit'))).status_code == 409

    confirmed = {
        'revision': 2, 'state': 'confirmed',
        'protocol': dict(saved['protocol'], data_version='fixed-split-v1', code_version='fixture-commit',
                         baseline_command='python compare.py --arm baseline', variant_command='python compare.py --arm variant',
                         metric_name='label_gap', metric_unit='pp', repetitions=3),
    }
    done = client.patch(url, json=confirmed)
    assert done.status_code == 200, done.text
    assert done.json()['state'] == 'confirmed' and done.json()['revision'] == 3
    assert client.patch(url, json=confirmed).json() == done.json()
    assert client.patch(url, json=dict(draft, revision=3)).status_code == 409
    assert client.patch(path(BETA) + '/' + CARD, json=confirmed).status_code == 404

    projects = ProjectStore()
    projects.update(ALPHA, {'revision': 1, 'status': 'archived'})
    assert client.get(path()).json() == {'cards': [done.json()], 'read_only': True}
    assert client.patch(url, json=confirmed).status_code == 409
    projects.delete(ALPHA, expected_revision=2)
    assert client.get(path()).status_code == 404 and client.get(path(BETA)).json()['cards'] == []
