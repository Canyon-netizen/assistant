"""真实路由与单一配置源；不访问模型、网络或用户运行数据。"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend.proactive_api import register_proactive_routes
from app.backend.paper_subscriptions import SubscriptionStore
from app.backend import daily_papers
from skills.research import arxiv_daily as ad

URL = '/api/proactive/paper-subscriptions'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG', str(tmp_path/'arxiv_daily.json'))
    app = FastAPI(); register_proactive_routes(app)
    return TestClient(app), tmp_path


def body(client, **options):
    data = {'name':'我的研究','keywords':'dense retrieval','categories':['cs.IR'],
            'max_results':5,'enabled':True,'revision':client.get(URL).json()['revision']}
    data.update(options)
    return data


def test_actual_routes_save_offline_and_share_skill_source(setup, monkeypatch):
    client, path = setup
    monkeypatch.setattr(ad, 'fetch_new_detailed', lambda *a, **k: pytest.fail('管理订阅不能联网'))
    assert client.get(URL).json()['subscriptions'] == []
    saved = client.post(URL, json=body(client)).json()
    assert saved['active_count'] == 1
    skill = ad.run(action='list')
    assert skill['subscriptions'] == saved['subscriptions']
    assert ad._config_path() == path/'arxiv_daily.json'
    assert not (path/'daily_papers.json').exists()
    assert client.get('/api/proactive/paper-alerts').json()['status'] == 'never_scanned'


def test_pause_resume_keeps_seen_and_unknown_fields(setup):
    client, path = setup
    client.post(URL, json=body(client))
    config = ad._load(ad._config_path()); config['seen']['我的研究']=['old-paper']
    config['extra']={'keep':True}; ad._save(ad._config_path(),config)
    before = client.get(URL).json()['revision']
    paused = client.put(URL+'/我的研究', json=body(client,enabled=False)).json()
    assert paused['active_count'] == 0 and paused['revision'] != before
    assert daily_papers.scan_once(force=True)['status'] == 'paused'
    assert client.get('/api/proactive/paper-alerts').json()['reason'] == '全部论文订阅已暂停，本次没有检索。'
    assert ad.run(action='digest',name='我的研究')['status'] == 'paused'
    client.put(URL+'/我的研究', json=body(client,enabled=True))
    config = ad._load(ad._config_path())
    assert config['seen']['我的研究'] == ['old-paper'] and config['extra']=={'keep':True}
    assert SubscriptionStore().read()['active_count']==1  # 新对象重读文件，不依赖缓存。


def test_stale_edit_and_duplicate_name_do_not_overwrite(setup):
    client, path = setup
    old = body(client)
    assert client.post(URL,json=old).status_code==200
    assert client.put(URL+'/我的研究',json={**old,'keywords':'stale'}).status_code==409
    assert client.post(URL,json=body(client,keywords='duplicate')).status_code==409
    assert client.get(URL).json()['subscriptions'][0]['keywords']=='dense retrieval'


@pytest.mark.parametrize('fields',[{'keywords':''},{'keywords':[]},{'max_results':True},
    {'max_results':'5'},{'max_results':0},{'max_results':51},{'enabled':'false'},
    {'categories':'cs.AI'},{'categories':['cs.AI OR cat:cs.CL']},{'name':'../escape'},
    {'unexpected':1},{'revision':None}])
def test_invalid_fields_never_create_config(setup,fields):
    client,path=setup
    assert client.post(URL,json=body(client,**fields)).status_code==422
    assert not (path/'arxiv_daily.json').exists()


@pytest.mark.parametrize('raw',['{bad','[]','{"subscriptions": []}',
    '{"subscriptions":{"x":{"keywords":"ok","enabled":"false"}}}'])
def test_corrupt_config_is_unknown_not_empty_or_overwritten(setup,raw):
    client,path=setup; file=path/'arxiv_daily.json'; file.write_text(raw)
    read=client.get(URL)
    assert read.status_code==503 and '存储不可用' in read.json()['detail']
    fields={'name':'new','keywords':'query','revision':'0'*64}
    assert client.post(URL,json=fields).status_code==503
    assert file.read_text()==raw
    scan=daily_papers.scan_once(force=True)
    assert scan['status']=='error' and '读取失败' in scan['reason']


def test_failed_atomic_write_does_not_confirm_or_change_config(setup,monkeypatch):
    client,path=setup; client.post(URL,json=body(client))
    before=(path/'arxiv_daily.json').read_bytes(); options=body(client,keywords='new')
    def broken(*args,**kwargs): raise OSError('模拟磁盘不可写')
    monkeypatch.setattr(ad.os,'replace',broken)
    response=client.put(URL+'/我的研究',json=options)
    assert response.status_code==503 and (path/'arxiv_daily.json').read_bytes()==before
    assert not list(path.glob('.arxiv-writing-*'))


def test_two_concurrent_saves_only_one_can_use_same_revision(setup):
    client,path=setup; options=body(client); barrier=threading.Barrier(2)
    def save(name):
        with TestClient(client.app) as independent:
            barrier.wait(2)
            return independent.post(URL,json={**options,'name':name}).status_code
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(save,['one','two']))
    assert sorted(results)==[200,409]
    assert len(client.get(URL).json()['subscriptions'])==1


def test_returned_digest_error_is_not_no_new_papers(setup,monkeypatch):
    client,_=setup; client.post(URL,json=body(client))
    monkeypatch.setattr(ad,'run',lambda **kw:{'error':'真实 arXiv 错误 503'})
    scan=daily_papers.scan_once(force=True)
    assert scan['status']=='error' and '503' in scan['reason']
    assert scan['subs'][0]['status']=='error'


def test_disabled_scheduler_is_explicit_in_current_configuration(setup,monkeypatch):
    client,_=setup; monkeypatch.setenv('C8_SCHEDULER_ENABLED','0')
    assert '每日扫描已关闭' in client.get(URL).json()['notice']
