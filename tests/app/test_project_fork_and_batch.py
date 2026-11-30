"""使用真实 SQLite 快照和 API 检验工作区证据、批量入架与分拆事务。"""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import project_papers, project_directions, research_plans, research_projects
from app.backend.llm_runtime import LLMTarget
from reading.idea_validator import HISTORY
from reading.matrix import ensure_matrix_table, save_matrix


PID = 'a' * 32
OTHER = 'b' * 32
BASE = '/api/research-projects'
PROJECT = BASE + '/' + PID
TITLE = '固定预算推理路径压缩'
PAPER, SECOND, REMOVED = '2610.07269v1', '10.1101/test/second', 'removed-paper'


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path / 'papers.db'))
    monkeypatch.setenv('C8_SCHEDULER_ENABLED', '0')
    with closing(sqlite3.connect(tmp_path / 'papers.db')) as conn, conn:
        conn.execute('CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, meta_json TEXT)')
        conn.executemany('INSERT INTO papers VALUES (?, ?, ?)',
                         [(key, '论文 ' + key, '{}') for key in (PAPER, SECOND, REMOVED)])
    app = FastAPI()
    research_projects.register_research_project_routes(app)
    project_papers.register_project_paper_routes(app)
    project_directions.register_direction_routes(app)
    research_plans.register_research_plan_routes(app)
    with TestClient(app) as client:
        for pid in (PID, OTHER):
            result = client.post(BASE, json=dict(request_id=pid, title=TITLE if pid == PID else '另一课题',
                                                 objective='对照固定预算下的准确率与耗时', stage='experiment'))
            assert result.status_code == 201, result.text
        yield client, tmp_path


def matrix(key, pid, date, point='缺少同预算对照'):
    return dict(matrix_id=key * 32, project_id=pid, title='竞品矩阵', paper_ids=[PAPER, SECOND],
                dimensions=['method'], model='local', created_at=date,
                synthesis=[point] * 7, stats={'verified_cells': 12, 'preview_cells': 19})


def validation(key, title, **extra):
    return dict(validation_id=key * 32, title=title, verdict='pivot', mode='llm', prior_art_count=3,
                hidden_assumptions=[{'assumption': f'假设 {i}', 'red_team_challenge': '不进入摘要'} for i in range(6)],
                kill_test=dict(goal='小样本消融', pass_criterion='准确率提升 2pp', kill_criterion='超出固定成本'),
                markdown='完整报告不进入提示词', **extra)


