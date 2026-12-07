"""实际任务路由 -> 真扫描/去重；仅在 arXiv/LLM 边界注入，不复制流程。"""
import asyncio
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend.proactive_api import register_proactive_routes
from app.backend.paper_subscriptions import SubscriptionStore
from app.backend import paper_scans as jobs, daily_papers as dp, proactive_scheduler
from skills.research import arxiv_search, arxiv_daily as ad

URL='/api/proactive/paper-scans'

@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    monkeypatch.setenv('PAPERS_DB',str(tmp_path/'papers.db'))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG',str(tmp_path/'arxiv_daily.json'))
    service=SubscriptionStore()
    for name in ['first','second']:
        service.save(name,{'keywords':name,'revision':service.read()['revision']},create=True)
    monkeypatch.setattr(arxiv_search,'run',lambda **kw:[{'arxiv_id':'paper-'+kw['query'],'title':kw['query'],
        'summary':'Measured fixture','arxiv_url':'https://arxiv.org/abs/paper-'+kw['query']}])
    from app.backend import chat
    monkeypatch.setattr(chat,'build_llm_client',lambda:(None,'无模型'))
    app=FastAPI();register_proactive_routes(app)
    client=TestClient(app)
    yield client,tmp_path
    worker=jobs._WORKERS.get(str((tmp_path/'paper_scans.db').resolve()))
    if worker and worker.thread.is_alive():
        worker.stop.set();worker.thread.join(4)
        assert not worker.thread.is_alive(),'隔离测试的扫描线程不能泄漏到下一条用例'
    proactive_scheduler.reset_c8_singletons()


def start(client,**fields):
    body={'request_id':'a'*32,'analyze':False,'force':True};body.update(fields)
    return client.post(URL,json=body)


def wait(client,id,limit=3):
    deadline=time.monotonic()+limit
    while time.monotonic()<deadline:
        response=client.get(URL+'/'+id);assert response.status_code==200,response.text
        job=response.json()['job']
        if job['state'] not in jobs._ACTIVE:return job
        time.sleep(.01)
    pytest.fail('扫描未终结：'+repr(job))


def test_actual_routes_no_model_and_idempotent_saved_results(setup,monkeypatch):
    client,path=setup
    from app.backend import chat
    monkeypatch.setattr(chat,'build_llm_client',lambda:pytest.fail('仅检索不能构造模型'))
    accepted=start(client);assert accepted.status_code==202
    id=accepted.json()['job']['id'];job=wait(client,id)
    assert job['state']=='succeeded' and job['paper_count']==2 and job['completed']==job['total']==2
    assert job['analysis_status']=='not_requested'
    assert start(client).json()['job']['id']==id
    assert jobs.ScanService().read(id)['job']['state']=='succeeded'
    result=client.get(URL+'/'+id+'/result').json()
    assert result['scan_id']==id and len(result['papers'])==2
    assert ad._load(ad._config_path())['seen']=={'first':['paper-first'],'second':['paper-second']}
    next_id=start(client,request_id='b'*32).json()['job']['id'];next_job=wait(client,next_id)
    assert next_job['result_status']=='no_new' and next_job['paper_count']==0
    assert len(client.get(URL+'/'+id+'/result').json()['papers'])==2 # 后续空结果不能丢旧归档。


def test_stop_inflight_keeps_captured_papers_and_does_not_start_next(setup,monkeypatch):
    client,path=setup;entered=threading.Event();release=threading.Event();calls=[]
    def runner(**kw):
        calls.append(kw['query']);entered.set();assert release.wait(2)
        return [{'arxiv_id':'kept','title':'Captured paper','arxiv_url':'https://arxiv.org/abs/kept'}]
    monkeypatch.setattr(arxiv_search,'run',runner)
    try:
        id=start(client).json()['job']['id'];assert entered.wait(1)
        assert client.get(URL+'/'+id).json()['job']['phase']=='scanning'
        assert client.post(URL+'/'+id+'/stop').json()['job']['state']=='stopping'
        assert client.get(URL+'/'+id).json()['job']['state']=='stopping'
        assert start(client,request_id='b'*32).status_code==409
        assert start(client,analyze=True).status_code==409
    finally:release.set()
    job=wait(client,id)
    assert job['state']=='stopped' and calls==['first'] and job['completed']==1
    assert len(client.get(URL+'/'+id+'/result').json()['papers'])==1
    assert ad._load(ad._config_path())['seen']=={'first':['kept']}


