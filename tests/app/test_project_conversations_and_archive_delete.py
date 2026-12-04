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


def test_project_pin_ordering_and_chat_activity_refresh(setup):
    import time
    client, store = setup
    p1 = client.post(PROJECTS, json=dict(request_id='a' * 32, title='项目甲')).json()['project']
    time.sleep(0.01)
    p2 = client.post(PROJECTS, json=dict(request_id='b' * 32, title='项目乙')).json()['project']
    time.sleep(0.01)
    p3 = client.post(PROJECTS, json=dict(request_id='c' * 32, title='项目丙')).json()['project']

    # 默认按最近活跃倒序
    listed = [p['id'] for p in client.get(PROJECTS).json()['projects']]
    assert listed == [p3['id'], p2['id'], p1['id']]

    # 置顶项目甲 -> 立即排在最前，且保留原 updated_at
    pinned = client.patch(f"{PROJECTS}/{p1['id']}", json=dict(revision=p1['revision'], pinned=True)).json()['project']
    assert pinned['pinned'] is True and pinned['pinned_at'] > 0
    assert [p['id'] for p in client.get(PROJECTS).json()['projects']] == [p1['id'], p3['id'], p2['id']]

    # 在项目乙下新建课题会话并发送首条用户消息 -> 刷新项目乙活跃排序，且默认「课题 ·」标题更新为首句摘要
    time.sleep(0.01)
    created = client.post(API, json=dict(project_id=p2['id'], request_id='d' * 32)).json()['session']
    assert created['title'] == '课题 · 项目乙'
    updated_sess = store.append_message(created['id'], 'user', '设计一组同预算消融实验对比表')
    assert updated_sess['title'] == '设计一组同预算消融实验对比表'
    assert [p['id'] for p in client.get(PROJECTS).json()['projects']] == [p1['id'], p2['id'], p3['id']]

    # 取消置顶项目甲 -> 按活跃度回位
    unpinned = client.patch(f"{PROJECTS}/{p1['id']}", json=dict(revision=pinned['revision'], pinned=False)).json()['project']
    assert unpinned['pinned'] is False and unpinned['pinned_at'] == 0.0
    assert [p['id'] for p in client.get(PROJECTS).json()['projects']] == [p2['id'], p3['id'], p1['id']]


def test_session_pin_pagination_filters_and_batch_operations(setup):
    client, store = setup
    p1 = client.post(PROJECTS, json=dict(request_id='e' * 32, title='目标项目')).json()['project']
    s_empty_1 = store.create(title='新会话')
    s_empty_2 = store.create(title='新会话')
    s_free_1 = historical(store, '独立讨论一', '问题一')
    s_free_2 = historical(store, '独立讨论二', '问题二')
    s_proj = historical(store, '项目讨论', '内容')
    store.set_project(s_proj['id'], p1)

    # 置顶独立讨论一 -> 排在最前
    pin_resp = client.patch(f"{API}/{s_free_1['id']}/pin", json={'pinned': True})
    assert pin_resp.status_code == 200 and pin_resp.json()['session']['pinned'] is True
    assert client.patch(f"{API}/{s_free_1['id']}/pin", json={'pinned': 'yes'}).status_code == 422

    # 分页、总数、空会话计数、按项目与未归类过滤
    page1 = client.get(API, params={'limit': 2, 'offset': 0}).json()
    assert page1['total'] == 5 and page1['has_more'] is True and page1['empty_count'] == 2
    assert page1['sessions'][0]['id'] == s_free_1['id'] and page1['sessions'][0]['pinned'] is True
    proj_only = client.get(API, params={'project_id': p1['id']}).json()
    assert [s['id'] for s in proj_only['sessions']] == [s_proj['id']]
    unassigned_only = client.get(API, params={'unassigned': 'true'}).json()
    assert s_proj['id'] not in {s['id'] for s in unassigned_only['sessions']}

    # 批量归类（assignments 与 session_ids 两种模式）
    r_assign = client.post(f"{API}/batch-assign", json={
        'assignments': [{'session_id': s_free_1['id'], 'project_id': p1['id']}],
    })
    assert r_assign.status_code == 200 and r_assign.json()['updated_count'] == 1
    assert store.load(s_free_1['id'])['research_project']['id'] == p1['id']

    r_unassign = client.post(f"{API}/batch-assign", json={'session_ids': [s_free_1['id']], 'project_id': ''})
    assert r_unassign.status_code == 200 and 'research_project' not in store.load(s_free_1['id'])

    # 清理空会话：先预览后执行（排除其中一条）
    preview = client.post(f"{API}/cleanup-empty", json={'dry_run': True, 'exclude_ids': [s_empty_2['id']]}).json()
    assert preview['empty_count'] == 1 and preview['deleted_count'] == 0
    cleaned = client.post(f"{API}/cleanup-empty", json={'dry_run': False, 'exclude_ids': [s_empty_2['id']]}).json()
    assert cleaned['deleted_count'] == 1 and store.load(s_empty_1['id']) is None and store.load(s_empty_2['id']) is not None

    # 批量删除
    del_resp = client.post(f"{API}/batch-delete", json={'session_ids': [s_free_2['id'], s_empty_2['id']]})
    assert del_resp.status_code == 200 and del_resp.json()['deleted_count'] == 2
    assert store.load(s_free_2['id']) is None and store.load(s_empty_2['id']) is None