def test_saved_evidence_is_read_only_bounded_and_injected_in_model_draft(workspace, monkeypatch):
    client, root = workspace
    db = root / 'assistant_state.db'
    with closing(sqlite3.connect(db)) as conn:
        save_matrix(conn, matrix('1', PID, '2026-11-15', '旧洞察'))
        save_matrix(conn, dict(matrix('2', PID, '2026-11-20'), mode='llm'))
        save_matrix(conn, matrix('3', OTHER, '2026-11-30', '另一课题的矩阵'))
        save_matrix(conn, dict(matrix('7', PID, '2026-11-23'), mode='extractive_preview', synthesis=[]))
        save_matrix(conn, dict(matrix('8', PID, '2026-11-24'), mode='extractive_preview', synthesis=['预览不应优先']))
        HISTORY.save(conn, validation('4', TITLE + '！'))
        HISTORY.save(conn, validation('5', '题名不同但明确关联', project_id=PID))
        HISTORY.save(conn, validation('6', TITLE, project_id=OTHER))
    before = db.read_bytes()
    payload, sources = research_plans._workspace_intelligence(PID, db)
    assert payload['compare_matrix'] == dict(matrix_id='2' * 32, title='竞品矩阵', paper_ids=[PAPER, SECOND],
                                            synthesis=['缺少同预算对照'] * 5, stats={'verified_cells': 12})
    idea = payload['idea_validation']
    assert idea == dict(validation_id='5' * 32, verdict='pivot', hidden_assumptions=[f'假设 {i}' for i in range(4)],
                        kill_test=dict(goal='小样本消融', pass_criterion='准确率提升 2pp', kill_criterion='超出固定成本'))
    assert [source['id'] for source in sources] == ['2' * 32, '5' * 32]
    assert [source['points'] for source in sources] == [5, 4]
    calls = []
    draft = dict(rationale='先核对证据，再安排消融', steps=[
        dict(title='小样本对照', instructions='固定预算', output='原始测量', acceptance='公开阈值', workflow='manual')])

    class Model:
        def chat_full(self, system, prompt, **kwargs):
            calls.append((system, json.loads(prompt)))
            return {'text': json.dumps(draft)}

    monkeypatch.setattr(LLMTarget, 'build_client', lambda *args, **kwargs: (Model(), ''))
    monkeypatch.setattr('app.backend.llm_runtime.record_client_result', lambda *args, **kwargs: None)
    body = dict(request_id='f' * 32, project_revision=1, mode='model')
    response = client.post(PROJECT + '/plans', json=body)
    assert response.status_code == 201, response.text
    store = research_plans.PlanStore()
    worker = research_plans._workers[store._key(PID)][1]
    worker.join(3)
    plan = store.get(PID, body['request_id'])
    assert not worker.is_alive() and plan['state'] == 'draft' and plan['body'] == draft
    assert plan['origin']['intelligence_sources'] == sources
    assert len(calls) == 1 and calls[0][1]['workspace_evidence'] == payload
    assert '引用时须标注对应来源 ID，不得将其视作已完成的新实验结果' in calls[0][0]
    assert '完整报告不进入提示词' not in json.dumps(calls, ensure_ascii=False)
    assert client.post(PROJECT + '/plans', json=body).json()['plan']['origin']['intelligence_sources'] == sources
    assert len(calls) == 1 and db.read_bytes() == before


@pytest.mark.parametrize('synthesis_only', [False, True])
def test_matrix_evidence_window_stops_at_ten_in_history_order(workspace, synthesis_only):
    _, root = workspace
    db = root / 'assistant_state.db'
    with closing(sqlite3.connect(db)) as conn:
        save_matrix(conn, dict(matrix('0', PID, '2026-11-01'), mode='llm'))
        for index in range(2, 10):
            save_matrix(conn, dict(matrix(str(index), PID, '2026-11-20'), synthesis=[]))
        save_matrix(conn, dict(matrix('1', PID, '2026-11-20'), mode='extractive_preview', synthesis=[]))
        save_matrix(conn, matrix('a', PID, '2026-11-20'))
        conn.execute('UPDATE paper_matrices SET matrix_json=? WHERE matrix_id=?', ('bad', 'a' * 32))
        conn.commit()
    with research_plans._read_only(db) as conn:
        evidence = research_plans._matrix_evidence(conn, PID, synthesis_only=synthesis_only)
    if synthesis_only:
        assert evidence is None
    else:
        assert evidence['matrix_id'] == '1' * 32
        assert evidence['synthesis'] == []


def test_only_explicit_links_supply_idea_evidence_and_escaped_text_is_bounded(workspace):
    _, root = workspace
    db = root / 'assistant_state.db'
    with closing(sqlite3.connect(db)) as conn:
        save_matrix(conn, dict(matrix('1', PID, '2026-11-20', '详情"' * 500),
                               title='\\详细标题' * 200, paper_ids=['"' * i for i in range(1, 290)]))
        long = validation('4', TITLE + '！', project_id=PID)
        long['hidden_assumptions'] = [{'title': '假设\\' * 200}] * 5
        long['kill_test'] = {key: '判据"' * 400 for key in long['kill_test']}
        HISTORY.save(conn, long)
        HISTORY.save(conn, validation('5', '固定预算计算机视觉筑模'))
        HISTORY.save(conn, validation('6', TITLE, project_id=OTHER))
        conn.execute('ALTER TABLE idea_validations ADD COLUMN project_id TEXT')
        conn.commit()
    payload, _ = research_plans._workspace_intelligence(PID)
    compare, idea = payload['compare_matrix'], payload['idea_validation']
    assert len(research_plans.encode(compare)) <= 1800 and len(compare['synthesis']) == 5
    assert len(research_plans.encode(idea)) <= 1200 and len(idea['hidden_assumptions']) == 4
    assert idea['validation_id'] == '4' * 32 and idea['kill_test']['pass_criterion'].startswith('判据')
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute('UPDATE idea_validations SET project_id=? WHERE id=?', (PID, '5' * 32))
    assert research_plans._workspace_intelligence(PID)[0]['idea_validation']['validation_id'] == '5' * 32


