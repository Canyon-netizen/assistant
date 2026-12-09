"""真正扫描、任务及来源事务；arXiv 只在检索边界注入，不编任务流程。"""
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend.proactive_api import register_proactive_routes
from app.backend import tasks, daily_papers as daily
from app.backend.paper_subscriptions import SubscriptionStore
from skills.research import arxiv_search

BASE = '/api/proactive/task-reminders'
SCANS = '/api/proactive/paper-scans'
PAPER = 'arxiv:1706.03762v1'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('PAPERS_DB', str(tmp_path/'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG', str(tmp_path/'arxiv_daily.json'))
    store = SubscriptionStore()
    store.save('来源流程', {'keywords':'id:1706.03762', 'revision':store.read()['revision']}, create=True)
    monkeypatch.setattr(arxiv_search, 'run', lambda **kw: [{'arxiv_id':'1706.03762v1','title':'Actual captured title',
        'arxiv_url':'https://arxiv.org/abs/1706.03762v1'}])
    from app.backend import chat
    monkeypatch.setattr(chat, 'build_llm_client', lambda: pytest.fail('本流程不应构造模型'))
    app = FastAPI(); register_proactive_routes(app); client = TestClient(app)
    r = client.post(SCANS,json={'request_id':'a'*32,'analyze':False,'force':True}); assert r.status_code == 202
    scan = r.json()['job']['id']; deadline = time.monotonic()+3
    while time.monotonic()<deadline:
        if client.get(SCANS+'/'+scan).json()['job']['state']=='succeeded': break
        time.sleep(.01)
    else: pytest.fail('隔离扫描未完成')
    monkeypatch.setattr(arxiv_search, 'run', lambda **kw: pytest.fail('任务操作不能重新检索'))
    yield client,tmp_path,scan


def body(scan, **fields):
    return {'title':'复现该论文实验','due_at':1800003600,'remind_before_minutes':30,
        'source':{'kind':'paper_scan','scan_id':scan,'paper_id':PAPER},'request_id':'b'*32,**fields}


def create(client, scan, **fields):
    r=client.post(BASE,json=body(scan,**fields));assert r.status_code==201,r.text
    return r.json()['task']


def test_real_source_lifecycle_restart_and_no_reading_side_effect(setup):
    client,path,scan=setup;task=create(client,scan);source=task['source'];tid=task['id']
    assert task['source_status']=='ok' and task['request_id']=='b'*32
    assert source['paper_id']==PAPER and source['scan_id']==scan and source['title']=='Actual captured title'
    assert source['url']=='https://arxiv.org/abs/1706.03762v1' and len(source['result_digest'])==64
    assert tasks.TaskStore().list()[0]['source']==source
    trace=client.get(BASE+'/'+tid+'/source').json()
    assert trace['task_id']==tid and trace['archive_status']=='available' and trace['job']['id']==scan
    for status in ['in_progress','completed','pending']:
        changed=client.patch(BASE+'/'+tid,json={'status':status,'title':'修改任务标题'}).json()['task']
        assert changed['source']==source
    reopened=FastAPI();register_proactive_routes(reopened)
    with TestClient(reopened) as other:
        assert other.get(BASE).json()['tasks'][0]['source']==source
        assert other.get(BASE+'/requests/'+'b'*32).json()['task']['id']==tid
    paper=client.get(SCANS+'/'+scan+'/papers').json()['alerts'][0]
    assert paper['reading']['is_read'] is False and paper['reading']['revision']==0
    assert not (path/'papers.db').exists()


def test_idempotent_receipt_even_when_archive_gone_and_task_edited(setup):
    client,path,scan=setup;task=create(client,scan)
    client.patch(BASE+'/'+task['id'],json={'title':'已更改任务'})
    (path/'paper_scan_results'/f'{scan}.json').unlink()
    repeated=create(client,scan)
    assert repeated['id']==task['id'] and repeated['title']=='已更改任务'
    assert len(client.get(BASE).json()['tasks'])==1
    assert client.post(BASE,json=body(scan,title='不同创建请求')).status_code==409
    assert client.get(BASE+'/requests/'+'b'*32).json()['task']['id']==task['id']
    with sqlite3.connect(path/'tasks.db') as con:
        assert con.execute("SELECT COUNT(*) FROM task_events WHERE kind='created'").fetchone()[0]==1


def test_two_clients_same_request_make_one_task_and_one_source(setup):
    client,path,scan=setup;gate=threading.Barrier(2)
    def send(_):
        with TestClient(client.app) as other:
            gate.wait(2); return other.post(BASE,json=body(scan))
    with ThreadPoolExecutor(2) as pool: responses=list(pool.map(send,range(2)))
    assert all(r.status_code==201 for r in responses)
    assert len({r.json()['task']['id'] for r in responses})==1
    with sqlite3.connect(path/'tasks.db') as con:
        for table in ['research_tasks','task_paper_sources','task_create_requests','task_events']:
            assert con.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]==1


@pytest.mark.parametrize('change',[{'kind':'library'},{'scan_id':'../daily_papers'},{'paper_id':True},
    {'title':'forged'},{'url':'https://other.example'}, {'extra':1}])
def test_rejects_untrusted_source_fields_before_write(setup,change):
    client,path,scan=setup;value=body(scan);value['source'].update(change)
    assert client.post(BASE,json=value).status_code==422
    assert not (path/'tasks.db').exists()