def test_two_clients_only_one_can_start(setup,monkeypatch):
    client,_=setup;entered=threading.Event();release=threading.Event();barrier=threading.Barrier(2)
    def runner(**kw):
        entered.set();assert release.wait(2);return []
    monkeypatch.setattr(arxiv_search,'run',runner)
    def send(token):
        with TestClient(client.app) as other:
            barrier.wait(1);return start(other,request_id=token*32)
    try:
        with ThreadPoolExecutor(2) as pool:responses=list(pool.map(send,['c','d']))
        assert sorted(r.status_code for r in responses)==[202,409]
        id=next(r for r in responses if r.status_code==202).json()['job']['id']
        assert entered.wait(1)
    finally:release.set()
    wait(client,id)


def test_analyze_unavailable_is_partial_not_fabricated_notes(setup):
    client,_=setup;id=start(client,analyze=True).json()['job']['id'];job=wait(client,id)
    assert job['state']=='partial' and job['analysis_status']=='degraded' and '没有可用' in job['reason']
    assert all(p['analysis'] is None for p in client.get(URL+'/'+id+'/result').json()['papers'])


def test_network_failure_and_partial_query_failure_are_not_empty_success(setup,monkeypatch):
    client,_=setup
    monkeypatch.setattr(arxiv_search,'run',lambda **kw:{'error':'arXiv 503','papers':[]})
    id=start(client).json()['job']['id'];job=wait(client,id)
    assert job['state']=='failed' and job['result_status']=='error' and '503' in job['reason']
    assert not ad._load(ad._config_path())['seen']


def test_result_write_failure_does_not_advance_seen(setup,monkeypatch):
    client,path=setup
    monkeypatch.setattr(dp,'_write_result',lambda *a:(_ for _ in ()).throw(OSError('结果磁盘不可写')))
    id=start(client).json()['job']['id'];job=wait(client,id)
    assert job['state']=='failed' and '未能落盘' in job['reason']
    assert job['paper_count']==2 # 抓取已发生，失败的是保存，不能说没抓到。
    assert not ad._load(ad._config_path())['seen']
    assert client.get(URL+'/'+id+'/result').status_code==404


def test_recover_orphan_is_interrupted_and_live_worker_is_not(setup,monkeypatch):
    client,path=setup;entered=threading.Event();release=threading.Event()
    def runner(**kw): entered.set();assert release.wait(2);return []
    monkeypatch.setattr(arxiv_search,'run',runner)
    try:
        id=start(client).json()['job']['id'];assert entered.wait(1)
        assert jobs.ScanService().read(id)['job']['state']=='running'
    finally:release.set()
    wait(client,id)
    with sqlite3.connect(path/'paper_scans.db') as con:
        job=json.loads(con.execute('SELECT payload FROM paper_scans WHERE id=?',(id,)).fetchone()[0]);job['state']='running'
        con.execute('UPDATE paper_scans SET state=?,payload=? WHERE id=?',('running',json.dumps(job),id))
    assert client.get(URL+'/'+id).json()['job']['state']=='interrupted'


def test_auto_does_not_wait_for_network_and_does_not_duplicate_manual(setup,monkeypatch):
    client,_=setup;entered=threading.Event();release=threading.Event();calls=[]
    def runner(**kw): calls.append(kw['query']);entered.set();assert release.wait(2);return []
    monkeypatch.setattr(arxiv_search,'run',runner)
    try:
        started=time.monotonic();asyncio.run(proactive_scheduler._maybe_run_daily_papers())
        assert time.monotonic()-started<.5 and entered.wait(1)
        first=client.get(URL).json()['job'];assert first['source']=='automatic'
        asyncio.run(proactive_scheduler._maybe_run_daily_papers())
        assert client.get(URL).json()['job']['id']==first['id']
        assert start(client).status_code==409
    finally:release.set()
    wait(client,first['id']);assert calls==['first','second']


