"""设计接口软件协议、实际 SQLite 与重启边界；不替代科研质量验收。"""
import asyncio
import io
import json
import sqlite3
import subprocess
import sys
import threading
import urllib.request

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import designer as api
from app.backend.design_store import DesignStore
from skills.router import LLMClient, AnthropicClient

PROPOSALS = [dict(id=f'actual_{i}', title=f'软件方案{i}', content=f'固定候选正文{i}，仍需实验') for i in range(8)]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    app = FastAPI(); api.register_designer_routes(app)
    return TestClient(app), tmp_path


def configure(monkeypatch, provider='openai_compatible', n=3, text=None, truncated=False):
    from app.backend import chat
    sent = []
    cls = AnthropicClient if provider == 'anthropic' else LLMClient
    client = cls(base_url='http://software-protocol.invalid', api_key='software', model='design-protocol')
    monkeypatch.setattr(chat, 'build_llm_client', lambda: (client, None))
    def protocol(req, **kwargs):
        sent.append(json.loads(req.data))
        raw = text if text is not None else json.dumps(PROPOSALS[:n], ensure_ascii=False)
        body = ({'content':[{'type':'text','text':raw}], 'stop_reason':'max_tokens' if truncated else 'end_turn'}
                if provider == 'anthropic' else {'choices':[{'message':{'content':raw},'finish_reason':'length' if truncated else 'stop'}]})
        return io.BytesIO(json.dumps(body).encode())
    monkeypatch.setattr(urllib.request, 'urlopen', protocol)
    return sent


@pytest.mark.parametrize('provider',['openai_compatible','anthropic'])
@pytest.mark.parametrize('n',[1,3,8])
def test_actual_client_and_persistent_feedback_survive_new_process(setup,monkeypatch,provider,n):
    c,root=setup;sent=configure(monkeypatch,provider,n)
    r=c.post('/api/design/vote',json={'prompt':'真实请求与固定资源','n':n}).json()
    assert r['status']=='ok' and r['source']=='configured_model' and r['proposals']==PROPOSALS[:n]
    assert len(sent)==1 and r['generation']['model_calls_attempted']==1
    serialized=json.dumps(sent,ensure_ascii=False)
    assert '真实请求与固定资源' in serialized and '完整 JSON' in serialized
    assert not r['stats']['voter_enabled'] and not r['stats']['confidence_enabled']
    assert all('metadata' not in p for p in r['proposals']) and '未进行多模型' in r['note']
    body=dict(run_id=r['run_id'],proposal_id='actual_0',rating=2,comment='个人偏好')
    assert c.post('/api/design/feedback',json=body).json()['persistence']['saved']
    body['rating']=5;assert c.post('/api/design/feedback',json=body).json()['rating']==5
    # 新解释器、实际 SQLite；确认不是进程内缓存或重新生成。
    out=subprocess.check_output([sys.executable,'-c',
        'import json,sys;from pathlib import Path;from app.backend.design_store import DesignStore;print(json.dumps(DesignStore(Path(sys.argv[1])).get(sys.argv[2]),ensure_ascii=False))',
        str(root/'designer.sqlite3'),r['run_id']],text=True)
    restored=json.loads(out)
    assert 'actual_0' in restored['ratings'], '评分必须真实落盘，不能只返回成功响应'
    assert restored['generation']['model']=='design-protocol'
    assert restored['proposals']==r['proposals'] and restored['ratings']['actual_0']['rating']==5
    assert restored['ratings']['actual_0']['comment']=='个人偏好'
    assert c.get('/api/design/history').json()['runs'][0]['run_id']==r['run_id']
    assert c.get('/api/design/runs/'+r['run_id']).json()['ratings']==restored['ratings']
    with sqlite3.connect(root/'designer.sqlite3') as db:assert db.execute('SELECT count(*) FROM design_ratings').fetchone()[0]==1
    assert len(sent)==1


@pytest.mark.parametrize('text',[
    '自由文本，不包含 JSON', '[{"title":"缺 ID","content":"x"}]',
    '[{"id":"p1","title":"x","content":"x"},{"id":"p1","title":"x","content":"x"}]',
    '[{"id":"p1","id":"p2","title":"x","content":"x"}]',
    '[]', '[{"id":"p1","title":"x","content":""}]',
])
def test_invalid_output_is_saved_failure_without_templates_or_confidence(setup,monkeypatch,text):
    c,_=setup;sent=configure(monkeypatch,n=1,text=text)
    r=c.post('/api/design/vote',json={'prompt':'科研请求','n':1}).json()
    assert r['state']=='failed' and r['status']!='ok' and r['source']=='none' and r['proposals']==[]
    assert r['generation']['model_calls_attempted']==1 and len(sent)==1
    restored=c.get('/api/design/runs/'+r['run_id']).json()
    assert restored==r and not restored['ratings']


def test_valid_json_truncated_is_failure(setup,monkeypatch):
    c,_=setup;configure(monkeypatch,n=1,truncated=True)
    r=c.post('/api/design/vote',json={'prompt':'实际请求','n':1}).json()
    assert r['state']=='failed' and '截断' in r['error'] and not r['proposals']