def test_same_title_projects_do_not_share_unbound_or_foreign_reports(workspace):
    client, root = workspace
    assert client.patch(BASE + '/' + OTHER, json=dict(revision=1, title=TITLE)).status_code == 200
    db = root / 'assistant_state.db'
    with closing(sqlite3.connect(db)) as conn:
        HISTORY.save(conn, validation('4', TITLE))
        HISTORY.save(conn, validation('5', TITLE, project_id=OTHER))
    assert research_plans._workspace_intelligence(PID, db) == ({}, [])
    other, sources = research_plans._workspace_intelligence(OTHER, db)
    assert other['idea_validation']['validation_id'] == '5' * 32
    assert [source['id'] for source in sources] == ['5' * 32]


def test_missing_empty_or_corrupt_state_is_safe_and_other_table_can_still_supply_evidence(workspace):
    _, root = workspace
    db = root / 'assistant_state.db'
    for path in (db, root / 'missing' / 'state.db'):
        assert research_plans._workspace_intelligence(PID, path) == ({}, [])
        assert not path.exists()
    with closing(sqlite3.connect(db)) as conn, conn:
        ensure_matrix_table(conn)
        HISTORY._prepare(conn)
    assert research_plans._workspace_intelligence(PID, db) == ({}, [])
    with closing(sqlite3.connect(db)) as conn:
        HISTORY.save(conn, validation('4', TITLE, project_id=PID))
        with conn:
            conn.execute('DROP TABLE paper_matrices')
    assert set(research_plans._workspace_intelligence(PID, db)[0]) == {'idea_validation'}
    db.write_bytes(b'unreadable')
    assert research_plans._workspace_intelligence(PID, db) == ({}, [])
    assert db.read_bytes() == b'unreadable'


def test_idea_candidates_are_limited_to_the_ten_latest_reports(workspace):
    _, root = workspace
    db = root / 'assistant_state.db'
    with closing(sqlite3.connect(db)) as conn:
        HISTORY.save(conn, validation('0', TITLE, project_id=PID))
        for number in range(1, 11):
            HISTORY.save(conn, validation(format(number, 'x'), TITLE, project_id=OTHER))
        with conn:
            conn.execute("UPDATE idea_validations SET created_at='2026-11-01' WHERE id=?", ('0' * 32,))
    assert research_plans._workspace_intelligence(PID, db) == ({}, [])


def batch(client, rid, revision, items):
    return client.post(PROJECT + '/papers/batch', json=dict(request_id=rid * 32, revision=revision, items=items))


def shelf(client, pid=PID):
    return client.get(BASE + '/' + pid + '/papers').json()['shelf']