def test_shutdown_requests_interrupt_and_budget_is_cooperative(setup,monkeypatch):
    client,path=setup;entered=threading.Event();release=threading.Event()
    def runner(**kw):entered.set();assert release.wait(2);return []
    monkeypatch.setattr(arxiv_search,'run',runner)
    try:
        id=jobs.ScanService(budget=.02).start(request_id='a'*32,analyze=False)['job']['id'];assert entered.wait(1)
        deadline=time.monotonic()+1
        while client.get(URL+'/'+id).json()['job']['state']!='stopping' and time.monotonic()<deadline:time.sleep(.01)
        assert client.get(URL+'/'+id).json()['job']['state']=='stopping'
        jobs.interrupt_scans()
    finally:release.set()
    assert wait(client,id)['state']=='interrupted'


@pytest.mark.parametrize('body',[{}, {'request_id':'../escape'},{'request_id':'a'*32,'analyze':'false'},
 {'request_id':'a'*32,'force':1},{'request_id':'a'*32,'source':'automatic'}])
def test_invalid_request_does_not_create_job_or_fetch(setup,monkeypatch,body):
    client,_=setup;monkeypatch.setattr(arxiv_search,'run',lambda **kw:pytest.fail('非法参数不能联网'))
    assert client.post(URL,json=body).status_code==422
    assert client.get(URL).json()['job'] is None


def test_unreadable_journal_and_result_are_explicit(setup):
    client,path=setup
    (path/'paper_scans.db').write_text('broken')
    assert client.get(URL).status_code==503
    assert start(client).status_code==503
    (path/'daily_papers.json').write_text('{bad')
    data=client.get('/api/proactive/paper-alerts').json()
    assert data['status']=='error' and data['alerts']==[]
    assert client.post(URL+'/unknown/stop').status_code==503


def test_stale_subscription_revision_rejects_without_job_or_fetch(setup,monkeypatch):
    client,_=setup;store=SubscriptionStore();old=store.read()['revision']
    store.save('first',{'keywords':'changed','revision':old})
    monkeypatch.setattr(arxiv_search,'run',lambda **kw:pytest.fail('过期配置不能联网'))
    assert start(client,subscription_revision=old).status_code==409
    assert client.get(URL).json()['job'] is None


def test_corrupt_subscription_revision_check_reports_503(setup,monkeypatch):
    client,path=setup;revision=SubscriptionStore().read()['revision']
    (path/'arxiv_daily.json').write_text('{broken')
    monkeypatch.setattr(arxiv_search,'run',lambda **kw:pytest.fail('坏配置不能联网'))
    assert start(client,subscription_revision=revision).status_code==503
    assert client.get(URL).json()['job'] is None


def test_thread_failure_cannot_claim_started(setup,monkeypatch):
    client,_=setup
    monkeypatch.setattr(arxiv_search,'run',lambda **kw:pytest.fail('未受理不能联网'))
    def fail_start(self):raise RuntimeError('无法创建线程')
    monkeypatch.setattr(threading.Thread,'start',fail_start)
    # 不经 TestClient 的线程桥，直接走实际服务的受理路径。
    with pytest.raises(jobs.ScanStoreError):jobs.ScanService().start(request_id='a'*32,analyze=False)
    assert jobs.ScanService().read()['job']['state']=='failed'


def test_admission_disk_failure_cannot_fetch(setup,monkeypatch):
    client,_=setup
    monkeypatch.setattr(arxiv_search,'run',lambda **kw:pytest.fail('受理未落盘不能联网'))
    monkeypatch.setattr(jobs.ScanService,'_connect',lambda *a:(_ for _ in ()).throw(OSError('磁盘已满')))
    assert start(client).status_code==503


def test_one_subscription_fails_but_other_papers_are_kept(setup,monkeypatch):
    client,_=setup
    def runner(**kw):
        return {'error':'arXiv 限流','papers':[]} if kw['query']=='first' else [{'arxiv_id':'real','title':'真实论文'}]
    monkeypatch.setattr(arxiv_search,'run',runner)
    id=start(client).json()['job']['id'];job=wait(client,id)
    assert job['state']=='partial' and job['paper_count']==1 and '限流' in job['reason']
    assert ad._load(ad._config_path())['seen']=={'second':['real']}