@pytest.mark.parametrize('degraded',[False,True])
def test_unavailable_has_no_call_or_fake_offline_proposal(setup,monkeypatch,degraded):
    from app.backend import chat
    class Unavailable:
        degraded=True
        _reason='软件验证：后端不可用'
        def chat_full(self,**kwargs):pytest.fail('已知不可用不能调用模型')
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Unavailable() if degraded else None,'软件后端不可用'))
    r=setup[0].post('/api/design/vote',json={'prompt':'科研请求'}).json()
    assert r['status']=='degraded' and r['generation']['model_calls_attempted']==0 and r['proposals']==[]
    assert '可查看已保存方案' in r['error']


@pytest.mark.parametrize('body',[{'prompt':4},{'prompt':' '},{'prompt':'x','n':True},{'prompt':'x','n':'3'},{'prompt':'x','n':0},{'prompt':'x','n':9},{'prompt':'x','unknown':True}])
def test_bad_generation_request_never_starts(setup,monkeypatch,body):
    from app.backend import chat
    monkeypatch.setattr(chat,'build_llm_client',lambda:pytest.fail('无效请求不能创建模型'))
    c,root=setup;assert c.post('/api/design/vote',json=body).json()['status']=='error'
    assert not (root/'designer.sqlite3').exists()


def test_same_prompt_prefix_and_same_proposal_id_do_not_mix_ratings(setup,monkeypatch):
    c,_=setup;configure(monkeypatch,n=1)
    a,b=[c.post('/api/design/vote',json={'prompt':'相同'*40+tail,'n':1}).json() for tail in ('甲','乙')]
    body=dict(run_id=a['run_id'],proposal_id='actual_0',rating=4)
    assert c.post('/api/design/feedback',json=body).json()['status']=='ok'
    assert c.get('/api/design/runs/'+b['run_id']).json()['ratings']=={}
    for patch in ({'proposal_id':'unknown'},{'run_id':'f'*32},{'rating':True},{'rating':'5'},{'comment':[]},{'prompt':a['prompt']}):
        assert c.post('/api/design/feedback',json=dict(body,**patch)).json()['status']=='error'
    assert c.get('/api/design/runs/'+a['run_id']).json()['ratings']['actual_0']['rating']==4
    assert c.post('/api/design/feedback',json=dict(prompt=a['prompt'],proposal_id='actual_0',rating=5)).json()['status']=='error'


def test_storage_failures_do_not_claim_success_or_start_model(setup,monkeypatch):
    from app.backend import chat
    c,_=setup
    def fail():raise OSError('read only')
    monkeypatch.setattr(api,'_store',fail)
    monkeypatch.setattr(chat,'build_llm_client',lambda:pytest.fail('存储不可用不能启动生成'))
    assert c.post('/api/design/vote',json={'prompt':'请求'}).json()['persistence']['saved'] is False
    assert c.get('/api/design/history').json()['status']=='error'
    assert c.post('/api/design/feedback',json=dict(run_id='a'*32,proposal_id='p1',rating=5)).json()['persistence']['saved'] is False


def test_completed_model_but_write_failure_keeps_actual_result_unsaved(setup,monkeypatch):
    c,_=setup;sent=configure(monkeypatch,n=1)
    monkeypatch.setattr(DesignStore,'finish',lambda *a,**kw:(_ for _ in ()).throw(OSError('write failed')))
    r=c.post('/api/design/vote',json={'prompt':'请求','n':1}).json()
    assert r['status']=='ok' and r['source']=='configured_model' and r['proposals']==PROPOSALS[:1]
    assert r['persistence']['saved'] is False and r['run_id'] is None and r['warnings'] and len(sent)==1


def test_restart_interrupts_pending_and_pagination_never_reexecutes(tmp_path):
    path=tmp_path/'designer.sqlite3';old=DesignStore(path,owner='old');ids=[old.start('请求'+str(i),1) for i in range(4)]
    new=DesignStore(path,owner='new')
    assert all(new.get(i)['state']=='interrupted' and not new.get(i)['proposals'] for i in ids)
    assert all(new.get(i)['generation']['model_calls_attempted'] is None for i in ids)
    pages=[];cursor=None
    while True:
        p=new.list(2,cursor);pages.extend(r['run_id'] for r in p['runs']);cursor=p['next_cursor']
        if not cursor:break
    assert set(pages)==set(ids) and len(pages)==4
    with pytest.raises(ValueError):new.list(2,'missing')
    with pytest.raises(ValueError):old.finish(ids[0],'completed',result={'proposals':PROPOSALS[:1]})
    with pytest.raises(ValueError):new.rate(ids[0],'actual_0',5,'')


def test_cancelled_http_wait_keeps_worker_result_durable(setup,monkeypatch):
    from app.backend import chat
    _,root=setup;entered=threading.Event();release=threading.Event();done=threading.Event()
    class Slow:
        def chat_full(self,**kwargs):
            entered.set();assert release.wait(5);return {'text':json.dumps(PROPOSALS[:1])}
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Slow(),None))
    original=DesignStore.finish
    def finish(self,*a,**kw):
        original(self,*a,**kw);done.set()
    monkeypatch.setattr(DesignStore,'finish',finish)
    async def scenario():
        job=asyncio.create_task(api._run_designer('等待方取消',1))
        assert await asyncio.to_thread(entered.wait,5)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):await job
        release.set();assert await asyncio.to_thread(done.wait,5)
    asyncio.run(scenario())
    store=DesignStore(root/'designer.sqlite3');rid=store.list()['runs'][0]['run_id']
    assert store.get(rid)['state']=='completed' and store.get(rid)['proposals']==PROPOSALS[:1]
