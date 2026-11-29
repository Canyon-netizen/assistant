"""首页各栏在临时数据根中读取真实账本，异常只影响所属栏或来源。"""
import json
import time
from contextlib import closing
from datetime import datetime
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import home_today as home
from app.backend.paper_scans import ScanService
from app.backend.tasks import TaskStore
from mcp_server.state import add_feedback, connect_state
from workflows.history import RunHistory


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    (tmp_path / 'router').mkdir()
    (tmp_path / 'router' / 'config.json').write_text('{}', encoding='utf-8')
    app = FastAPI()
    home.register_home_routes(app)
    with TestClient(app) as client:
        yield client, tmp_path


def _get(client):
    response = client.get('/api/home/today')
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['status'] == 'ok'
    assert datetime.fromisoformat(result['generated_at']).tzinfo is not None
    return result


def _paper(key, **changes):
    return {'id': 'arxiv:' + key, 'title': key, 'url': 'https://arxiv.org/abs/' + key,
            'sub': '方向', 'tier': 'deep', 'analysis': {'why': '依据', 'relevance': '高度相关'}, **changes}


@pytest.mark.parametrize('column', ['must_read', 'waiting', 'in_progress', 'blog_picks'])
def test_columns_fail_independently(setup, monkeypatch, column):
    client, _ = setup
    monkeypatch.setattr(home, '_' + column, Mock(side_effect=RuntimeError('该栏坏了')))
    result = _get(client)
    for name in ('must_read', 'waiting', 'in_progress', 'blog_picks'):
        assert result[name]['status'] == ('unavailable' if name == column else 'ok')
    assert result[column]['reason'] == 'RuntimeError: 该栏坏了'
    assert result[column]['items'] == []
    assert 'data_date' in result['must_read']


def test_must_read_filters_before_limit_and_keeps_old_scans(setup, monkeypatch):
    client, root = setup
    papers = [_paper(str(i)) for i in range(10)]
    papers[3].pop('tier')
    papers[8]['tier'] = 'quick'
    papers[9].pop('tier')
    papers[9]['analysis'] = None
    papers[4].update(published='2026-11-27', version=2, reading_depth='abstract_only')
    monkeypatch.setattr(home.daily_papers, 'load_result', Mock(return_value={
        'status': 'ok', 'date': '2026-11-27', 'papers': papers}))
    with closing(connect_state(root / 'assistant_state.db')) as conn:
        for key, state in [('0', 'read'), ('1', 'hidden'), ('2', 'not_interested'), ('3', 'saved')]:
            add_feedback(conn, key, state)
        add_feedback(conn, '4', 'read')
        add_feedback(conn, '4', 'read', on=False)
    col = _get(client)['must_read']
    assert col['status'] == 'ok' and col['reason'] == '' and col['data_date'] == '2026-11-27'
    assert [p['id'] for p in col['items']] == ['arxiv:' + str(i) for i in range(3, 8)]
    assert col['items'][0] == {'id': 'arxiv:3', 'title': '3', 'url': 'https://arxiv.org/abs/3',
                               'sub': '方向', 'why': '依据', 'tier': None,
                               'published': None, 'version': None, 'reading_depth': None}
    assert col['items'][1]['version'] == 2
    assert col['items'][1]['published'] == '2026-11-27'
    assert col['items'][1]['reading_depth'] == 'abstract_only'


def test_old_scan_relevance_fallback_only_applies_without_tier(setup, monkeypatch):
    client, _ = setup
    legacy = _paper('legacy')
    legacy.pop('tier')
    irrelevant = _paper('irrelevant', analysis={'relevance': '部分相关'})
    irrelevant.pop('tier')
    monkeypatch.setattr(home.daily_papers, 'load_result', Mock(return_value={
        'papers': [_paper('quick', tier='quick'), _paper('no-tier-value', tier=None),
                   irrelevant, legacy, _paper('deep', analysis=None)]}))
    items = _get(client)['must_read']['items']
    assert [p['id'] for p in items] == ['arxiv:legacy', 'arxiv:deep']
    assert items[1]['why'] is None


def test_unreadable_scan_only_breaks_must_read(setup):
    client, _ = setup
    home.daily_papers.store_path().write_text('{broken json', encoding='utf-8')
    result = _get(client)
    assert result['must_read']['status'] == 'unavailable'
    assert 'JSONDecodeError:' in result['must_read']['reason']
    assert result['waiting']['status'] == result['in_progress']['status'] == 'ok'