@pytest.mark.parametrize('value',[True,'', 'INVALID', 'b'*31])
def test_rejects_bad_create_request_id(setup,value):
    client,path,scan=setup
    assert client.post(BASE,json=body(scan,request_id=value)).status_code==422
    assert not (path/'tasks.db').exists()


def test_required_request_and_exact_paper_version(setup):
    client,path,scan=setup;value=body(scan);value.pop('request_id')
    assert client.post(BASE,json=value).status_code==422
    value=body(scan);value['source']['paper_id']='arxiv:1706.03762'
    assert client.post(BASE,json=value).status_code==404
    assert client.get(BASE).json()['tasks']==[]


@pytest.mark.parametrize('damage',['missing','broken','identity'])
def test_archive_unavailable_does_not_create_or_lose_existing_task(setup,damage):
    client,path,scan=setup;task=create(client,scan);file=path/'paper_scan_results'/f'{scan}.json'
    if damage=='missing': file.unlink()
    elif damage=='broken': file.write_text('{broken')
    else:
        saved=json.loads(file.read_text());saved['scan_id']='f'*32;file.write_text(json.dumps(saved))
    r=client.post(BASE,json=body(scan,request_id='c'*32))
    assert r.status_code==(404 if damage=='missing' else 503),r.text
    data=client.get(BASE+'/'+task['id']+'/source').json()
    assert data['archive_status']=='unavailable' and data['source']==task['source'] and data['reason']
    assert len(client.get(BASE).json()['tasks'])==1


def test_same_id_modified_archive_is_not_original_source(setup):
    client,path,scan=setup;task=create(client,scan);file=path/'paper_scan_results'/f'{scan}.json'
    saved=json.loads(file.read_text());saved['reason']='外部修改了归档内容';file.write_text(json.dumps(saved))
    trace=client.get(BASE+'/'+task['id']+'/source').json()
    assert trace['archive_status']=='unavailable' and '已不同' in trace['reason']
    assert trace['source']['result_digest']==task['source']['result_digest']


def test_source_write_failure_rolls_back_task_event_and_receipt(setup):
    client,path,scan=setup;tasks.TaskStore().list()
    with sqlite3.connect(path/'tasks.db') as con:
        con.execute("CREATE TRIGGER deny_source BEFORE INSERT ON task_paper_sources BEGIN SELECT RAISE(ABORT,'disk simulation'); END")
    assert client.post(BASE,json=body(scan)).status_code==503
    with sqlite3.connect(path/'tasks.db') as con:
        for table in ['research_tasks','task_paper_sources','task_create_requests','task_events']:
            assert con.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]==0


@pytest.mark.parametrize('damage',['missing','broken'])
def test_source_record_damage_keeps_task_and_marks_unknown(setup,damage):
    client,path,scan=setup;task=create(client,scan)
    with sqlite3.connect(path/'tasks.db') as con:
        if damage=='missing': con.execute('DELETE FROM task_paper_sources')
        else: con.execute("UPDATE task_paper_sources SET snapshot='{broken'")
    current=client.get(BASE).json()['tasks'][0]
    assert current['id']==task['id'] and current['source'] is None and current['source_status']=='unavailable'
    assert client.get(BASE+'/'+task['id']+'/source').json()['archive_status']=='unavailable'
    assert client.patch(BASE+'/'+task['id'],json={'status':'completed'}).status_code==200


def test_deleted_task_not_recreated_but_activity_source_preserved(setup):
    client,path,scan=setup;task=create(client,scan);tid=task['id']
    assert client.delete(BASE+'/'+tid).status_code==200
    assert client.post(BASE,json=body(scan)).status_code==409
    assert client.get(BASE+'/requests/'+'b'*32).status_code==409
    assert client.get(BASE+'/'+tid+'/source').status_code==404
    events,_=tasks.TaskStore().activity(0,4102444800)
    assert [e['kind'] for e in events]==['created','deleted']
    assert all(e['source']==task['source'] for e in events)
    assert client.get(BASE+'?include_completed=true').json()['tasks']==[]


def test_legacy_latest_snapshot_explicit_and_no_new_scan_invented(setup):
    client,path,scan=setup
    daily.store_path().write_text(json.dumps({'status':'ok','papers':[{'id':PAPER,'title':'Legacy source','url':'javascript:alert(1)'}]}))
    task=create(client,None);source=task['source']
    assert source['scan_id'] is None and source['title']=='Legacy source' and source['url'] is None
    daily.store_path().write_text(json.dumps({'status':'no_new','papers':[]}))
    trace=client.get(BASE+'/'+task['id']+'/source').json()
    assert trace['archive_status']=='snapshot_only' and trace['job'] is None and trace['source']==source
    assert len(client.get(SCANS+'/history').json()['items'])==1


def test_registered_latest_requires_actual_scan_id_and_source_immutable(setup):
    client,path,scan=setup
    assert client.post(BASE,json=body(None)).status_code==422
    task=create(client,scan)
    assert client.patch(BASE+'/'+task['id'],json={'source':body(scan)['source']}).status_code==422


def test_corrupt_receipt_is_not_permission_to_duplicate(setup):
    client,path,scan=setup;create(client,scan)
    with sqlite3.connect(path/'tasks.db') as con:
        con.execute("UPDATE task_create_requests SET request_hash='broken'")
    assert client.post(BASE,json=body(scan)).status_code==503
    assert client.get(BASE+'/requests/'+'b'*32).status_code==503
    with sqlite3.connect(path/'tasks.db') as con:
        assert con.execute('SELECT COUNT(*) FROM research_tasks').fetchone()[0]==1
