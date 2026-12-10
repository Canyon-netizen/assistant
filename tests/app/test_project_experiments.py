from contextlib import closing
from dataclasses import dataclass
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.project_experiments import register_project_experiment_routes
from app.backend.research_plans import PlanStore
from app.backend.research_projects import ProjectStore
from app.backend.topic_handoff import adopt_report
from mcp_server.state import connect_state
from reading.topic_explorer import HISTORY

ALPHA, BETA = 'a' * 32, 'b' * 32
PILOT, SURVEY, DRAFT = '1' * 32, '2' * 32, '3' * 32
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


def path(plan_id, project_id=ALPHA):
    return f'/api/research-projects/{project_id}/plans/{plan_id}/experiment'


@dataclass(frozen=True)
class ProjectPlansFixture:
    client: TestClient
    plan_id: str
    other_plan_id: str
    draft_id: str
    survey_id: str


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    projects = ProjectStore()
    projects.create({'request_id': ALPHA, 'title': 'Alpha'})
    projects.create({'request_id': BETA, 'title': 'Beta'})
    report = {
        'exploration_id': PILOT, 'topic': QUESTION, 'title': 'Stratification', 'status': 'pilot',
        'analysis': 'complete', 'queries': ['stratification evaluation'], 'gaps': [],
        'directions': [{'question': QUESTION, 'hypothesis': 'Stratification reduces the gap.',
                        'competing_explanation': 'Split selection explains the gap.', 'why_now': 'Check the same dataset.',
                        'evidence_ids': ['P1']}],
        'findings': [{'evidence_id': 'P1', 'quote': 'Both arms used the same dataset.',
                      'section': 'Methods', 'excerpt_type': 'body', 'scope': 'direct'}],
        'papers': [{'evidence_id': 'P1', 'title': 'Reproducible evaluation', 'url': 'https://example.com/paper'}],
        'experiment': PROTOCOL,
    }
    survey = dict(report, exploration_id=SURVEY, status='survey', experiment=None)
    draft = dict(report, exploration_id=DRAFT)
    with closing(connect_state()) as state:
        for entry in (report, survey, draft):
            HISTORY.save(state, entry)

    def adopt(entry, project_id, *, confirm=True):
        project = projects.get(project_id)
        plan = adopt_report(entry, project_id=project_id, project_revision=project['revision'])['plan']
        if confirm:
            plan = PlanStore().approve(project_id, plan['id'], {
                'revision': plan['revision'], 'project_revision': project['revision'], 'due_at': time.time() + 3600,
            })
        return plan['id']

    plan_id = adopt(report, ALPHA)
    other_plan_id = adopt(report, BETA)
    draft_id = adopt(draft, ALPHA, confirm=False)
    survey_id = adopt(survey, ALPHA)
    app = FastAPI()
    register_project_experiment_routes(app)
    with TestClient(app, base_url='http://127.0.0.1:7860') as api:
        yield ProjectPlansFixture(api, plan_id, other_plan_id, draft_id, survey_id)


def test_only_confirmed_evidence_qualified_plan_creates_its_own_card(scenario):
    client = scenario.client
    url = path(scenario.plan_id)
    empty = client.get(url)
    assert empty.json() == {'card': None, 'read_only': False}
    assert empty.headers['cache-control'] == 'no-store'
    assert client.post(url, headers={'Origin': 'https://example.com'}).status_code == 403
    assert client.post(path(scenario.survey_id)).status_code == 409
    assert client.post(path(scenario.draft_id)).status_code == 409
    assert client.post(path('9' * 32)).status_code == 404

    created = client.post(url)
    assert created.status_code == 201, created.text
    card = created.json()
    assert card['id'] == scenario.plan_id and card['project_id'] == ALPHA
    assert card['protocol']['question'] == QUESTION and card['state'] == 'draft' and card['revision'] == 1
    assert card['protocol']['repetitions'] is None
    assert card['evidence'][0]['quote'] == 'Both arms used the same dataset.'
    assert client.post(url).json() == card
    assert client.post(path(scenario.plan_id, BETA)).status_code == 404
    assert client.get(path(scenario.other_plan_id, BETA)).json()['card'] is None
    assert client.get(url).json()['card'] == card


def test_confirmed_version_is_immutable_and_archived_card_remains_readable(scenario):
    client = scenario.client
    url = path(scenario.plan_id)
    card = client.post(url).json()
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
    assert client.patch(path(scenario.plan_id, BETA), json=confirmed).status_code == 404

    projects = ProjectStore()
    revision = projects.get(ALPHA)['revision']
    archived = projects.update(ALPHA, {'revision': revision, 'status': 'archived'})
    assert client.get(url).json() == {'card': done.json(), 'read_only': True}
    assert client.patch(url, json=confirmed).status_code == 409
    projects.delete(ALPHA, expected_revision=archived['revision'])
    assert client.get(url).status_code == 404
    assert client.get(path(scenario.other_plan_id, BETA)).json()['card'] is None


