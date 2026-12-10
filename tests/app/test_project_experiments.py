import io
import json
import time
import zipfile
from contextlib import closing
from dataclasses import dataclass

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.paper_studio_api import register_paper_studio_routes
from app.backend.project_evidence_exports import register_project_evidence_export_routes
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
    register_project_evidence_export_routes(app)
    register_paper_studio_routes(app)
    with TestClient(app, base_url='http://127.0.0.1:7860', client=('127.0.0.1', 20000)) as api:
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
    (source / 'compare.py').write_text('''import hashlib
import json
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
    'conditions': {'dataset': 'fixed-v1', 'split': 'two-groups',
                   'data_sha256': hashlib.sha256(Path('fixed.json').read_bytes()).hexdigest()},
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
    _check_evidence_downloads(client, scenario.plan_id, rows, tmp_path)


def _check_evidence_downloads(client, plan_id, rows, tmp_path):
    from pptx import Presentation
    from pptx.util import Inches

    path = '/api/research-projects/' + ALPHA + '/evidence-exports'
    studio = '/api/paper-studio/manuscripts'
    export_id = '6' * 32
    response = client.post(studio, json={
        'title': 'Prepared report', 'project_id': ALPHA,
        'sections': {'abstract': r'Deliberately incomplete \cite{missing}. A separate result \cite{known}.'},
        'bibtex': '@article{known, title={Evaluation}}',
    })
    assert response.status_code == 200, response.text
    ms = response.json()['manuscript']
    other = client.post(studio, json={'title': 'Other project', 'project_id': BETA}).json()['manuscript']
    valid = [row for row in rows if row['repetition'] == 1 and row['state'] == 'measured']
    failed = next(row for row in rows if row['state'] == 'failed')
    other_repetition = next(row for row in rows if row['repetition'] == 2 and row['state'] == 'measured')
    selection = {
        'card_id': plan_id, 'card_revision': 2, 'manuscript': {'id': ms['id'], 'revision': ms['revision']},
        'run_ids': [row['run_id'] for row in [*valid, failed, other_repetition]],
    }

    assert client.post(path + '/preview', json=selection, headers={'Origin': 'https://example.com'}).status_code == 403
    assert client.post(path + '/preview', json=dict(selection, card_revision=1)).status_code == 409
    assert client.post(path.replace(ALPHA, BETA) + '/preview', json=selection).status_code == 404
    assert client.post(path + '/preview', json=dict(selection, run_ids=['not-linked'])).status_code == 404
    assert client.post(path + '/preview', json=dict(selection, manuscript={
        'id': other['id'], 'revision': other['revision'],
    })).status_code == 404
    empty = client.post(path + '/preview', json=dict(selection, run_ids=[], manuscript=None)).json()
    assert empty['manifest']['issues'] == [{'kind': 'no_measurements'}]

    response = client.post(path + '/preview', json=selection)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert {'kind': 'missing_keys', 'source': 'missing'} in preview['manifest']['issues']
    assert {'kind': 'run', 'source': failed['run_id'], 'state': 'failed'} in preview['manifest']['issues']
    assert {'kind': 'unpaired_measurements', 'count': 1} in preview['manifest']['issues']
    assert len(preview['manifest']['comparison']) == 1
    assert all(row['completed_at'] for row in preview['manifest']['runs'] if row['state'] == 'measured')
    assert 'artifact_path' not in response.text
    assert 'Deliberately incomplete' not in response.text
    request = {'id': export_id, 'selection': selection, 'expected_digest': preview['digest']}
    assert client.post(path, json=dict(request, expected_digest='0' * 64)).status_code == 409
    saved = client.post(path, json=request)
    assert saved.status_code == 201, saved.text
    assert client.get(path).json()['exports'] == [saved.json()]

    updated = client.put(studio + '/' + ms['id'], json={
        'expected_revision': ms['revision'], 'title': 'Edited report', 'sections': {'abstract': 'Edited.'},
    })
    assert updated.status_code == 200, updated.text
    assert client.post(path, json=dict(request, id='7' * 32)).status_code == 409
    assert client.post(path, json=request).json() == saved.json()
    assert client.get(path.replace(ALPHA, BETA) + '/' + export_id + '/progress').status_code == 404

    progress = client.get(path + '/' + export_id + '/progress')
    assert progress.status_code == 200, progress.text
    assert progress.headers['cache-control'] == 'no-store'
    assert export_id in progress.text and preview['digest'] in progress.text
    assert failed['run_id'] in progress.text and 'missing' in progress.text
    assert 'Edited report' not in progress.text
    writing = client.get(path + '/' + export_id + '/writing')
    assert writing.status_code == 200
    with zipfile.ZipFile(io.BytesIO(writing.content)) as archive:
        main_tex = archive.read('main.tex').decode()
        assert r'\cite{known}' in main_tex
        assert 'Prepared report' in main_tex and 'Edited report' not in main_tex
        assert all(row['run_id'] in main_tex for row in valid)
        assert r"\allowbreak{}" in main_tex
        assert valid[0]['conditions']['data_sha256'] in main_tex.replace(r"\allowbreak{}", "")
        assert export_id in main_tex
        assert b'@article{known' in archive.read('references.bib')
        manifest = json.loads(archive.read('evidence.json'))
        assert manifest['manifest'] == preview['manifest']
        assert manifest['digest'] == preview['digest']

    meeting = client.get(path + '/' + export_id + '/meeting')
    assert meeting.status_code == 200
    deck = Presentation(io.BytesIO(meeting.content))
    charts = [shape.chart for slide in deck.slides for shape in slide.shapes if shape.has_chart]
    assert len(charts) == 1
    assert [series.name for series in charts[0].series] == ['Baseline', 'Variant']
    assert [series.values for series in charts[0].series] == [(100.0,), (0.0,)]
    assert charts[0].plots[0].has_data_labels
    slide_text = '\n'.join(shape.text for slide in deck.slides for shape in slide.shapes if shape.has_text_frame)
    assert all(row['run_id'] in slide_text for row in valid)
    assert failed['run_id'] in slide_text and 'missing' in slide_text

    template_path = tmp_path / 'lab-meeting-template.pptx'
    template = Presentation()
    template.slide_width = Inches(10)
    template.slide_height = Inches(7.5)
    cover = template.slides.add_slide(template.slide_layouts[0])
    cover.shapes.title.text = 'Original cover'
    cover.shapes.add_textbox(Inches(1), Inches(7), Inches(4), Inches(.3)).text = 'Lab brand'
    template.slides.add_slide(template.slide_layouts[1]).shapes.title.text = 'Old template example'
    template.save(template_path)
    original = template_path.read_bytes()
    themed_path = path + '/' + export_id + '/meeting-template'
    payload = {'template_path': str(template_path)}
    assert client.post(themed_path.replace(ALPHA, BETA), json=payload).status_code == 404
    assert client.post(themed_path, json=payload, headers={'Origin': 'https://example.com'}).status_code == 403
    assert client.post(themed_path, json={'template_path': str(tmp_path / 'missing.pptx')}).status_code == 404
    themed = client.post(themed_path, json=payload)
    assert themed.status_code == 200, themed.text[:500]
    assert themed.headers['content-disposition'].endswith('-meeting.pptx"')
    assert template_path.read_bytes() == original
    custom = Presentation(io.BytesIO(themed.content))
    assert (custom.slide_width, custom.slide_height) == (template.slide_width, template.slide_height)
    assert custom.slides[0].shapes.title.text == 'Alpha · 课题证据'
    custom_text = '\n'.join(sh.text for slide in custom.slides for sh in slide.shapes if sh.has_text_frame)
    assert 'Lab brand' in custom_text and 'Old template example' not in custom_text
    assert failed['run_id'] in custom_text and 'missing' in custom_text
    chart, = [shape.chart for slide in custom.slides for shape in slide.shapes if shape.has_chart]
    assert [series.values for series in chart.series] == [(100.0,), (0.0,)]

    projects = ProjectStore()
    archived = projects.update(ALPHA, {'revision': projects.get(ALPHA)['revision'], 'status': 'archived'})
    assert client.get(path).json() == {'exports': [saved.json()], 'read_only': True}
    assert client.post(path, json=dict(request, id='8' * 32)).status_code == 409
    reopened = client.get(path + '/' + export_id + '/writing')
    assert reopened.status_code == 200
    with zipfile.ZipFile(io.BytesIO(reopened.content)) as archive:
        assert json.loads(archive.read('evidence.json')) == manifest
        assert archive.read('main.tex').decode() == main_tex
    projects.delete(ALPHA, expected_revision=archived['revision'])
    assert client.get(path + '/' + export_id + '/progress').status_code == 404
    with projects.connection() as conn:
        assert conn.execute('SELECT count(*) FROM project_evidence_exports WHERE project_id=?',
                            (ALPHA,)).fetchone()[0] == 0


def test_export_freezes_a_selected_reading_note_version_and_rechecks_the_source(scenario, tmp_path, monkeypatch):
    client = scenario.client
    import hashlib
    import sqlite3

    from pptx import Presentation

    from app.backend.paper_reading_workbench import ProjectNoteWrite, save_project_note
    from app.backend.project_papers import PaperShelfStore
    from reading.four_part import REQUIRED

    paper_id = "fixture:research-evidence"
    abstract = "Both arms share the same evaluation dataset and protocol."
    papers = tmp_path / "papers.db"
    monkeypatch.setenv("PAPERS_DB", str(papers))
    with closing(sqlite3.connect(papers)) as conn, conn:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, meta_json TEXT)")
        conn.execute("INSERT INTO papers VALUES (?, 'Fixture paper', ?, '{}')", (paper_id, abstract))
    for project_id in (ALPHA, BETA):
        PaperShelfStore().change(project_id, {
            "request_id": ("d" if project_id == ALPHA else "e") * 32,
            "revision": ProjectStore().get(project_id)["revision"],
            "action": "add",
            "paper_id": paper_id,
        })

    content = "Original pinned reading notes on the matched protocol."
    digest = hashlib.sha256(abstract.encode()).hexdigest()
    note = {"project_id": ALPHA, "paper_id": paper_id, "kind": "deep-dive",
            "content": content, "base_version": None, "source": {"kind": "abstract", "sha256": digest}}
    assert save_project_note(ProjectNoteWrite(**note))["version"] == 1
    assert save_project_note(ProjectNoteWrite(**dict(note, content="Later note version.", base_version=1)))["version"] == 2
    assert save_project_note(ProjectNoteWrite(**dict(note, project_id=BETA, content="Another workspace's note.")))["version"] == 1

    experiment_url = path(scenario.plan_id)
    created = client.post(experiment_url)
    assert created.status_code == 201, created.text
    card = created.json()
    confirmed = client.patch(experiment_url, json={
        "revision": 1, "state": "confirmed", "protocol": dict(
            card["protocol"], data_version="fixture-v1", code_version="a" * 40, baseline_command="python baseline.py",
            variant_command="python variant.py", metric_name="label_gap", metric_unit="pp", repetitions=2,
        ),
    })
    assert confirmed.status_code == 200, confirmed.text
    endpoint = "/api/research-projects/" + ALPHA + "/evidence-exports"
    selected = {"paper_id": paper_id, "kind": "deep-dive", "version": 1}
    unlinked = dict(selected, kind="four-part")
    assert save_project_note(ProjectNoteWrite(**dict(
        note, kind="four-part", content=json.dumps(dict.fromkeys(REQUIRED, "Offline annotation.")), source=None,
    )))["version"] == 1
    manuscript = client.post("/api/paper-studio/manuscripts", json={
        "project_id": ALPHA, "title": "Matched evaluation", "sections": {"abstract": "Report abstract."},
    }).json()["manuscript"]
    baseline_selection = {
        "card_id": scenario.plan_id, "card_revision": 2, "run_ids": [],
        "manuscript": {"id": manuscript["id"], "revision": manuscript["revision"]},
    }
    old_preview = client.post(endpoint + "/preview", json=baseline_selection).json()
    explicit_empty = client.post(endpoint + "/preview", json=dict(baseline_selection, reading_notes=[])).json()
    assert old_preview == explicit_empty and "reading_notes" not in old_preview["manifest"]
    selection = dict(baseline_selection, reading_notes=[selected, unlinked, selected])
    preview = client.post(endpoint + "/preview", json=selection)
    assert preview.status_code == 200, preview.text
    evidence = preview.json()
    saved_note, unlinked_note = evidence["manifest"]["reading_notes"]
    assert saved_note["content"] == content and saved_note["version"] == 1
    assert saved_note["state"] == "verified" and saved_note["source"]["sha256"] == digest
    assert unlinked_note["state"] == "unlinked" and unlinked_note["source"] is None
    assert {"kind": "note_unlinked", "source": f"{paper_id} · four-part · v1"} in evidence["manifest"]["issues"]

    saved_id = "7" * 32
    body = {"id": saved_id, "selection": selection, "expected_digest": evidence["digest"]}
    saved = client.post(endpoint, json=body)
    assert saved.status_code == 201, saved.text
    report = client.get(f"{endpoint}/{saved_id}/progress")
    assert report.status_code == 200 and content in report.text and digest in report.text
    assert "Later note version." not in report.text
    assert client.get(f"{endpoint.replace(ALPHA, BETA)}/{saved_id}/progress").status_code == 404

    meeting = client.get(f"{endpoint}/{saved_id}/meeting")
    assert meeting.status_code == 200
    deck = Presentation(io.BytesIO(meeting.content))
    slide_text = "\n".join(shape.text for slide in deck.slides for shape in slide.shapes if shape.has_text_frame)
    assert content in slide_text and digest in slide_text

    writing = client.get(f"{endpoint}/{saved_id}/writing")
    assert writing.status_code == 200
    with zipfile.ZipFile(io.BytesIO(writing.content)) as archive:
        main_tex = archive.read("main.tex").decode().replace(r"\allowbreak{}", "")
        assert "Matched evaluation" in main_tex and content in main_tex and digest in main_tex
        assert main_tex.index(r"\begin{flushleft}") < main_tex.index(content) < main_tex.index(r"\end{flushleft}")
        assert json.loads(archive.read("evidence.json"))["manifest"] == evidence["manifest"]

    with closing(sqlite3.connect(papers)) as conn, conn:
        conn.execute("UPDATE papers SET abstract = 'Changed source corpus' WHERE id = ?", (paper_id,))
    stale = client.post(endpoint + "/preview", json=selection).json()
    assert {"kind": "note_stale", "source": f"{paper_id} · deep-dive · v1"} in stale["manifest"]["issues"]
    assert client.post(endpoint, json=dict(body, id="8" * 32)).status_code == 409
    assert client.get(f"{endpoint}/{saved_id}/progress").content == report.content

    missing = client.post(endpoint + "/preview", json=dict(selection, reading_notes=[dict(selected, version=4)]))
    assert missing.status_code == 200
    assert missing.json()["manifest"]["reading_notes"] == [dict(selected, version=4, state="missing")]
    assert "Another workspace" not in missing.text