@pytest.mark.parametrize('corrupt', [False, True])
def test_feedback_unavailable_keeps_papers_and_does_not_create_db(setup, monkeypatch, corrupt):
    client, root = setup
    path = root / 'assistant_state.db'
    if corrupt:
        path.write_bytes(b'not sqlite')
    monkeypatch.setattr(home.daily_papers, 'load_result', Mock(return_value={
        'date': '2026-11-27', 'papers': [_paper('p')]}))
    col = _get(client)['must_read']
    assert col['status'] == 'ok' and len(col['items']) == 1
    assert '未按反馈过滤：' in col['reason']
    assert path.exists() is corrupt


def test_never_scanned_is_explicit_and_creates_no_databases(setup):
    client, root = setup
    before = sorted(p.relative_to(root) for p in root.rglob('*'))
    result = _get(client)
    assert result['must_read'] == {'status': 'ok', 'reason': '还没有跑过每日扫描',
                                   'items': [], 'data_date': None}
    assert result['waiting']['sources'] == {'router': 'ok', 'tasks': 'ok'}
    assert result['in_progress']['items'] == []
    assert result['blog_picks'] == {'status': 'ok', 'reason': '尚未扫描科研博客', 'items': []}
    assert sorted(p.relative_to(root) for p in root.rglob('*')) == before


def test_blog_picks_passes_read_only_limit(setup, monkeypatch):
    from app.backend import blog_api

    client, _ = setup
    recommendations = {'status': 'ok', 'reason': '', 'items': [{'title': '博客文章'}]}
    recommend = Mock(return_value=recommendations)
    monkeypatch.setattr(blog_api, 'recommend_blog_posts', recommend)
    assert _get(client)['blog_picks'] == recommendations
    recommend.assert_called_once_with(limit=4, read_only=True)


def test_router_missing_is_not_configured_and_keeps_task_reminders(setup, monkeypatch):
    client, root = setup
    (root / 'router' / 'config.json').unlink()
    monkeypatch.setattr(home, 'load_config', Mock(side_effect=AssertionError('缺配置不能调用默认配置')))
    TaskStore().create({'title': '逾期任务', 'due_at': time.time() - 100})
    col = _get(client)['waiting']
    assert col['status'] == 'not_configured'
    assert col['sources'] == {'router': 'not_configured', 'tasks': 'ok'}
    assert col['reason'] and col['items'][0]['ask'] == '已逾期'


@pytest.mark.parametrize('error_at', ['load_config', 'collect'])
def test_router_failure_keeps_tasks(setup, monkeypatch, error_at):
    client, _ = setup
    TaskStore().create({'title': '任务', 'due_at': time.time() - 100})
    monkeypatch.setattr(home, error_at, Mock(side_effect=ValueError('坏配置或坏面板')))
    result = _get(client)
    assert result['waiting']['status'] == 'unavailable'
    assert result['waiting']['sources'] == {'router': 'unavailable', 'tasks': 'ok'}
    assert result['waiting']['items'][0]['title'] == '任务'
    assert 'ValueError: 坏配置或坏面板' in result['waiting']['reason']
    assert result['must_read']['status'] == result['in_progress']['status'] == 'ok'


def test_status_fixed_lines_and_unreadable_file(setup):
    client, root = setup
    task = root / '研究甲'
    missing = root / '研究乙'
    task.mkdir()
    missing.mkdir()
    (task / 'STATUS.md').write_text('更新：2026-11-26\n## 4 等待\n'
                                   '- 在等我决定：选基线\n- 在等我决定：选数据\n'
                                   '## 5 后续\n- 在等我决定：不能混入\n', encoding='utf-8')
    (root / 'router' / 'config.json').write_text(json.dumps({
        'task_status': {'task_dirs': [str(task), str(missing)]}}), encoding='utf-8')
    items = _get(client)['waiting']['items']
    assert items == [
        {'title': '研究甲', 'from': 'STATUS 第 4 节', 'ask': '选基线', 'since': '2026-11-26'},
        {'title': '研究甲', 'from': 'STATUS 第 4 节', 'ask': '选数据', 'since': '2026-11-26'},
        {'title': '研究乙', 'from': 'STATUS 第 4 节', 'ask': '读不到：没有 STATUS.md', 'since': None}]


