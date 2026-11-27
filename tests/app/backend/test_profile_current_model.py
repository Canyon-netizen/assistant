"""当前配置、保存的档案与历史模型身份必须分开；真实API只读不触发生成。"""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.backend import profile, config
from app.backend.config import LLMSettings


@pytest.fixture
def manager(tmp_path,monkeypatch):
    llm=LLMSettings(provider='openai',llm_model='current-27B',ollama_model='stale-local-8B',
                  llm_base_url='http://127.0.0.1:9/v1',llm_api_key='fake-read-only-key')
    monkeypatch.setattr(config,'config',SimpleNamespace(llm=llm,general=SimpleNamespace()))
    monkeypatch.setattr(profile,'CURRENT_MARKER',tmp_path/'current_profile')
    mgr=profile.ProfileManager(tmp_path/'profiles')
    path=mgr.dir/'default.json';saved=json.loads(path.read_text())
    saved['llm']={'provider':'ollama','ollama_model':'saved-8B','llm_model':'unused-cloud'}
    path.write_text(json.dumps(saved));monkeypatch.setattr(profile,'_manager',mgr)
    return mgr,path,llm


def test_current_api_uses_actual_provider_model_without_writing_profile_or_generating(manager,monkeypatch):
    from app.backend import server,chat
    mgr,path,llm=manager;before=path.read_bytes()
    monkeypatch.setattr(chat,'generate_reply_full',lambda *a,**kw:pytest.fail('只读身份不得生成'))
    monkeypatch.setattr(config,'save_config',lambda *a,**kw:pytest.fail('读身份不得保存配置'))
    with TestClient(server.app) as client:r=client.get('/profile/current')
    assert r.status_code==200
    data=r.json();assert data['model']=='current-27B' and data['provider']=='openai'
    assert data['profile_model']=='saved-8B' and data['model_basis']=='current_settings'
    assert path.read_bytes()==before and llm.llm_model=='current-27B'
    assert 'fake-read-only-key' not in json.dumps(data)


@pytest.mark.parametrize('provider,cloud,local,expected',[
    ('openai','remote-A','old-local','remote-A'),
    ('anthropic','remote-B','old-local','remote-B'),
    ('ollama','old-cloud','local-C','local-C'),
])
def test_provider_specific_current_and_saved_model(manager,provider,cloud,local,expected):
    mgr,path,llm=manager;llm.provider=provider;llm.llm_model=cloud;llm.ollama_model=local
    data=json.loads(path.read_text());data['llm'].update(provider=provider,llm_model=cloud,ollama_model=local)
    path.write_text(json.dumps(data))
    assert mgr.current_profile_info()['model']==expected
    assert mgr.current_profile_info()['profile_model']==expected
    assert mgr.list_profiles()[0]['model']==expected


def test_unread_current_config_keeps_saved_model_separate(manager,monkeypatch):
    mgr,_,_=manager;monkeypatch.setattr(profile,'_snapshot_current_settings',lambda:{})
    out=mgr.current_profile_info()
    assert out['model']=='' and out['provider']=='' and out['model_basis']=='unavailable'
    assert out['profile_model']=='saved-8B'


def test_active_fallback_route_preserves_current_and_snapshot_basis(manager):
    from fastapi import FastAPI
    app = FastAPI()
    profile.register_profile_routes(app)
    with TestClient(app) as client:
        data = client.get('/profile/active').json()
    assert data['model'] == 'current-27B' and data['provider'] == 'openai'
    assert data['model_basis'] == 'current_settings' and data['profile_model'] == 'saved-8B'
