"""真 HTTP 客户端在服务器循环之外计时，闸门未释放前必须能访问其它 API。"""
import json
import socket
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi import FastAPI
from app.backend import chat, llm_runtime, monitor
from app.backend.chat_prejudge import judge_web_search_need
from app.backend.session import SessionStore
from app.backend import workflows_api as c7
from workflows.engine import run_workflow
from workflows.history import RunHistory
from skills.router import LLMClient


@contextmanager
def model_service():
    state=SimpleNamespace(entered=threading.Event(),release=threading.Event(),disconnected=threading.Event(),calls=0)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            state.calls+=1;self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
            def send(text):
                self.wfile.write(('data: '+json.dumps({'choices':[{'delta':{'content':text}}]})+'\n\n').encode());self.wfile.flush()
            state.entered.set()
            send('已产生片段')
            self.connection.settimeout(.05)
            while not state.release.is_set():
                try:
                    if self.connection.recv(1)==b'':state.disconnected.set();return
                except socket.timeout:pass
            try:send('完整后续');self.wfile.write(b'data: [DONE]\n\n');self.wfile.flush()
            except (BrokenPipeError,ConnectionResetError):state.disconnected.set()
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever);thread.start()
    try:yield f'http://127.0.0.1:{server.server_port}',state
    finally:state.release.set();server.shutdown();server.server_close();thread.join(2)


@pytest.fixture
def wired(tmp_path,monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    store=SessionStore(tmp_path/'sessions')
    monkeypatch.setattr(chat,'get_store',lambda:store)
    monkeypatch.setattr(chat,'retrieve_sources_detailed',lambda *a,**k:([],{'state':chat.RETR_SKIPPED,'reason':'并发测试'}))
    monkeypatch.setattr(chat,'build_context_text',lambda *a,**k:'')
    monkeypatch.setattr(chat,'build_skill_catalog_prompt',lambda *a,**k:'')
    monkeypatch.setattr(chat,'_config_reasoning_mode',lambda:'default')
    monkeypatch.setattr(chat,'judge_web_search_need',lambda *a,**k:(False,'隔离测试'))
    monkeypatch.setattr(monitor,'MONITOR_FILE',tmp_path/'monitor.json')
    measured=monitor.Monitor();monkeypatch.setattr(monitor,'get_monitor',lambda:measured)
    llm_runtime.clear_observations()
    try:yield store,measured
    finally:llm_runtime.clear_observations()


@contextmanager
def app_service(monkeypatch,workflow=False):
    app=FastAPI();chat.register_chat_routes(app)
    @app.get('/probe/ping')
    async def ping():return {'ok':True}
    if workflow:c7.register_workflow_routes(app)
    sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='warning'))
    thread=threading.Thread(target=server.run);thread.start()
    try:
        deadline=time.monotonic()+3
        while not server.started and time.monotonic()<deadline:time.sleep(.01)
        assert server.started
        yield 'http://127.0.0.1:'+str(port)
    finally:server.should_exit=True;thread.join(5);assert not thread.is_alive()


