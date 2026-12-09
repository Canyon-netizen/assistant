"""无方向时逐字段兼容；方向、显式配置与实际抓取接线。"""
import json
import threading
from contextlib import closing
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import daily_papers
from app.backend.paper_subscriptions import SubscriptionStore, SubscriptionConflict, register_subscription_routes
from app.backend.research_projects import ProjectStore
from app.backend.project_directions import DirectionStore
from core.directions import active_profiles, active_versions, to_subscription
from recommend.profiles import load_profiles
from skills.research import arxiv_daily as ad


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.delenv('ARXIV_DAILY_CONFIG', raising=False)
    monkeypatch.setenv('C8_SCHEDULER_ENABLED', '0')
    monkeypatch.setattr(ad, '_migrate_legacy_once', Mock(return_value=None))
    lane = dict(lane_id='old/k1', kind='keyword', query_en='old query', requirement='old need')
    config = dict(version=1, subscriptions={
        'old':dict(name='old', keywords='old query', categories=['cs.LG'], max_results=7,
                   enabled=True, profile=dict(description='old description', lanes=[lane])),
        'paused':dict(name='paused', keywords='paused query', categories=[], max_results=5, enabled=False)},
        seen={'old':['2501.00001']})
    path = tmp_path/'arxiv_daily.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    return path, config


def activate(*, confirm=True):
    pid = 'a'*32
    projects = ProjectStore()
    projects.create(dict(title='方向课题', objective='目标', request_id=pid))
    store = DirectionStore(projects)
    store.create_draft(pid, dict(directions=[dict(tag='new', description='new description', categories=['cs.AI'],
                                                lanes=[dict(query_en='new query', requirement='new need')], exclude=[])]),
                       source='user', request_id='b'*32)
    if confirm:
        store.confirm(pid, 1, 1)


@pytest.mark.parametrize('project_state', ['absent','draft','archived'])
def test_no_direction_exact_old_payloads(setup, project_state):
    path, config = setup
    if project_state == 'draft':
        activate(confirm=False)
    elif project_state == 'archived':
        activate()
        ProjectStore().update('a'*32, dict(status='archived', revision=2))
    assert daily_papers.load_subscriptions() == [
        dict(name='old', keywords='old query', categories=['cs.LG'], max_results=7, enabled=True),
        dict(name='paused', keywords='paused query', categories=[], max_results=5, enabled=False)]
    assert load_profiles() == [dict(tag='old', description='old description', categories=['cs.LG'],
                                    lanes=config['subscriptions']['old']['profile']['lanes'])]
    assert SubscriptionStore().read() == SubscriptionStore(path).read()
    assert set(SubscriptionStore().read()) == {'status','revision','subscriptions','active_count','notice'}
    before = path.read_bytes()
    assert 'managed_by' not in SubscriptionStore().read()
    assert path.read_bytes() == before


def test_active_sources_and_explicit_paths_and_env_escape(setup, monkeypatch):
    path, config = setup
    old_scan = daily_papers.load_subscriptions(path)
    old_profiles = load_profiles(path)
    old_payload = SubscriptionStore(path).read()
    activate()
    profile = active_profiles()[0]
    assert daily_papers.load_subscriptions() == [to_subscription(profile)]
    assert load_profiles() == [{key:profile[key] for key in ('tag','description','categories','lanes')}]
    payload = SubscriptionStore().read()
    assert payload['managed_by'] == 'projects' and payload['subscriptions'] == [to_subscription(profile)]
    assert payload['direction_projects'] == [dict(project_id='a'*32, title='方向课题', version=1)]
    assert daily_papers.load_subscriptions(path) == old_scan
    assert load_profiles(path) == old_profiles
    assert SubscriptionStore(path).read() == old_payload
    monkeypatch.setenv('ARXIV_DAILY_CONFIG', str(path))
    assert daily_papers.load_subscriptions() == old_scan
    assert load_profiles() == old_profiles
    assert SubscriptionStore().read() == old_payload


