"""真实任务/运行 SQLite 与文件；机器身份核对不能代替科研判断。"""
import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.tasks import TaskStore, register_task_routes
from app.backend.task_reviews import TaskReviewStore, ReviewConflict, register_task_review_routes
from app.backend.paper_tasks import TaskSourceError
from app.backend import task_reviews as reviews, research_projects as projects, research_plans as plans
from workflows.history import RunHistory


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path)); monkeypatch.setenv('PAPERS_DB', str(tmp_path/'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG',str(tmp_path/'daily.json')); monkeypatch.setenv('C8_SCHEDULER_ENABLED','0')
    tasks=TaskStore(); task=tasks.create({'title':'核对实验原始材料','due_at':2000000000})
    history=RunHistory(); folder=tmp_path/'workflow_runs'/'report-run';folder.mkdir(parents=True)
    file=folder/'report.md';file.write_text('# 实验材料\n来源 metrics.json\naccuracy=0.62; budget=4096\n')
    record=history.start('experiment_report',run_id='report-run',task_context={'id':task['id'],'title':task['title'],'source':None},task_request_hash='a'*64)
    run=SimpleNamespace(summary=lambda:{'status':'partial','steps':[{'id':'report','status':'ok','warning':'setup 未记录','accept_declared':False,'accept':'not_declared','output_path':str(file)}]})
    record.update(run)
    store=TaskReviewStore();app=FastAPI();register_task_routes(app);register_task_review_routes(app)
    with TestClient(app) as client:yield store,task,file,record,client


def prepared(store,task):return store.prepare(task['id'],{'run_id':'report-run','criteria':'原始引用齐全并明确缺项'})


def body(p, **changes):
    return {'request_id':'b'*32,'review_revision':p['review_revision'],'task_version':p['task_version'],
        'run_id':p['run']['run_id'],'criteria':p['criteria'],'context_digest':p['context_digest'],
        'evidence_keys':['report:output'],'decision':'accepted','notes':'已阅读实际材料：准确率来自 metrics；环境记录缺项，作为阶段核对通过。',
        'acknowledge_limits':True,'complete_task':False,**changes}


def test_actual_fingerprint_human_record_and_restart_do_not_auto_complete(setup):
    store,task,file,_,_=setup;p=prepared(store,task)
    assert p['evidence'][0]['sha256']==hashlib.sha256(file.read_bytes()).hexdigest()
    assert p['evidence'][0]['state']=='ready' and p['warnings'] and p['run']['status']=='partial'
    b=body(p);result=store.submit(task['id'],b);r=result['review']
    assert r['author']=='human' and r['criteria']==p['criteria'] and not result['replayed']
    t=TaskStore().get(task['id']);assert t['task_status']=='pending' and t['review_revision']==1
    assert t['review_summary']['label']=='人工验收通过 · 需核对当前证据'
    restart=TaskReviewStore();assert restart.submit(task['id'],b)=={'review':r,'replayed':True}
    current=restart.list(task['id'])['current'];assert current['evidence'][0]['state']=='unchanged' and current['task_state']=='unchanged'
    assert RunHistory().get('report-run')['status']=='partial'


def test_atomic_explicit_completion_and_same_request_after_delete(setup):
    store,task,_,_,_=setup;b=body(prepared(store,task),complete_task=True);r=store.submit(task['id'],b)['review']
    assert TaskStore().get(task['id'])['task_status']=='completed'
    events,_=TaskStore().activity(0,4102444800);assert len([e for e in events if e['kind']=='completed'])==1
    assert store.list(task['id'])['current']['task_state']=='unchanged'
    TaskStore().delete(task['id']);assert store.submit(task['id'],b)['review']==r
    assert store.request(task['id'],b['request_id'])==r and store.current(r)['task_state']=='missing'
    assert TaskStore().list(include_completed=True)==[]
    assert len([e for e in TaskStore().activity(0,4102444800)[0] if e['kind']=='completed'])==1


def test_concurrent_identical_request_one_record_one_completion(setup):
    store,task,_,_,_=setup;b=body(prepared(store,task),complete_task=True)
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda _:TaskReviewStore().submit(task['id'],b),range(2)))
    assert sorted(r['replayed'] for r in results)==[False,True]
    assert store.list(task['id'])['total']==1
    assert len([e for e in TaskStore().activity(0,4102444800)[0] if e['kind']=='completed'])==1