def test_real_workflow_receipts_follow_confirmed_card_version(scenario, tmp_path):
    client = scenario.client
    import json
    import shlex
    import sqlite3
    import subprocess
    import sys
    from pathlib import Path

    from skills.registry import SkillRegistry
    from workflows.engine import run_workflow
    from workflows.history import RunHistory

    root = Path(__file__).resolve().parents[2]
    template = root / 'workflows/templates/repro_bench.yaml'
    source = tmp_path / 'pilot-source'
    source.mkdir()
    (source / 'fixed.json').write_text('[0,0,0,0,1,1,1,1]')
    (source / 'compare.py').write_text('''import json
import sys
from pathlib import Path

labels = json.loads(Path('fixed.json').read_text())
if sys.argv[1] == 'baseline':
    left, right = labels[:4], labels[4:]
elif sys.argv[1] == 'variant':
    left, right = labels[::2], labels[1::2]
else:
    raise SystemExit(2)
gap = abs(sum(left) / len(left) - sum(right) / len(right)) * 100
print('RESEARCH_METRICS: ' + json.dumps({
    'schema_version': 1,
    'conditions': {'dataset': 'fixed-v1', 'split': 'two-groups'},
    'metrics': [{'name': 'label_gap', 'unit': 'pp', 'value': gap}],
}))
''')
    for args in (['init', '-q'], ['add', 'compare.py', 'fixed.json'],
                 ['-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'pilot']):
        subprocess.run(['git', *args], cwd=source, check=True, capture_output=True, timeout=10)
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip()
    command = shlex.quote(sys.executable) + ' compare.py '
    url = path(scenario.plan_id)
    card = client.post(url).json()
    assert client.get(url + '/runs').status_code == 409
    frozen = client.patch(url, json={'revision': 1, 'state': 'confirmed', 'protocol': dict(
        card['protocol'], data_version='fixed-v1', code_version=commit, baseline_command=command + 'baseline',
        variant_command=command + 'variant', metric_name='label_gap', metric_unit='pp', repetitions=2,
    )}).json()
    assert frozen['revision'] == 2
    registry = SkillRegistry.from_dir(root / 'skills')
    for index, (argv, arm, repeat, expected) in enumerate((
        ('baseline', 'baseline', 1, 'measured'),
        ('baseline', 'baseline', 2, 'measured'),
        ('variant', 'variant', 1, 'measured'),
        ('variant', 'variant', 2, 'measured'),
        ('variant', 'baseline', 1, 'unverified'),
        ('fail', 'variant', 2, 'failed'),
    )):
        run = run_workflow(str(template), {
            'repo_url': str(source), 'ref': commit, 'workdir': str(tmp_path / ('run-' + str(index))),
            'run_command': command + argv, 'dry_run': 'false', 'repro_venv': 'false',
        }, registry=registry, llm=None, capture_values=True)
        body = {'run_id': run.run_id, 'arm': arm, 'repetition': repeat, 'revision': 2}
        linked = client.post(url + '/runs', json=body)
        assert linked.status_code == 201, linked.text
        assert client.post(url + '/runs', json=body).json() == linked.json()
        assert client.post(url + '/runs', json=dict(body, arm='variant' if arm == 'baseline' else 'baseline')).status_code == 409
        rows = client.get(url + '/runs').json()['runs']
        actual = next(row for row in rows if row['run_id'] == run.run_id)
        assert actual['revision'] == 2 and actual['state'] == expected, actual
        if expected == 'measured':
            assert actual['metric'] == {'name': 'label_gap', 'unit': 'pp', 'value': 100 if arm == 'baseline' else 0}

    history = RunHistory()
    pending = history.start('repro_bench', template)
    assert client.post(url + '/runs', json={
        'run_id': pending.id, 'arm': 'variant', 'repetition': 2, 'revision': 2,
    }).status_code == 201
    pending.begin()
    rows = client.get(url + '/runs').json()['runs']
    assert next(row for row in rows if row['run_id'] == pending.id)['state'] == 'running'
    with closing(sqlite3.connect(history.path)) as conn, conn:
        conn.execute("UPDATE workflow_runs SET owner='previous-process' WHERE id=?", (pending.id,))
    assert history.recover_interrupted() == 1
    rows = client.get(url + '/runs').json()['runs']
    assert next(row for row in rows if row['run_id'] == pending.id)['state'] == 'interrupted'
    assert len({row['run_id'] for row in rows}) == 7
    assert client.get(path(scenario.plan_id, BETA) + '/runs').status_code == 404