def test_save_blocked_with_active_directions_and_explicit_save_unchanged(setup):
    path, config = setup
    baseline = SubscriptionStore(path).read()
    request = dict(config['subscriptions']['old'])
    request.pop('profile')
    request['revision'] = baseline['revision']
    activate()
    original = path.read_bytes()
    with pytest.raises(SubscriptionConflict, match='方向已由课题管理'):
        SubscriptionStore().save('old', request)
    app = FastAPI()
    register_subscription_routes(app)
    with TestClient(app) as client:
        assert client.put('/api/proactive/paper-subscriptions/old', json=request).status_code == 409
    assert path.read_bytes() == original
    assert SubscriptionStore(path).save('old', request)['subscriptions'][0]['keywords'] == 'old query'


def test_scan_uses_direction_queries_records_versions_and_preserves_config(setup, monkeypatch):
    path, config = setup
    activate()
    fetch = Mock(return_value=([dict(arxiv_id='2611.00001', title='new paper', summary='abstract')], []))
    monkeypatch.setattr(ad, 'fetch_new_detailed', fetch)
    old_run = Mock(side_effect=AssertionError('方向不得按名称回读旧订阅'))
    monkeypatch.setattr(ad, 'run', old_run)
    result = daily_papers.scan_once(force=True, analyze=False)
    assert result['status'] == 'ok' and result['direction_versions'] == {'a'*32:1}
    assert fetch.call_args.args[0]['keywords'] == ['new query']
    assert result['papers'][0]['sub'] == 'new'
    after = ad._load(path)
    assert after['subscriptions'] == config['subscriptions']
    assert after['seen']['new'] == ['2611.00001'] and after['seen']['old'] == ['2501.00001']
    old_run.assert_not_called()


@pytest.mark.parametrize('preserve_profile', [False, True])
def test_legacy_profile_scan_uses_digest_without_direction_versions(setup, monkeypatch, preserve_profile):
    from core import directions
    path, config = setup
    assert 'profile' in ad._load(path)['subscriptions']['old']
    assert active_profiles() == [] and daily_papers._recommend_switch(None) is None
    monkeypatch.setattr(directions, 'active_versions',
                        Mock(side_effect=AssertionError('旧订阅扫描不得检查方向版本')))
    if preserve_profile:
        # 订阅列表保留 profile 时也不能拿字段形状反推方向模式。
        monkeypatch.setattr(daily_papers, 'load_subscriptions',
                            Mock(return_value=list(config['subscriptions'].values())))
    run = Mock(return_value=dict(papers=[], new_count=0, fetched_count=0))
    direction_digest = Mock(side_effect=AssertionError('旧订阅不得走方向抓取'))
    monkeypatch.setattr(ad, 'run', run)
    monkeypatch.setattr(daily_papers, '_direction_digest', direction_digest)
    result = daily_papers.scan_once(force=True, analyze=False)
    assert result['status'] == 'no_new' and 'direction_versions' not in result
    run.assert_called_once_with(action='digest', name='old', config_path=None, max_results=7, mark_seen=False)
    direction_digest.assert_not_called()


def test_direction_scan_uses_direction_digest_without_legacy_run(setup, monkeypatch):
    activate()
    direction_digest = Mock(return_value=dict(papers=[], new_count=0, fetched_count=0))
    run = Mock(side_effect=AssertionError('方向模式不得走旧订阅抓取'))
    monkeypatch.setattr(daily_papers, '_direction_digest', direction_digest)
    monkeypatch.setattr(ad, 'run', run)
    monkeypatch.setattr(daily_papers, 'load_subscriptions', Mock(side_effect=AssertionError('方向订阅须由画像生成')))
    result = daily_papers.scan_once(force=True, analyze=False)
    assert result['status'] == 'no_new' and result['direction_versions'] == {'a'*32:1}
    direction_digest.assert_called_once_with(to_subscription(active_profiles()[0]))
    run.assert_not_called()