def test_batch_add_update_ordered_duplicates_conflicts_and_exact_replay(workspace):
    client, root = workspace
    assert batch(client, '1', 1, [dict(paper_id=PAPER, reading_status='reading')]).status_code == 200
    items = [dict(paper_id=PAPER, note='已有论文补备注'), dict(paper_id=SECOND, note='新论文', reading_status='read'),
             dict(paper_id=PAPER, note='后一次备注')]
    response = batch(client, '2', 2, items)
    assert response.status_code == 200, response.text
    first = response.json()
    assert (first['applied'], first['added'], first['updated'], first['replayed']) == (2, 1, 1, False)
    assert first['shelf']['revision'] == 3
    rows = {row['paper_id']: (row['note'], row['reading_status']) for row in first['shelf']['items']}
    assert rows == {PAPER: ('后一次备注', 'reading'), SECOND: ('新论文', 'read')}
    assert batch(client, '3', 2, items).status_code == 409
    assert batch(client, '2', 2, items[:-1]).status_code == 409
    assert client.patch(PROJECT, json=dict(revision=3, status='archived')).status_code == 200
    (root / 'papers.db').unlink()
    assert batch(client, '2', 2, items).json() == dict(first, replayed=True)
    assert shelf(client)['revision'] == 4
    with closing(sqlite3.connect(root / 'assistant_state.db')) as conn:
        assert conn.execute('SELECT paper_id,state FROM paper_feedback ORDER BY id').fetchall() == [
            (PAPER, 'project'), (SECOND, 'project'), (SECOND, 'read')]


def test_batch_rejects_missing_items_and_keeps_committed_batch_on_feedback_failure(workspace):
    client, root = workspace
    items = [dict(paper_id=PAPER, reading_status='read'), dict(paper_id=SECOND)]
    assert batch(client, '1', 1, [*items, dict(paper_id='missing')]).status_code == 404
    assert shelf(client)['items'] == [] and shelf(client)['revision'] == 1
    assert not (root / 'assistant_state.db').exists()
    assert batch(client, '1', 1, [dict(paper_id=REMOVED)]).status_code == 200
    with closing(sqlite3.connect(root / 'assistant_state.db')) as conn, conn:
        conn.execute(f"""CREATE TRIGGER reject_first_feedback BEFORE INSERT ON paper_feedback
                         WHEN NEW.paper_id='{PAPER}' AND NEW.state='project'
                         BEGIN SELECT RAISE(ABORT,'write rejected'); END""")
    response = batch(client, '2', 2, items)
    assert response.status_code == 200, response.text
    assert {row['paper_id']: row['reading_status'] for row in shelf(client)['items']} == {
        PAPER: 'read', SECOND: 'unread', REMOVED: 'unread'}
    assert shelf(client)['revision'] == 3
    assert client.get(PROJECT + '/papers/requests/' + '2' * 32).status_code == 200
    with closing(sqlite3.connect(root / 'assistant_state.db')) as conn, conn:
        conn.execute('DROP TRIGGER reject_first_feedback')
    assert batch(client, '2', 2, items).json() == dict(response.json(), replayed=True)
    with closing(sqlite3.connect(root / 'assistant_state.db')) as conn, conn:
        assert conn.execute('SELECT paper_id,state FROM paper_feedback ORDER BY id').fetchall() == [
            (REMOVED, 'project'), (PAPER, 'read'), (SECOND, 'project')]


@pytest.mark.parametrize('items', [[], [{}], [dict(paper_id=PAPER, note=None)],
                                  [dict(paper_id=PAPER, reading_status='invented')], [{'paper_id': PAPER}] * 31])
def test_batch_invalid_input_cannot_change_revision(workspace, items):
    client, _ = workspace
    assert batch(client, '1', 1, items).status_code == 422
    assert shelf(client)['revision'] == 1 and not shelf(client)['items']


def test_concurrent_batch_writers_share_the_project_revision(workspace):
    client, _ = workspace
    def submit(rid):
        return batch(client, rid, 1, [dict(paper_id=PAPER, note=rid)])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ('1', '2')))
    assert sorted(result.status_code for result in results) == [200, 409]
    assert shelf(client)['revision'] == 2


def test_batch_counts_unchanged_rows_as_applied_and_never_restores_removed_papers(workspace):
    client, _ = workspace
    assert batch(client, '1', 1, [dict(paper_id=PAPER)]).status_code == 200
    unchanged = batch(client, '2', 2, [dict(paper_id=PAPER), dict(paper_id=PAPER)]).json()
    assert (unchanged['applied'], unchanged['added'], unchanged['updated'], unchanged['shelf']['revision']) == (1, 0, 0, 3)
    assert client.post(PROJECT + '/papers/changes', json=dict(request_id='3' * 32, paper_id=PAPER,
                       revision=3, action='remove')).status_code == 200
    assert batch(client, '4', 4, [dict(paper_id=SECOND), dict(paper_id=PAPER)]).status_code == 409
    assert shelf(client)['items'] == [] and shelf(client)['revision'] == 4