def test_gate_and_task_failure_keep_router_item(setup, monkeypatch):
    client, root = setup
    monkeypatch.setattr(home, 'collect', Mock(return_value={'items': [
        {'kind': 'gate', 'title': '文献课题', 'question': '执行第二步？', 'since': '2026-11-25'}]}))
    (root / 'tasks.db').write_bytes(b'broken database')
    result = _get(client)
    assert result['waiting']['status'] == 'unavailable'
    assert result['waiting']['sources'] == {'router': 'ok', 'tasks': 'unavailable'}
    assert result['waiting']['items'] == [
        {'title': '文献课题', 'from': '路由器闸门', 'ask': '执行第二步？', 'since': '2026-11-25'}]
    assert result['in_progress']['status'] == 'unavailable'
    assert result['must_read']['status'] == 'ok'


def test_reminders_include_overdue_and_upcoming_only(setup):
    client, _ = setup
    now = time.time()
    store = TaskStore()
    store.create({'title': '过期', 'due_at': now - 100})
    store.create({'title': '将到', 'due_at': now + 600, 'remind_before_minutes': 60})
    store.create({'title': '远期', 'due_at': now + 86400})
    store.create({'title': '完成', 'due_at': now - 100, 'status': 'completed'})
    items = _get(client)['waiting']['items']
    assert [(p['title'], p['ask']) for p in items] == [('过期', '已逾期'), ('将到', '即将到期')]
    assert [datetime.fromisoformat(p['since']).timestamp() for p in items] == pytest.approx(
        [now - 100, now + 600], abs=0.000001, rel=0)


def _running_scan():
    # 只写隔离夹具，不启动线程或联网；完整形状仍由 ScanService.read 校验。
    job = {'id': 'a' * 32, 'request_id': 'b' * 32, 'state': 'running', 'phase': 'analyzing',
           'analyze': True, 'force': True, 'completed': 0, 'total': 1, 'paper_count': 0,
           'reason': '测试运行中', 'source': 'manual', 'current_subscription': ''}
    with closing(ScanService()._connect()) as conn:
        conn.execute('INSERT INTO paper_scans VALUES (?,?,?,?,?)',
                     (job['id'], job['request_id'], time.time(), job['state'], json.dumps(job)))
        conn.commit()


def test_in_progress_three_sources_limit_and_no_writes(setup):
    client, root = setup
    TaskStore().create({'title': '正在研究', 'due_at': time.time() - 100, 'status': 'in_progress'})
    TaskStore().create({'title': '待办', 'due_at': time.time() + 86400})
    history = RunHistory()
    for i in range(12):
        history.start('流程' + str(i)).begin()
    history.start('尚未运行')
    _running_scan()
    before = {p: p.read_bytes() for p in root.rglob('*.db')}
    result = _get(client)
    items = result['in_progress']['items']
    assert items[0] == {'title': '正在研究', 'where': '任务', 'state': '进行中'}
    workflows = [p for p in items if p['where'] == '研究流程']
    assert len(workflows) == 10 and all(p['state'] == '执行中' for p in workflows)
    assert items[-1] == {'title': '每日论文扫描', 'where': '每日发现', 'state': '运行中'}
    assert all(set(p) == {'title', 'where', 'state'} for p in items)
    assert 'executor' not in json.dumps(result) and 'cost' not in json.dumps(result)
    assert {p: p.read_bytes() for p in root.rglob('*.db')} == before
    assert ScanService(read_only=True).read()['job']['state'] == 'running'


@pytest.mark.parametrize('source', ['workflow_history.db', 'paper_scans.db'])
def test_progress_store_corruption_only_breaks_progress(setup, source):
    client, root = setup
    (root / source).write_bytes(b'broken database')
    result = _get(client)
    assert result['in_progress']['status'] == 'unavailable'
    assert result['must_read']['status'] == result['waiting']['status'] == 'ok'


def test_unavailable_outweighs_not_configured(setup):
    client, root = setup
    (root / 'router' / 'config.json').unlink()
    (root / 'tasks.db').write_bytes(b'broken database')
    col = _get(client)['waiting']
    assert col['status'] == 'unavailable'
    assert col['sources'] == {'router': 'not_configured', 'tasks': 'unavailable'}
    assert '路由器' in col['reason'] and '任务提醒' in col['reason']


def test_missing_data_root_is_not_created(setup, monkeypatch):
    client, root = setup
    absent = root / 'absent'
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(absent))
    _get(client)
    assert not absent.exists()
