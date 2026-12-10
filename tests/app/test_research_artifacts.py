"""从真实账本找回旧产物；文件可用不等于科研验收，坏索引不能冒充空目录。"""
import json
import sqlite3
from pathlib import Path

import pytest
from tests.app.test_research_projects import setup as project_setup, create, task, PID, API
from app.backend.research_artifacts import register_research_artifact_routes, catalog
from app.backend.workflows_api import register_workflow_routes
from app.backend.tasks import TaskStore
from app.backend.task_reviews import TaskReviewStore
from skills.registry import SkillRegistry
from workflows import run_workflow
from workflows.engine import StepRun, WorkflowRun
from workflows.history import RunHistory

CAT='/api/research-artifacts'
OTHER='b'*32

# ⚠⚠ 2026-10-22（清 F811）：参数名 `project_setup` **必须**与 fixture 名一致
#   （pytest 按**参数名**去解析 fixture）⇒ 模块级那份 import 不能删、
#   参数名也不能改 ⇒ 保留这份遮蔽，用 noqa 抑制注释（规则 F811）记下理由。
@pytest.fixture
def setup(project_setup):  # noqa: F811
    client,root=project_setup
    register_research_artifact_routes(client.app);register_workflow_routes(client.app)
    create(client);t=task();client.put(API+'/'+PID+'/tasks',json={'task_id':t['id'],'revision':1})
    return client,root,t

def saved(root,t,rid='old-report',*,status='ok',paths=None):
    if paths is None:
        p=root/'workflow_runs'/rid/'report.md';p.parent.mkdir(parents=True,exist_ok=True);p.write_text('真实测试产物；不代表科研结论。');paths=[str(p)]
    ctx={'id':t['id'],'title':t['title'],'source':None} if t else None
    rec=RunHistory().start('local-report',run_id=rid,**({'task_context':ctx,'task_request_hash':'c'*64} if t else {}))
    steps=[StepRun(id='step-'+str(i),status='ok',output_path=p,accept='passed',accept_declared=True) for i,p in enumerate(paths)]
    rec.update(WorkflowRun(name='local-report',params={},status=status,steps=steps,run_id=rid))
    return rec.payload

def page(client,**query):
    return client.get(CAT,params={'project_id':PID,**query})

def test_actual_report_engine_and_download_survive_newer_failed_run(setup):
    client,root,t=setup
    source=root/'inputs';source.mkdir();source.joinpath('notes.md').write_text('观察笔记，没有实验指标。')
    repo=Path(__file__).resolve().parents[2]
    template=repo/'workflows/templates/experiment_report.yaml'
    rec=RunHistory().start('experiment_report',str(template),'actual-report',task_context={'id':t['id'],'title':t['title'],'source':None},task_request_hash='d'*64)
    run=run_workflow(str(template),params={'result_root':str(source),'title':'产物目录验证'},registry=SkillRegistry.from_dir(str(repo/'skills')),recorder=rec,run_id='actual-report')
    assert run.status=='partial'
    saved(root,t,'later-failed',status='failed',paths=[])
    data=page(client).json();assert data['status']=='ok'
    assert {a['kind'] for a in data['items']}=={'output_path','bundle_path'}
    assert all(a['run_id']=='actual-report' and a['run_status']=='partial' and a['file']['state']=='available' for a in data['items'])
    for a in data['items']:
        response=client.get('/api/workflows/output/download',params={'path':a['path']})
        assert response.status_code==200 and response.content==Path(a['path']).read_bytes()
    assert TaskStore().get(t['id'])['task_status']==t['task_status']
    assert client.get(API+'/'+PID).json()['project']['stage']=='literature'

def test_keyset_pagination_preserves_old_rows_when_new_run_arrives(setup):
    client,root,t=setup
    for i in range(4):saved(root,t,'run-'+str(i))
    first=page(client,limit=1).json();items=list(first['items']);cursor=first['next_cursor'];assert cursor
    saved(root,t,'new-arrival')
    for _ in range(10):
        if not cursor:break
        data=page(client,limit=1,cursor=cursor).json();items+=data['items'];cursor=data['next_cursor']
    assert cursor is None, '分页必须在有限读取内到达末页'
    assert len(items)==4 and len({a['run_id'] for a in items})==4
    assert 'new-arrival' not in {a['run_id'] for a in items}
    assert len(page(client).json()['items'])==5

def test_current_project_scope_cursor_and_archived_read(setup):
    client,root,t=setup;saved(root,t);saved(root,t,'second')
    create(client,OTHER);other=task();client.put(API+'/'+OTHER+'/tasks',json={'task_id':other['id'],'revision':1});saved(root,other,'other-project')
    assert {a['run_id'] for a in page(client).json()['items']}=={'old-report','second'}
    cursor=page(client,limit=1).json()['next_cursor']
    assert client.get(CAT,params={'project_id':OTHER,'cursor':cursor}).status_code==422
    assert client.patch(API+'/'+PID,json={'revision':2,'status':'archived'}).status_code==200
    assert page(client,cursor=cursor).status_code==422
    assert len(page(client).json()['items'])==2