@pytest.mark.parametrize('changes',[{'notes':'不同判断'}, {'complete_task':True}, {'decision':'needs_work'}])
def test_receipt_bound_to_exact_body(setup,changes):
    store,task,_,_,_=setup;b=body(prepared(store,task));store.submit(task['id'],b)
    with pytest.raises(ReviewConflict):store.submit(task['id'],dict(b,**changes))
    other=TaskStore().create({'title':'另一个任务','due_at':2000000000})
    with pytest.raises(ReviewConflict):store.submit(other['id'],b)
    with pytest.raises(KeyError):store.request(other['id'],b['request_id'])


@pytest.mark.parametrize('changes',[{'title':'修改任务'}, {'status':'completed'}, {'due_at':2100000000}])
def test_task_content_cas_prevents_stale_submission(setup,changes):
    store,task,_,_,_=setup;b=body(prepared(store,task));TaskStore().update(task['id'],changes)
    with pytest.raises(ReviewConflict,match='任务内容'):store.submit(task['id'],b)
    assert store.list(task['id'])['total']==0


def test_review_sequence_cas_prevents_overwriting_other_human_decision(setup):
    store,task,_,_,_=setup;p=prepared(store,task);store.submit(task['id'],body(p,decision='needs_work',evidence_keys=[]))
    with pytest.raises(ReviewConflict):store.submit(task['id'],body(p,request_id='c'*32))
    assert store.list(task['id'])['reviews'][0]['decision']=='needs_work'


@pytest.mark.parametrize('changes',[{'evidence_keys':[]}, {'acknowledge_limits':False}, {'evidence_keys':['fake:output']},
    {'notes':' '}, {'complete_task':1}, {'decision':'needs_work','complete_task':True}, {'evidence_keys':['report:output']*2}])
def test_acceptance_requires_evidence_reason_and_explicit_limits(setup,changes):
    store,task,_,_,_=setup
    with pytest.raises(ValueError):store.submit(task['id'],body(prepared(store,task),**changes))
    assert TaskStore().get(task['id'])['task_status']=='pending' and store.list(task['id'])['total']==0


@pytest.mark.parametrize('decision',['needs_work','insufficient_evidence'])
def test_nonpass_records_no_evidence_without_completing(setup,decision):
    store,task,file,_,_=setup;file.unlink();p=prepared(store,task)
    assert p['evidence'][0]['state']=='missing'
    store.submit(task['id'],body(p,decision=decision,evidence_keys=[],acknowledge_limits=False))
    assert TaskStore().get(task['id'])['task_status']=='pending'


@pytest.mark.parametrize('action',['change','remove'])
def test_file_changes_block_stale_submit_and_current_history_reports_loss(setup,action):
    store,task,file,_,_=setup;p=prepared(store,task);r=store.submit(task['id'],body(p))['review']
    fresh=prepared(store,task)
    if action=='change':file.write_text('changed scientific material')
    else:file.unlink()
    with pytest.raises(ReviewConflict):store.submit(task['id'],body(fresh,request_id='c'*32))
    current=store.list(task['id'])['current'];assert current['evidence'][0]['state']==('changed' if action=='change' else 'missing')
    assert store.request(task['id'],'b'*32)['evidence']==r['evidence'] and r['decision']=='accepted'


def test_path_boundary_empty_oversize_and_unstable_are_not_ready(setup,monkeypatch):
    store,task,file,record,_=setup;root=store.history.root
    outside=root/'private.txt';outside.write_text('secret');link=file.parent/'link';link.symlink_to(outside)
    assert reviews.probe(str(link),root,reviews.MAX_TOTAL)['state']=='unavailable'
    file.write_text('');assert reviews.probe(str(file),root,reviews.MAX_TOTAL)['state']=='empty'
    file.write_text('123456');monkeypatch.setattr(reviews,'MAX_FILE',5)
    assert reviews.probe(str(file),root,reviews.MAX_TOTAL)['state']=='oversize'
    monkeypatch.setattr(reviews,'MAX_FILE',100)
    read=reviews.os.read
    def changing(fd,n):
        data=read(fd,n);file.write_text('changed');return data
    monkeypatch.setattr(reviews.os,'read',changing)
    assert reviews.probe(str(file),root,reviews.MAX_TOTAL)['state']=='unstable'