def prepare_source(client):
    assert batch(client, '1', 1, [dict(paper_id=PAPER, note='只复制这篇的备注', reading_status='read'),
                                  dict(paper_id=SECOND, note='保留在源课题'),
                                  dict(paper_id=REMOVED, note='已移出的备注')]).status_code == 200
    assert client.post(PROJECT + '/papers/changes', json=dict(request_id='2' * 32, paper_id=REMOVED,
                       revision=2, action='remove')).status_code == 200
    directions = [dict(tag=tag, description='追踪方法变化', categories=['cs.CV'], exclude=['仅提供演示'],
                       lanes=[dict(query_en='3d building memory', requirement='有对照实验')])
                  for tag in ('memory-text-to-3d-building', 'other')]
    drafted = client.post(PROJECT + '/directions/draft', json=dict(mode='manual', request_id='3' * 32,
                          body=dict(directions=directions, note='关注原文证据')))
    assert drafted.status_code == 201, drafted.text
    confirmed = client.post(PROJECT + '/directions/1/confirm', json=dict(revision=3))
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()['direction']['body']


def test_fork_suggest_rejects_archived_source_before_generating(workspace, monkeypatch):
    client, _ = workspace
    assert batch(client, '1', 1, [dict(paper_id=PAPER, note='归档前保存的文献备注')]).status_code == 200
    archived = client.patch(PROJECT, json=dict(revision=2, status='archived'))
    assert archived.status_code == 200, archived.text

    calls = []

    def model_target(settings):
        calls.append('model')
        return LLMTarget('ollama', '', '', '', '未配置模型')

    def heuristic(context):
        calls.append('heuristic')
        return {}

    monkeypatch.setattr(LLMTarget, 'from_settings', model_target)
    monkeypatch.setattr(research_projects, '_heuristic_fork', heuristic)
    response = client.post(PROJECT + '/fork-suggest', json={})
    assert response.status_code == 409, response.text
    assert response.json() == {'detail': '已归档课题不能分拆，请先恢复课题'}
    assert calls == []