def request(base,path,body=None):
    return urllib.request.urlopen(urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'}),timeout=5)


def fetch(base,path,body=None):
    with request(base,path,body) as resp:return resp.read()


def read_delta(response,text):
    while True:
        line=response.readline()
        assert line, '流提前结束，未收到目标片段'
        if text.encode() in line:return


def responsive(base):
    # 独立客户端线程先发送，再测等待；不要在服务器恢复后才开始计时。
    pool=ThreadPoolExecutor()
    try:
        future=pool.submit(fetch,base,'/probe/ping')
        result=future.result(timeout=.5)
        assert json.loads(result)['ok']
    finally:pool.shutdown(wait=False)


def client_for(base):
    client=LLMClient(base_url=base,api_key='local-probe-key',model='probe')
    target=llm_runtime.LLMTarget('openai','probe',base,'local-probe-key')
    client._runtime_status_key=target.identity
    return client,target


def test_real_model_stream_allows_requests_and_disconnect_closes_transport(wired,monkeypatch):
    store,measured=wired
    with model_service() as (model_url,state):
        client,target=client_for(model_url)
        monkeypatch.setattr(chat,'build_llm_client',lambda:(client,''))
        with app_service(monkeypatch) as base:
            response=request(base,'/api/chat/stream',{'message':'科研提问','session_id':'cancel','thinking':'default'})
            try:
                read_delta(response,'已产生片段')
                assert state.entered.is_set();responsive(base)
            finally:response.close()
            assert state.disconnected.wait(2), '用户停止后真实流连接必须关闭，不能继续读完整答案'
            deadline=time.monotonic()+2
            while time.monotonic()<deadline:
                saved=store.load('cancel');messages=saved.get('messages',[])
                if messages and messages[-1].get('generation_status')=='stopped':break
                time.sleep(.01)
            assert messages[-1]['content']=='已产生片段' and messages[-1]['generation_status']=='stopped'
            assert state.calls==1 and '完整后续' not in messages[-1]['content']
            while measured.llm_stats()['cancelled'] != 1 and time.monotonic()<deadline:time.sleep(.01)
            observed=llm_runtime.runtime_status(target)
            assert observed['status']=='unknown' and observed['reachable'] is None
            assert observed['evidence']=='generation_cancelled'
            assert measured.llm_stats()['errors']==0 and measured.llm_stats()['cancelled']==1
            assert not measured.errors


def test_real_model_stream_completes_in_order_without_duplicate_request(wired,monkeypatch):
    store,_=wired
    with model_service() as (model_url,state):
        client,_=client_for(model_url);monkeypatch.setattr(chat,'build_llm_client',lambda:(client,''))
        with app_service(monkeypatch) as base, ThreadPoolExecutor() as pool:
            future=pool.submit(fetch,base,'/api/chat/stream',{'message':'科研提问','session_id':'complete'})
            try:
                assert state.entered.wait(2);responsive(base)
            finally:state.release.set()
            events=[json.loads(line[5:]) for line in future.result().decode().splitlines() if line.startswith('data:')]
            assert ''.join(e['text'] for e in events if e['type']=='delta')=='已产生片段完整后续'
            assert events[-1]['type']=='done' and state.calls==1
            assert store.load('complete')['messages'][-1]['content']=='已产生片段完整后续'
            assert 'generation_status' not in store.load('complete')['messages'][-1]


@pytest.mark.parametrize('entry',['sync','edit','fallback','retrieval'])
def test_all_blocking_chat_entries_leave_event_loop_available(wired,monkeypatch,entry):
    store,_=wired;entered=threading.Event();release=threading.Event()
    def block(*args,**kwargs):
        entered.set();assert release.wait(5);return ('正常回答','','')
    monkeypatch.setattr(chat,'generate_reply_full',block)
    monkeypatch.setattr(chat,'iter_reply_deltas',lambda *a,**k:iter([]))
    path='/api/chat/stream';body={'message':'科研提问','session_id':'s'}
    if entry=='sync':path='/chat'
    elif entry=='edit':
        store.append_message('s','user','旧问题');path='/api/chat/regenerate';body={'session_id':'s','index':0,'content':'新问题'}
    elif entry=='retrieval':
        monkeypatch.setattr(chat, 'judge_web_search_need', judge_web_search_need)
        body['web_search'] = False
        def retrieve(*args,**kwargs):block();return [],{'state':chat.RETR_SKIPPED,'reason':'检索探针'}
        monkeypatch.setattr(chat,'retrieve_sources_detailed',retrieve)
        monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**k:('正常回答','',''))
    with app_service(monkeypatch) as base, ThreadPoolExecutor() as pool:
        future=pool.submit(fetch,base,path,body)
        try:assert entered.wait(2);responsive(base)
        finally:release.set()
        assert '正常回答' in future.result().decode()