def test_artifacts_only_come_from_run_and_bounds_are_explicit(setup,monkeypatch):
    store,task,file,record,_=setup
    record.payload['steps']=[{'id':f's{i}','status':'ok','accept':'passed','accept_declared':True,'output_path':str(file)} for i in range(18)]
    record.update();p=prepared(store,task)
    assert len(p['evidence'])==16 and any('超过 16' in w for w in p['warnings'])
    monkeypatch.setattr(reviews,'MAX_TOTAL',file.stat().st_size)
    p=prepared(store,task);assert p['evidence'][0]['state']=='ready' and p['evidence'][1]['state']=='oversize'
    assert 'params' not in p['run'] and all('values' not in s for s in p['run']['steps'])


@pytest.mark.parametrize('change',['pending','other_task','no_link'])
def test_unfinished_or_cross_task_or_missing_ledger_rejected(setup,change):
    store,task,_,record,_=setup
    if change=='pending':record.payload['status']='running';record.update()
    elif change=='other_task':
        other=TaskStore().create({'title':'另一个任务','due_at':2000000000});task=other
    else:
        with sqlite3.connect(store.history.path) as c:c.execute('DELETE FROM workflow_task_links')
    with pytest.raises((ReviewConflict,OSError)):prepared(store,task)


def test_approved_criteria_and_goal_snapshot_binding(setup):
    store,task,file,record,_=setup;pid='d'*32;rid='e'*32
    projects.ProjectStore().create({'request_id':pid,'title':'真实课题','objective':'原预算目标','stage':'experiment'})
    content={'rationale':'材料核对','steps':[{'title':'核对实验','instructions':'读取记录','output':'报告','acceptance':'按原预算核对','workflow':'experiment_report'}]}
    p=plans.PlanStore().create(pid,{'request_id':rid,'project_revision':1,'mode':'manual','content':content})
    t=plans.PlanStore().approve(pid,rid,{'revision':p['revision'],'project_revision':1,'due_at':2000000000})['tasks'][0]['task']
    ctx={'id':t['id'],'title':t['title'],'source':None,'plan':t['plan_context']}
    r=store.history.start('experiment_report',run_id='planned-run',task_context=ctx,task_request_hash='f'*64)
    r.payload.update(status='ok',steps=[{'id':'report','status':'ok','accept_declared':True,'accept':'passed','output_path':str(file)}]);r.update()
    projects.ProjectStore().update(pid,{'revision':2,'objective':'之后的新目标'})
    p=store.prepare(t['id'],{'run_id':'planned-run'});assert p['criteria']=='按原预算核对' and p['run']['task_context']['plan']['objective']=='原预算目标'
    assert not p['warnings']
    with pytest.raises(ReviewConflict):store.prepare(t['id'],{'run_id':'planned-run','criteria':'改标准'})
    result=store.submit(t['id'],body(p,evidence_keys=['report:output'],acknowledge_limits=False))
    assert result['review']['task']['plan_context']['objective']=='原预算目标'


@pytest.mark.parametrize('damage',['delete','json','anchor'])
def test_review_damage_never_becomes_no_review_and_does_not_disable_new_runs(setup,damage):
    store,task,_,_,_=setup;store.submit(task['id'],body(prepared(store,task)))
    with sqlite3.connect(store.tasks.path) as c:
        if damage=='delete':c.execute('DELETE FROM task_reviews')
        elif damage=='json':c.execute("UPDATE task_reviews SET payload='{}'")
        else:c.execute('UPDATE research_tasks SET review_revision=0')
    t=TaskStore().get(task['id']);assert t['review_state']=='unavailable' and t['review_summary'] is None
    with pytest.raises(TaskSourceError):store.list(task['id'])
    from app.backend.task_workflows import context
    assert context(task['id'])['id']==task['id']


def test_completion_event_failure_rolls_back_record_task_and_sequence(setup,monkeypatch):
    store,task,_,_,_=setup;b=body(prepared(store,task),complete_task=True)
    def fail(*a):raise sqlite3.OperationalError('injected event failure')
    monkeypatch.setattr(store.tasks,'_event',fail)
    with pytest.raises(sqlite3.Error):store.submit(task['id'],b)
    assert TaskStore().get(task['id'])['task_status']=='pending' and store.list(task['id'])['total']==0
    assert TaskStore().get(task['id'])['review_revision']==0


def test_insert_failure_also_rolls_back_real_completion_event(setup):
    store,task,_,_,_=setup;b=body(prepared(store,task),complete_task=True)
    with sqlite3.connect(store.tasks.path) as c:c.execute("CREATE TRIGGER fail_review BEFORE INSERT ON task_reviews BEGIN SELECT RAISE(ABORT,'injected'); END")
    with pytest.raises(sqlite3.Error):store.submit(task['id'],b)
    assert TaskStore().get(task['id'])['task_status']=='pending' and store.list(task['id'])['total']==0
    assert not [e for e in TaskStore().activity(0,4102444800)[0] if e['kind']=='completed']


