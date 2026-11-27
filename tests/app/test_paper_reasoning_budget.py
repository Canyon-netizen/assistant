import copy,json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import chat,config as cfg,session

Q='方法如何工作，怎样固定与学习？控制在600字以内。'
S=[dict(n=1,paper_id='fixture',chunk_id=1,method_roles=['procedure'],snippet='The actor update uses fixed weights.')]

@pytest.fixture
def setup(tmp_path,monkeypatch):
 c=cfg.AppConfig();c.llm.provider='llama_cpp';c.llm.paper_reasoning_budget_tokens=1024;c.llm.effort_base_max_tokens=2048
 monkeypatch.setattr(cfg,'config',c);monkeypatch.setattr(cfg,'CONFIG_PATH',tmp_path/'config.json');store=session.SessionStore(tmp_path/'sessions');monkeypatch.setattr(chat,'get_store',lambda:store)
 monkeypatch.setattr(chat,'retrieve_sources_detailed',lambda *a,**kw:(copy.deepcopy(S),dict(state='ok',scoped=True,method_lookup=dict(state='used'))))
 calls=[]
 class Client:
  model='fixture';_runtime_provider='llama_cpp';api_key='llama_cpp';base_url='http://fixture.test/v1'
  def chat_full(self,system,user,**kw):calls.append(kw);return dict(text='原答 [1]。',reported_model='fixture')
 client=Client();monkeypatch.setattr(chat,'build_llm_client',lambda:(client,''));monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path));return c,store,client,calls


@pytest.mark.parametrize('mode',['send','edit','stream','fallback'])
def test_reading_paths_same_actual_request_control_and_saved_history(setup,monkeypatch,mode):
 import asyncio
 c,store,client,calls=setup;sid=store.create()['id']
 if mode=='stream':
  def stream(system,user,**kw):calls.append(kw);yield dict(text='原答 [1]。');yield dict(done=True,completion_observed=True,reported_model='fixture')
  client.iter_chat_full=stream
 if mode=='send':chat.send_message(sid,Q,thinking='low')
 elif mode=='edit':
  c.llm.reasoning_mode='low';store.append_message(sid,'user','old');store.append_message(sid,'assistant','old');chat.edit_and_regenerate(sid,0,Q)
 else:
  async def run():return [json.loads(e.decode()[6:]) async for e in chat.stream_chat_response(sid,Q,paper_id='fixture',thinking='low')]
  asyncio.run(run())
 assert len(calls)==1 and calls[0]['reasoning_budget_tokens']==1024 and calls[0]['max_tokens']==4096
 saved=session.SessionStore(store.dir).load(sid)['messages'][-1];assert saved['content']=='原答 [1]。'
 assert saved['generation_provenance']['requested_controls']==[dict(attempt=0,reasoning_budget_tokens=1024,max_tokens=4096,execution_verified=False)]


def test_default_off_and_unknown_scope_never_apply_budget(setup):
 c,store,_,calls=setup;sid=store.create()['id'];chat.send_message(sid,Q,thinking='off');assert 'reasoning_budget_tokens' not in calls[0]
 assert 'paper_reasoning_budget_tokens' not in chat._paper_reply_options('随便聊天',S,False)
 c.llm.paper_reasoning_budget_tokens=None;assert 'paper_reasoning_budget_tokens' not in chat._paper_reply_options(Q,S,True)


def test_relative_budget_error_has_no_model_call(setup):
 c,store,_,calls=setup;c.llm.paper_reasoning_budget_tokens=4096;sid=store.create()['id'];result=chat.send_message(sid,Q,thinking='low');assert not calls and result['error']
 assert result['session']['messages'][-1]['generation_error']['code']=='invalid_budget'


def test_settings_persist_null_and_strict_invalid_values_do_not_change_config(setup):
 c,_,_,_=setup;api=FastAPI();cfg.register_config_routes(api);client=TestClient(api)
 for value in [True,-1,'1024',1.5,32768]:
  res=client.put('/api/settings/llm',json=dict(paper_reasoning_budget_tokens=value));assert res.status_code==400 and c.llm.paper_reasoning_budget_tokens==1024
 assert client.put('/api/settings/llm',json=dict(paper_reasoning_budget_tokens=512)).status_code==200 and cfg.load_config().llm.paper_reasoning_budget_tokens==512
 assert client.put('/api/settings/llm',json=dict(paper_reasoning_budget_tokens=None)).status_code==200 and cfg.load_config().llm.paper_reasoning_budget_tokens is None


def test_new_budget_setting_write_failure_does_not_change_live_budget(setup,monkeypatch):
 c,_,_,_=setup;monkeypatch.setattr(cfg,'save_config',lambda *args:False);api=FastAPI();cfg.register_config_routes(api);client=TestClient(api)
 res=client.put('/api/settings/llm',json=dict(paper_reasoning_budget_tokens=512,temperature=0.2))
 assert res.status_code==503 and c.llm.paper_reasoning_budget_tokens==1024 and c.llm.temperature!=0.2


def test_budget_import_does_not_coerce_bool_or_string_and_keeps_existing(setup):
 c,_,_,_=setup
 applied,skipped=cfg._apply_import(dict(llm=dict(paper_reasoning_budget_tokens=True)))
 assert applied==0 and skipped and c.llm.paper_reasoning_budget_tokens==1024
 applied,skipped=cfg._apply_import(dict(llm=dict(paper_reasoning_budget_tokens=None)))
 assert applied==1 and not skipped and c.llm.paper_reasoning_budget_tokens is None