def test_deleted_task_keeps_original_artifacts_unlink_hides_without_deleting(setup):
    client,root,t=setup;run=saved(root,t);path=Path(run['steps'][0]['output_path'])
    TaskStore().delete(t['id']);item=page(client).json()['items'][0]
    assert item['task_title']==t['title'] and item['review']['state']=='unavailable' and '已不存在' in item['review']['reason']
    assert client.request('DELETE',API+'/'+PID+'/tasks',json={'task_id':t['id'],'revision':2}).status_code==200
    assert page(client).json()['items']==[] and path.exists() and RunHistory().get('old-report')['run_id']=='old-report'

@pytest.mark.parametrize('kind,state',[('missing','missing'),('empty','empty'),('outside','unavailable'),('symlink','unavailable'),('directory','unavailable')])
def test_current_file_state_does_not_replace_historical_execution(setup,kind,state):
    client,root,t=setup;p=root/'workflow_runs'/'changed.md';p.parent.mkdir(exist_ok=True)
    if kind=='empty':p.write_text('')
    if kind=='outside':p=root/'private.txt';p.write_text('禁止越界读取')
    if kind=='symlink':outside=root/'outside.txt';outside.write_text('禁止越界读取');p.symlink_to(outside)
    if kind=='directory':p.mkdir()
    saved(root,t,paths=[str(p)]);item=page(client).json()['items'][0]
    assert item['file']['state']==state and item['run_status']=='ok' and item['review']['state']=='none'

@pytest.mark.parametrize('damage',['missing_link','wrong_link','missing_run','bad_json','bad_steps','numeric_path','identity','invalid_id'])
def test_corrupt_history_or_links_are_explicit_failure(setup,damage):
    client,root,t=setup;saved(root,t)
    with sqlite3.connect(root/'workflow_history.db') as conn:
        if damage=='missing_link':conn.execute('DELETE FROM workflow_task_links')
        elif damage=='wrong_link':conn.execute("UPDATE workflow_task_links SET task_id=?",('f'*32,))
        elif damage=='missing_run':conn.execute('DELETE FROM workflow_runs')
        elif damage=='bad_json':conn.execute("UPDATE workflow_runs SET payload='broken'")
        else:
            row=conn.execute('SELECT payload FROM workflow_runs').fetchone();value=json.loads(row[0])
            if damage=='bad_steps':value['steps']={}
            elif damage=='numeric_path':value['steps'][0]['output_path']=7
            elif damage=='invalid_id':
                value['run_id']='../bad'
                conn.execute("UPDATE workflow_runs SET id='../bad'")
                conn.execute("UPDATE workflow_task_links SET run_id='../bad'")
            else:value['run_id']='changed'
            conn.execute('UPDATE workflow_runs SET payload=?',(json.dumps(value),))
    response=page(client);assert response.status_code==503,response.text
    assert '失败' in response.json()['detail']

def test_scoped_catalog_does_not_read_unrelated_corrupt_run(setup):
    client,root,t=setup;saved(root,t)
    other=task();saved(root,other,'other')
    with sqlite3.connect(root/'workflow_history.db') as conn:conn.execute("UPDATE workflow_runs SET payload='broken' WHERE id='other'")
    assert len(page(client).json()['items'])==1
    assert client.get(CAT).status_code==503

def test_unassociated_global_artifact_and_invalid_scope_or_page(setup):
    client,root,t=setup;saved(root,None,'standalone')
    assert page(client).json()['items']==[]
    data=client.get(CAT).json();assert data['project'] is None and data['items'][0]['task_id'] is None
    assert client.get(CAT,params={'project_id':'bad'}).status_code==422
    assert client.get(CAT,params={'project_id':OTHER}).status_code==404
    for query in [{'limit':0},{'limit':21},{'cursor':'bad!'}]:assert page(client,**query).status_code==422
    with pytest.raises(ValueError):catalog(PID,limit=True)

def test_actual_human_review_remains_historical_when_file_changes(setup):
    client,root,t=setup;saved(root,t)
    store=TaskReviewStore();p=store.prepare(t['id'],{'run_id':'old-report','criteria':'阅读产物，核对输入与结论'})
    body=dict(request_id='e'*32,review_revision=0,task_version=p['task_version'],context_digest=p['context_digest'],run_id='old-report',criteria=p['criteria'],decision='accepted',notes='这是测试验收，只确认测试文本。',evidence_keys=[x['key'] for x in p['evidence']],acknowledge_limits=True,complete_task=False)
    store.submit(t['id'],body)
    before=page(client).json()['items'][0];Path(before['path']).write_text('后来改变的产物')
    after=page(client).json()['items'][0]
    assert after['review']['state']=='recorded' and after['review']['summary']['run_id']=='old-report'
    assert after['file']['state']=='available' and after['file']['size_bytes']!=before['file']['size_bytes']
    assert '核对当前证据' in after['review']['summary']['label']

def test_server_registers_production_catalog(setup):
    from fastapi.testclient import TestClient

    from app.backend.server import create_app

    _, root, task = setup
    run = saved(root, task)
    with TestClient(create_app()) as client:
        response = page(client)
        assert response.status_code == 200
        item, = response.json()['items']
        assert item['run_id'] == run['run_id'] and item['file']['state'] == 'available'
        downloaded = client.get('/api/workflows/output/download', params={'path': item['path']})
        assert downloaded.status_code == 200
        assert downloaded.content == Path(item['path']).read_bytes()
