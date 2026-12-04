"""对话归属、保守分类与归档删除的真实落盘回归。"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import research_projects, session

API = '/api/chat/sessions'
PROJECTS = '/api/research-projects'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path / 'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG', str(tmp_path / 'arxiv.json'))
    monkeypatch.setenv('C8_SCHEDULER_ENABLED', '0')
    store = session.SessionStore(tmp_path / 'sessions')
    monkeypatch.setattr(session, '_store', store)
    app = FastAPI()
    research_projects.register_research_project_routes(app)
    session.register_session_routes(app)
    with TestClient(app) as client:
        yield client, store


def project(client, number=1, **fields):
    response = client.post(PROJECTS, json=dict(request_id=f'{number:032x}',
                          title='coding world model', objective='预测代码执行轨迹', **fields))
    assert response.status_code == 201, response.text
    return response.json()['project']


def historical(store, title, body=''):
    item = store.create(title)
    item['messages'] = [{'role': 'user', 'content': body}]
    item['updated_at'] = '2020-01-01T00:00:00'
    assert store._write_session(item, touch=False)
    return item


def test_archive_delete_preserves_conversations_and_cleans_receipts(setup):
    client, store = setup
    p = project(client)
    item = historical(store, '历史正文', '正文不能丢失')
    store.set_project(item['id'], p)
    url = PROJECTS + '/' + p['id']
    assert client.delete(url).status_code == 409
    assert client.patch(url, json={'revision': 1, 'status': 'archived'}).status_code == 200
    with research_projects.ProjectStore().connection() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS project_fork_receipts (project_id TEXT, receipt TEXT)')
        conn.execute('INSERT INTO project_fork_receipts VALUES (?, ?)', (p['id'], 'receipt'))
    assert client.delete(url + '?revision=1').status_code == 409
    assert client.delete(url + '?revision=2').status_code == 200
    with research_projects.ProjectStore().connection() as conn:
        assert conn.execute('SELECT count(*) FROM project_fork_receipts').fetchone()[0] == 0
    assert store.load(item['id'])['messages'] == item['messages']
    assert (store.dir / (item['id'] + '.json')).exists()
    assert client.get(API).status_code == 200


def test_binding_move_unbind_and_validation(setup):
    client, store = setup
    p, other = project(client), project(client, 2)
    item = historical(store, '普通会话')
    url = API + '/' + item['id'] + '/project'
    for target in (p, other):
        response = client.patch(url, json={'project_id': target['id']})
        assert response.status_code == 200
        saved = session.SessionStore(store.dir).load(item['id'])
        assert saved['research_project']['id'] == target['id']
        assert saved['updated_at'] == item['updated_at']
        assert client.get(API).json()['sessions'][0]['project_id'] == target['id']
    for empty in ('', None):
        assert client.patch(url, json={'project_id': empty}).status_code == 200
        assert 'research_project' not in store.load(item['id'])
    assert client.patch(PROJECTS + '/' + p['id'], json={'revision': 1, 'status': 'archived'}).status_code == 200
    assert client.patch(url, json={'project_id': p['id']}).status_code == 409
    assert client.patch(url, json={'project_id': 'f' * 32}).status_code == 404
    assert client.patch(API + '/missing/project', json={'project_id': other['id']}).status_code == 404
    for value in ('bad', 'A' * 32, 42, [], {}):
        assert client.patch(url, json={'project_id': value}).status_code == 422
    assert client.patch(url, json={}).status_code == 422


def test_same_binding_preserves_literature_and_write_semantics(setup):
    client, store = setup
    p = project(client)
    item = historical(store, '文献范围')
    item['research_project'] = dict(id=p['id'], title_at_bind=p['title'], literature={'scope': 'fixed'})
    assert store._write_session(item, touch=False)
    assert store.set_project(item['id'], p)['research_project']['literature'] == {'scope': 'fixed'}
    assert store.set_project(item['id'], None)['updated_at'] == item['updated_at']
    assert store.save(item) and item['updated_at'] != '2020-01-01T00:00:00'
    for invalid in ({'id': 'bad', 'title': '正常'}, {'id': p['id'], 'title': ' '},
                    {'id': p['id'], 'title': 'x' * 121}):
        with pytest.raises(ValueError):
            store.set_project(item['id'], invalid)


def test_classification_preview_persistence_skip_and_ambiguity(setup):
    client, store = setup
    first = project(client)
    second = client.post(PROJECTS, json=dict(request_id='2' * 32, title='FLE → DSP 工厂游戏',
                         objective='规划传送带生产线')).json()['project']
    third = client.post(PROJECTS, json=dict(request_id='3' * 32, title='工程转换',
                        objective='转换布局', workspace_dir=str(store.dir.parent))).json()['project']
    # 直接设置独立的目录特征，避免目录存在性校验影响分类用例。
    projects = [first, second, dict(third, workspace_dir='/work/Mem2Code2Place')]
    items = [historical(store, 'coding world model 推演'),
             historical(store, '讨论工厂游戏', 'DSP 传送带生产线'),
             historical(store, '历史记录', 'Mem2Code2Place 布局转换')]
    historical(store, '你好', '今天天气如何')
    historical(store, 'coding DSP')
    bound = historical(store, 'coding world model')
    store.set_project(bound['id'], second)
    preview = store.auto_classify(projects, dry_run=True)
    assert preview['classified_count'] == 3
    assert preview['skipped_already_bound'] == 1 and preview['unmatched_count'] == 2
    assert all('research_project' not in store.load(i['id']) for i in items)
    result = store.auto_classify(projects)
    assert result['classified_count'] == 3
    for item, p in zip(items, projects):
        saved = store.load(item['id'])
        assert saved['research_project']['id'] == p['id']
        assert saved['updated_at'] == item['updated_at']
    response = client.post(API + '/auto-classify', json={'dry_run': True})
    assert response.status_code == 200 and response.json()['skipped_already_bound'] == 4
    assert client.post(API + '/auto-classify').status_code == 200
    assert store.auto_classify([])['classified_count'] == 0
    assert store.auto_classify([dict(first, status='archived')])['total_scanned'] == 0
    rerun = store.auto_classify(projects, include_bound=True)
    assert rerun['skipped_already_bound'] == 0
    assert store.load(bound['id'])['research_project']['id'] == first['id']


def test_complete_app_route_integrity(setup):
    from app.backend.server import create_app, _assert_route_integrity
    _assert_route_integrity(create_app())


def test_auto_classify_route_preview_then_write(setup):
    client, store = setup
    p = project(client)
    item = historical(store, 'coding world model 历史讨论')
    path = store.dir / (item['id'] + '.json')
    before = path.read_bytes()
    preview = client.post(API + '/auto-classify', json={'dry_run': True}).json()
    assert preview['dry_run'] is True and preview['classified_count'] == 1
    assert preview['classified'][0]['project_id'] == p['id']
    assert path.read_bytes() == before
    written = client.post(API + '/auto-classify', json={'dry_run': False}).json()
    assert written['classified_count'] == 1 and written['dry_run'] is False
    saved = session.SessionStore(store.dir).load(item['id'])
    assert saved['research_project']['id'] == p['id']
    assert saved['updated_at'] == item['updated_at']
    assert saved['messages'] == item['messages']