def test_fork_suggest_reads_active_context_filters_recommendations_and_writes_nothing(workspace, monkeypatch):
    client, root = workspace
    active = prepare_source(client)
    tag = active['directions'][0]['tag']
    state_db = root / 'assistant_state.db'
    with closing(sqlite3.connect(state_db)) as conn:
        save_matrix(conn, dict(matrix('1', PID, '2026-11-20'), mode='llm'))
        save_matrix(conn, dict(matrix('2', PID, '2026-11-21'), mode='extractive_preview', synthesis=[]))
        save_matrix(conn, matrix('3', OTHER, '2026-11-22', '其他课题的空白'))
    paths = [root / 'research_projects.db', state_db]
    before = [path.read_bytes() for path in paths]
    suggestion = dict(title='推理预算独立评估', objective='在固定预算下比较推理成本并记录适用条件。' * 8,
                      rationale='分拆同预算对照，整体系统实验留在源课题。',
                      recommended_paper_ids=[PAPER, REMOVED, 'foreign', PAPER, {}],
                      recommended_direction_tags=[tag, 'not-active', tag])
    calls = []

    class Model:
        def chat_full(self, system, payload, **kwargs):
            calls.append((self.timeout, kwargs, json.loads(payload)))
            return {'text': json.dumps(suggestion)}

    target = LLMTarget('openai', 'mock', 'https://example.test/v1', 'fake')
    def build_client(self, max_tokens):
        assert max_tokens == 1200
        return (None, self.reason) if self.reason else (Model(), '')
    monkeypatch.setattr(LLMTarget, 'from_settings', lambda settings: target)
    monkeypatch.setattr(LLMTarget, 'build_client', build_client)
    response = client.post(PROJECT + '/fork-suggest', json={'hint': '独立验证同预算对照'})
    assert response.status_code == 200, response.text
    assert response.json() == dict(status='ok', mode='llm', provider='openai', model='mock',
                                   suggestion=dict(suggestion, stage='idea_review',
                                                   recommended_paper_ids=[PAPER], recommended_direction_tags=[tag]))
    [(timeout, kwargs, context)] = calls
    assert timeout == 30 and kwargs == dict(temperature=0.3, thinking=False, max_tokens=1200)
    assert context['hint'] == '独立验证同预算对照'
    assert context['project']['title'] == TITLE and context['project']['stage'] == 'experiment'
    assert context['project']['objective'] == '对照固定预算下的准确率与耗时'
    assert {row['paper_id']: (row['title'], row['note']) for row in context['papers']} == {
        PAPER: ('论文 ' + PAPER, '只复制这篇的备注'), SECOND: ('论文 ' + SECOND, '保留在源课题')}
    assert context['direction_tags'] == [tag, 'other']
    assert context['matrix']['matrix_id'] == '1' * 32
    assert '缺少同预算对照' in context['matrix']['synthesis']
    assert [path.read_bytes() for path in paths] == before

    monkeypatch.setattr(LLMTarget, 'from_settings',
                        lambda settings: LLMTarget('ollama', '', '', '', '未选择本地模型'))
    response = client.post(PROJECT + '/fork-suggest', json={})
    assert response.status_code == 200, response.text
    fallback = response.json()
    assert fallback['mode'] == 'heuristic' and fallback['fallback_reason'] == '未选择本地模型'
    assert fallback['provider'] == 'ollama' and fallback['model'] == ''
    assert '缺少同预算对照' in fallback['suggestion']['objective']
    assert set(fallback['suggestion']['recommended_paper_ids']) == {PAPER, SECOND}
    assert fallback['suggestion']['recommended_direction_tags'] == [tag]
    assert len(calls) == 1 and [path.read_bytes() for path in paths] == before


def test_fork_copies_selected_active_papers_and_directions_without_touching_source(workspace):
    client, root = workspace
    active = prepare_source(client)
    source_shelf = shelf(client)
    source = client.get(PROJECT).json()['project']
    body = dict(request_id='f' * 32, title='Paper 2', objective='单独评估记忆模块', stage='idea_review',
                paper_ids=[PAPER, PAPER, REMOVED], copy_all_papers=True, copy_active_directions=True,
                direction_tags=[active['directions'][0]['tag']])
    (root / 'papers.db').unlink()
    response = client.post(PROJECT + '/fork', json=body)
    assert response.status_code == 201, response.text
    first = response.json()
    assert (first['source_project_id'], first['copied_papers'], first['copied_directions'], first['replayed']) == (PID, 1, 1, False)
    new = first['project']
    assert new['id'] == body['request_id'] and new['stage'] == 'idea_review' and new['tasks'] == []
    assert client.get(BASE + '/' + new['id']).json()['project'] == new
    (item,) = shelf(client, new['id'])['items']
    assert (item['paper_id'], item['note'], item['reading_status']) == (PAPER, '只复制这篇的备注', 'read')
    new_direction = client.get(BASE + '/' + new['id'] + '/directions').json()['active']
    assert new_direction['version'] == 1
    assert new_direction['body'] == dict(active, directions=active['directions'][:1])
    assert client.get(PROJECT + '/directions').json()['active']['body'] == active
    assert client.get(PROJECT).json()['project'] == source
    for actual, original in zip(shelf(client)['items'], source_shelf['items'], strict=True):
        assert {k: actual[k] for k in ('paper_id', 'note', 'reading_status')} == {
            k: original[k] for k in ('paper_id', 'note', 'reading_status')}
    assert client.patch(BASE + '/' + new['id'], json=dict(revision=new['revision'], title='改名')).status_code == 200
    replay = client.post(PROJECT + '/fork', json=body)
    assert replay.status_code == 200 and replay.json() == dict(first, replayed=True)
    assert client.post(PROJECT + '/fork', json=dict(body, title='另一份')).status_code == 409
    assert client.post(BASE + '/' + OTHER + '/fork', json=body).status_code == 409
    assert len(client.get(BASE).json()['projects']) == 3


