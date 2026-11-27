"""frozen缓存不能写回可写但已签名的bundle；缓存失败不丢本次注册能力。"""
import json
from pathlib import Path
import pytest
from skills.router_registry import SkillRouterRegistry


def test_frozen_default_cache_writes_only_user_data_even_if_bundle_writable(tmp_path,monkeypatch):
    from core import paths
    bundle=tmp_path/'bundle/skills';bundle.mkdir(parents=True);old=bundle/'registry.json';old.write_text('{"skills":[],"metadata":{"legacy":{}}}')
    user=tmp_path/'user';monkeypatch.setattr(paths,'is_frozen',lambda:True);monkeypatch.setattr(paths,'data_root',lambda:user)
    reg=SkillRouterRegistry(str(bundle));reg.register('fixture',lambda:'ok',{'description':'fixture'})
    before=old.read_bytes();reg.save()
    assert old.read_bytes()==before and (user/'skills_registry.json').exists()
    fresh=SkillRouterRegistry(str(bundle));assert fresh.load() and 'fixture' in fresh._metadata and 'legacy' not in fresh._metadata


def test_frozen_readonly_user_cache_never_falls_back_to_bundle(tmp_path,monkeypatch):
    from core import paths
    bundle=tmp_path/'bundle/skills';bundle.mkdir(parents=True);blocked=tmp_path/'not-a-directory';blocked.write_text('blocked')
    monkeypatch.setattr(paths,'is_frozen',lambda:True);monkeypatch.setattr(paths,'data_root',lambda:blocked)
    reg=SkillRouterRegistry(str(bundle));reg.register('fixture',lambda:'ok')
    with pytest.raises(OSError):reg.save()
    assert not (bundle/'registry.json').exists() and reg.dispatch('fixture',{})['result']=='ok'


def test_optional_cache_failure_keeps_scanned_registry(monkeypatch,tmp_path):
    import skills.router_registry as module
    reg=SkillRouterRegistry(str(tmp_path))
    monkeypatch.setattr(module,'get_router_registry',lambda:reg)
    monkeypatch.setattr(reg,'load',lambda:False)
    def scan():reg.register('fixture',lambda:'ok');return 1
    monkeypatch.setattr(reg,'scan',scan);monkeypatch.setattr(reg,'save',lambda:(_ for _ in ()).throw(OSError('blocked')))
    assert module.init_router_registry().dispatch('fixture',{})['result']=='ok'