def test_partial_model_response_keeps_valid_notes_and_marks_missing(setup,monkeypatch):
    client,_=setup
    monkeypatch.setattr(arxiv_search,'run',lambda **kw:[{'arxiv_id':kw['query']+'1','title':kw['query']+'1'},
        {'arxiv_id':kw['query']+'2','title':kw['query']+'2'}])
    class Model:
        def chat(self,**kw):
            assert 'first' in kw['user'] or 'second' in kw['user']
            title='first1' if 'first' in kw['user'] else 'second1'
            return json.dumps([{'title':title,'note':'明确结果','relevance':'高度相关'}])
    from app.backend import chat
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Model(),''))
    id=start(client,analyze=True).json()['job']['id'];job=wait(client,id)
    assert job['state']=='partial' and job['analysis_status']=='degraded'
    papers=client.get(URL+'/'+id+'/result').json()['papers']
    assert sum(p['analysis'] is not None for p in papers)==2 and len(papers)==4
    assert '未返回 1 篇' in job['reason']


def test_corrupt_record_field_is_503_not_absent_or_server_crash(setup):
    client,path=setup;id=start(client).json()['job']['id'];wait(client,id)
    with sqlite3.connect(path/'paper_scans.db') as con:
        row=json.loads(con.execute('SELECT payload FROM paper_scans WHERE id=?',(id,)).fetchone()[0])
        row['state']=[]
        con.execute('UPDATE paper_scans SET payload=? WHERE id=?',(json.dumps(row),id))
    assert client.get(URL).status_code==503


def test_budget_stop_signal_does_not_depend_on_journal_write(setup,monkeypatch):
    client,path=setup;entered=threading.Event();release=threading.Event();calls=[]
    original=jobs.ScanService._connect
    def connect(self):
        if isinstance(threading.current_thread(),threading.Timer):raise OSError('预算回执写盘失败')
        return original(self)
    def runner(**kw):calls.append(kw['query']);entered.set();assert release.wait(2);return []
    monkeypatch.setattr(jobs.ScanService,'_connect',connect)
    monkeypatch.setattr(arxiv_search,'run',runner)
    try:
        service=jobs.ScanService(budget=.02);id=service.start(request_id='a'*32,analyze=False)['job']['id']
        assert entered.wait(1);assert jobs._WORKERS[service.key].stop.wait(1)
    finally:release.set()
    assert wait(client,id)['state']=='interrupted' and calls==['first']


def test_automatic_ingest_phase_record_stays_readable(setup,monkeypatch):
    """自动入库阶段的 phase 必须可读（2026-10-17 审计 §2.2）。

    修复前 `_execute` 写 `phase="ingesting"`，而 `_PHASES` 没有它：
    `_read` 的严格校验抛「扫描记录无法判读」⇒ 收尾那次自读抛进线程，
    下一次读走 `_recover` 把它按 interrupted 收尸 ⇒ **成功扫描被记成
    「应用重启/线程结束」**，且 read/history 端点全 503。

    ⚠ 判据走**真 HTTP 端点**读：`_read` 是接口契约的第一道关，只在
    Python 层调 `ScanService.read` 看不出「端点 503」这件事。
    """
    client,path=setup
    from app.backend import daily_papers as dp, arxiv_pull_api as pull
    # 扫到 1 篇 + 入库阶段起任务成功：把「写 ingesting phase」那条路走一遍。
    monkeypatch.setattr(dp,'scan_once',lambda **kw:{'status':'ok','reason':'',
        'papers':[{'id':'arxiv:2601.00001','title':'论文 2601.00001'}],
        'analysis_status':'not_requested'})
    monkeypatch.setattr(pull,'start_from_scan',lambda result:{'status':'ok',
        'started':['first'],'skipped':[],'n_papers':1})
    job=jobs.ScanService().start(request_id='e'*32,analyze=False,source='automatic')['job']
    id=job['id']
    deadline=time.monotonic()+3
    while True:
        response=client.get(URL+'/'+id)
        assert response.status_code==200,(
            '扫描记录不可读（HTTP %d）：%s' % (response.status_code,response.text))
        job=response.json()['job']
        if job['state'] not in jobs._ACTIVE:break
        assert time.monotonic()<deadline,'扫描未终结：'+repr(job)
        time.sleep(.01)
    assert job['state']=='succeeded',job
    assert job['phase']=='finished',job
    assert job['phase'] in jobs._PHASES,job
    # 最新一条与历史列表都必须可读（同一个 _read 校验）。
    assert client.get(URL).json()['job']['id']==id
    assert client.get(URL+'/history').status_code==200