def test_fork_copy_all_inherits_stage_and_failed_direction_write_leaves_no_partial_project(workspace):
    client, root = workspace
    active = prepare_source(client)
    body = dict(request_id='f' * 32, title='Paper 2', objective='复现对照', copy_all_papers=True,
                copy_active_directions=True)
    with closing(sqlite3.connect(root / 'research_projects.db')) as conn, conn:
        conn.execute(f"""CREATE TRIGGER reject_fork_direction BEFORE INSERT ON project_directions
                         WHEN NEW.project_id='{body['request_id']}'
                         BEGIN SELECT RAISE(ABORT,'direction rejected'); END""")
    assert client.post(PROJECT + '/fork', json=body).status_code == 503
    pid = body['request_id']
    assert client.get(BASE + '/' + pid).status_code == 404
    with closing(sqlite3.connect(root / 'research_projects.db')) as conn, conn:
        assert conn.execute('SELECT count(*) FROM project_papers WHERE project_id=?', (pid,)).fetchone()[0] == 0
        conn.execute('DROP TRIGGER reject_fork_direction')
    result = client.post(PROJECT + '/fork', json=body)
    assert result.status_code == 201, result.text
    assert result.json()['project']['stage'] == 'experiment'
    assert result.json()['copied_papers'] == 2 and result.json()['copied_directions'] == 2
    direction = client.get(BASE + '/' + pid + '/directions').json()['active']
    assert direction['version'] == 1 and direction['body'] == active
    empty = client.post(PROJECT + '/fork', json=dict(body, request_id='e' * 32, paper_ids=[], direction_tags=[]))
    assert empty.status_code == 201 and empty.json()['copied_papers'] == empty.json()['copied_directions'] == 0


def test_fork_copies_current_active_version_without_recovering_source_generation(workspace):
    client, root = workspace
    active = prepare_source(client)
    updated = dict(active, directions=[dict(active['directions'][0], tag='new-focus')])
    drafted = client.post(PROJECT + '/directions/draft', json=dict(
        mode='manual', request_id='4' * 32, body=updated))
    assert drafted.status_code == 201, drafted.text
    confirmed = client.post(PROJECT + '/directions/2/confirm', json=dict(revision=4))
    assert confirmed.status_code == 200, confirmed.text
    current_body = confirmed.json()['direction']['body']
    with closing(sqlite3.connect(root / 'research_projects.db')) as conn, conn:
        conn.execute('INSERT INTO project_directions VALUES (?,?,?,?,?,?,?,?,?)',
                     (PID, 3, 'generating', '{}', 'ai', '{}', '', 1, None))

    body = dict(request_id='f' * 32, title='分拆研究', objective='复现新方向', copy_active_directions=True)
    response = client.post(PROJECT + '/fork', json=body)
    assert response.status_code == 201, response.text
    assert response.json()['copied_directions'] == 1
    with closing(sqlite3.connect(root / 'research_projects.db')) as conn:
        assert conn.execute('SELECT status FROM project_directions WHERE project_id=? ORDER BY version',
                            (PID,)).fetchall() == [('superseded',), ('active',), ('generating',)]
    copied = client.get(BASE + '/' + body['request_id'] + '/directions').json()['active']
    assert copied['version'] == 1 and copied['body'] == current_body
    assert copied['origin'] == dict(source_project_id=PID, source_direction_version=2)


def test_new_routes_are_wired_into_full_application(workspace):
    from app.backend.server import create_app

    paths = {getattr(route, 'path', None) for route in create_app().routes}
    assert {'/api/research-projects/{project_id}/fork',
            '/api/research-projects/{project_id}/fork-suggest',
            '/api/research-projects/{project_id}/papers/batch'} <= paths