def test_direction_scan_rejects_version_change_during_read(setup, monkeypatch):
    from core import directions
    activate()
    monkeypatch.setattr(directions, 'active_versions', Mock(side_effect=[{'a'*32:1}, {'a'*32:2}]))
    run = Mock()
    direction_digest = Mock()
    monkeypatch.setattr(ad, 'run', run)
    monkeypatch.setattr(daily_papers, '_direction_digest', direction_digest)
    result = daily_papers.scan_once(force=True, analyze=False)
    assert result['status'] == 'error' and '方向在读取期间已变化' in result['reason']
    assert 'direction_versions' not in result
    run.assert_not_called()
    direction_digest.assert_not_called()


@pytest.mark.parametrize('bad_body', ['{bad json', '{"directions": []}'])
def test_invalid_active_direction_row_is_skipped_with_warning(setup, caplog, bad_body):
    activate()
    projects = ProjectStore()
    good_pid = 'c'*32
    projects.create(dict(title='有效课题', objective='目标', request_id=good_pid))
    store = DirectionStore(projects)
    body = store.get('a'*32, 1)['body']
    store.create_draft(good_pid, body, source='user', request_id='d'*32)
    store.confirm(good_pid, 1, 1)
    with projects.connection() as conn:
        conn.execute('UPDATE project_directions SET body=? WHERE project_id=?', (bad_body, 'a'*32))
    with caplog.at_level('WARNING', logger='core.directions'):
        profiles = active_profiles()
        versions = active_versions()
        payload = SubscriptionStore().read()
    assert len(profiles) == 1 and profiles[0]['project_id'] == good_pid
    assert profiles[0]['tag'] == 'new' and versions == {good_pid:1}
    assert payload['direction_projects'] == [dict(project_id=good_pid, title='有效课题', version=1)]
    assert any(record.name == 'core.directions' and record.levelname == 'WARNING'
               and 'a'*32 in record.getMessage() and 'version=1' in record.getMessage()
               for record in caplog.records)


def test_post_scan_ingest_reads_project_subscriptions(setup, monkeypatch):
    from app.backend import arxiv_pull_api
    activate()
    start = Mock(return_value={'status':'running'})
    monkeypatch.setattr(arxiv_pull_api, 'start_many', start)
    monkeypatch.setattr(arxiv_pull_api, '_seen_history_excluding', Mock(return_value=[]))
    arxiv_pull_api.start_from_scan({'papers':[{'id':'arxiv:2611.00001'}]})
    assert start.call_args.args[0][0]['keywords'] == ['new query']


@pytest.mark.parametrize('use_directions,explicit', [(False,False), (True,False), (True,True)])
def test_recommend_run_records_only_used_direction_versions(setup, use_directions, explicit):
    from recommend.pipeline import run_day
    from recommend.state import get_run, open_state
    path, config = setup
    if use_directions:
        activate()
    stop = threading.Event()
    stop.set()  # 在画像快照落盘后停止，完全不触发候选池网络或模型。
    result = run_day('2026-11-26', data_dir=path.parent, client=Mock(model='test'), budget_tokens=100,
                     config_path=path if explicit else None, stop_event=stop)
    with closing(open_state(path.parent/'assistant_state.db')) as conn:
        record = get_run(conn, result['recommend_run_id'])
    expected = use_directions and not explicit
    assert ('direction_versions' in record['config_json']) is expected
    assert ('direction_versions' in result) is expected
    assert record['config_json']['profiles'][0]['tag'] == ('new' if expected else 'old')
    if expected:
        assert record['config_json']['direction_versions'] == {'a'*32:1}


def test_recommend_scan_preserves_explicit_environment_config(setup, monkeypatch):
    from recommend import pipeline
    path, config = setup
    alternate = path.parent/'alternate.json'
    alternate.write_text(json.dumps(dict(config, recommend={'enabled':True})), encoding='utf-8')
    monkeypatch.setenv('ARXIV_DAILY_CONFIG', str(alternate))
    run = Mock(return_value={'status':'no_new', 'papers':[]})
    monkeypatch.setattr(pipeline, 'run_day', run)
    daily_papers.scan_once(force=True, llm_client=Mock(), analyze=False)
    assert run.call_args.kwargs['config_path'] == alternate