def test_model_wait_does_not_delay_stop_of_other_research_run(wired,monkeypatch,tmp_path):
    _,_=wired;entered=threading.Event();release=threading.Event()
    path=tmp_path/'templates';path.mkdir()
    (path/'probe.yaml').write_text('name: probe\nsteps:\n  - id: slow\n    prompt: 慢步骤\n  - id: after\n    prompt: 后续步骤\n')
    class Model:
        calls=[]
        def chat(self,system,user):
            self.calls.append(user)
            if user=='慢步骤':entered.set();assert release.wait(5)
            return '产物'
    model=Model();monkeypatch.setattr(c7,'_templates_dir',lambda:path)
    monkeypatch.setattr(c7,'_llm',lambda:model);monkeypatch.setattr(c7,'_registry',lambda:None);monkeypatch.setattr(c7,'_hub',lambda:None)
    for key in ('_RUN_PROGRESS','_RUN_T0','_RUN_TASK_T0'):monkeypatch.setattr(c7,key,{})
    monkeypatch.setattr(c7,'_RUN_ORDER',[])
    with model_service() as (model_url,state):
        client,_=client_for(model_url);monkeypatch.setattr(chat,'build_llm_client',lambda:(client,''))
        with app_service(monkeypatch,workflow=True) as base:
            accepted=json.loads(fetch(base,'/api/workflows/probe/run',{'async':True,'run_id':'research'}));assert accepted['status']=='accepted'
            assert entered.wait(2)
            response=request(base,'/api/chat/stream',{'message':'科研提问','session_id':'parallel'})
            try:
                read_delta(response,'已产生片段')
                with ThreadPoolExecutor() as pool:
                    stopped=json.loads(pool.submit(fetch,base,'/api/workflows/runs/research/stop',{}).result(timeout=.5))
                assert stopped['status']=='stop_requested' and not state.release.is_set()
            finally:response.close();release.set()
            end=time.monotonic()+2
            while RunHistory().get('research')['status']=='running' and time.monotonic()<end:time.sleep(.01)
            result=RunHistory().get('research')
            assert result['status']=='interrupted' and model.calls==['慢步骤']
            assert result['steps'][1]['status']=='skipped'


def test_cancel_while_queue_full_records_stopped_and_closes_iterator(wired,monkeypatch):
    """暂停 SSE 消费者，不读取下一片；生产者满队列时关闭也须记取消。"""
    import asyncio
    from core.async_stream import _WORKERS
    store,measured=wired;closed=threading.Event();produced=[]
    target=llm_runtime.LLMTarget('openai','probe','http://127.0.0.1:1','local-probe-key')
    class Client:
        supports_stream_control=True
        _runtime_status_key=target.identity
        model='probe'
        def iter_chat_full(self,*args,**kwargs):
            try:
                for i in range(10000):produced.append(i);yield {'text':str(i)+'片段'}
            finally:closed.set()
    client=Client();llm_runtime.record_client_result(client,True)
    monkeypatch.setattr(chat,'build_llm_client',lambda:(client,''))
    async def go():
        gen=chat.stream_chat_response('full-queue','科研提问')
        while True:
            event=json.loads((await anext(gen)).decode()[5:])
            if event['type']=='delta':break
        await asyncio.sleep(.03)
        assert 1<len(produced)<=34
        await gen.aclose()
        if _WORKERS:await asyncio.wait_for(asyncio.gather(*list(_WORKERS)),2)
        if chat._INTERRUPTED_SAVES:await asyncio.gather(*list(chat._INTERRUPTED_SAVES))
        assert closed.is_set() and len(produced)<=34
    asyncio.run(go())
    assert measured.llm_stats()['cancelled']==1 and measured.llm_stats()['errors']==0
    assert llm_runtime.runtime_status(target)['evidence']=='generation_cancelled'
    assert store.load('full-queue')['messages'][-1]['generation_status']=='stopped'


def test_disconnect_after_perf_keeps_completed_reply(wired,monkeypatch):
    import asyncio
    store,_=wired
    monkeypatch.setattr(chat,'iter_reply_deltas',lambda *a,**k:iter([{'text':'完整已生成正文'}]))
    async def go():
        gen=chat.stream_chat_response('perf','科研提问')
        while True:
            event=json.loads((await anext(gen)).decode()[5:])
            if event['type']=='perf':break
        await gen.aclose()
    asyncio.run(go())
    saved=store.load('perf')['messages']
    assert len(saved)==2 and saved[-1]['content']=='完整已生成正文'
    assert 'generation_status' not in saved[-1]