def test_new_run_or_damaged_run_is_visible_without_rewriting_human_record(setup):
    store,task,_,record,_=setup;r=store.submit(task['id'],body(prepared(store,task)))['review']
    next_run=store.history.start('new_attempt',run_id='later-run',task_context={'id':task['id'],'title':task['title'],'source':None},task_request_hash='c'*64)
    assert store.list(task['id'])['current']['newer_run'] is True
    with sqlite3.connect(store.history.path) as c:c.execute("UPDATE workflow_runs SET payload='{}' WHERE id='report-run'")
    current=store.list(task['id'])['current'];assert current['run_state']=='unavailable'
    assert store.request(task['id'],'b'*32)==r


def test_live_api_error_contract_and_scoped_receipt(setup):
    store,task,_,_,client=setup;url='/api/proactive/task-reminders/'+task['id']+'/reviews'
    p=client.post(url+'/prepare',json={'run_id':'report-run','criteria':'原始引用齐全并明确缺项'})
    assert p.status_code==200 and p.json()['prepared']['task_id']==task['id']
    b=body(p.json()['prepared']);r=client.post(url,json=b);assert r.status_code==200 and r.json()['review']['author']=='human'
    assert client.get(url+'/requests/'+b['request_id']).json()['review']==r.json()['review']
    assert client.post(url,json=dict(b,notes='变化')).status_code==409
    assert client.post(url,json=dict(b,request_id='c'*32,notes='')).status_code==422
    assert client.get(url+'/requests/'+'d'*32).status_code==404


def test_review_routes_require_local_origin(setup):
    store, task, _, _, client = setup
    base = f"/api/proactive/task-reminders/{task['id']}/reviews"
    headers = {"origin": "https://outside.example"}
    assert client.get(base, headers=headers).status_code == 403
    assert client.get(f"{base}/requests/{'a' * 32}", headers=headers).status_code == 403
    assert client.post(f"{base}/prepare", json={}, headers=headers).status_code == 403
    assert client.post(base, json={}, headers=headers).status_code == 403
    assert store.list(task["id"])["total"] == 0


def test_directory_swap_cannot_read_outside_even_between_check_and_open(setup,monkeypatch):
    store,task,file,_,_=setup;root=store.history.root
    outside=root/'private';outside.mkdir();(outside/file.name).write_text('must not read')
    old=file.parent.with_name('original-dir');resolve=reviews.artifact_path;calls=[];read=reviews.os.read
    def swap(path,data):
        target=resolve(path,data)
        if file.parent.is_dir() and not file.parent.is_symlink():
            file.parent.rename(old);file.parent.symlink_to(outside,target_is_directory=True)
        return target
    monkeypatch.setattr(reviews,'artifact_path',swap)
    monkeypatch.setattr(reviews.os,'read',lambda fd,n:(calls.append(n),read(fd,n))[1])
    assert reviews.probe(str(file),root,reviews.MAX_TOTAL)['state']=='unavailable'
    assert calls==[], '边界检查后目录置换也不能读取私密文件'


def test_second_probe_change_refuses_atomic_save(setup,monkeypatch):
    store,task,file,_,_=setup;p=prepared(store,task);real=store._prepare;calls=0
    def change_after_first(*a):
        nonlocal calls
        result=real(*a);calls+=1
        if calls==1:file.write_text('changed during submission')
        return result
    monkeypatch.setattr(store,'_prepare',change_after_first)
    with pytest.raises(ReviewConflict,match='提交核对期间'):store.submit(task['id'],body(p,complete_task=True))
    assert TaskStore().get(task['id'])['task_status']=='pending' and store.list(task['id'])['total']==0


def test_corrupt_ledger_snapshot_change_and_limits_not_silently_ignored(setup):
    store,task,file,record,_=setup;r=store.submit(task['id'],body(prepared(store,task)))['review']
    record.payload['steps'][0]['warning']='new warning';record.update()
    assert store.list(task['id'])['current']['run_state']=='changed'
    assert store.request(task['id'],'b'*32)['warnings']==r['warnings']
    record.payload['steps'][0]['warning']='x'*262144;record.update()
    with pytest.raises(TaskSourceError,match='超过'):prepared(store,task)
    with sqlite3.connect(store.tasks.path) as conn:conn.execute('DROP TABLE task_reviews')
    assert TaskStore().get(task['id'])['review_state']=='unavailable'
