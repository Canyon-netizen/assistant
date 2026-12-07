"""试跑零写入，真实回读对数、重复请求与失败回滚。"""
import json
import stat
from unittest.mock import Mock

import pytest

from app.backend.project_directions import DirectionStore
from app.backend.research_projects import ProjectStore
from core.directions import active_profiles
from scripts.ops import migrate_directions as migration


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path/'data'
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(root))
    monkeypatch.delenv('ARXIV_DAILY_CONFIG', raising=False)
    path = tmp_path/'subscriptions.json'
    config = dict(version=1, subscriptions={
        'plain':dict(name='plain', keywords='query plain', categories=['cs.AI','cs.AI']),
        'profile':dict(name='profile', keywords=['ignored'], categories=['cs.LG','cs.AI'],
                       profile=dict(description='研究描述', lanes=[
                           dict(query_en='first', requirement='need one', kind='intent', lane_id='old/i1'),
                           dict(query_en='second', requirement='need two')])),
        'disabled':dict(name='disabled', keywords='skip', enabled=False)}, seen={'plain':['old-id']})
    path.write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8')
    return path, root, config


def test_dry_run_writes_nothing_and_lists_disabled(setup, capsys):
    path, root, config = setup
    before = path.read_bytes()
    entries = set(path.parent.iterdir())
    assert migration.main(['--config',str(path)]) == 0
    output = capsys.readouterr().out
    assert '2 条订阅' in output and '3 条检索式' in output and '2 个分类' in output
    assert '跳过未启用订阅：disabled' in output
    assert not root.exists() and path.read_bytes() == before
    assert set(path.parent.iterdir()) == entries


def test_apply_roundtrip_readonly_backup_and_idempotence(setup, capsys):
    path, root, config = setup
    original = path.read_bytes()
    assert migration.main(['--config',str(path),'--apply']) == 0
    projects = ProjectStore().list()
    assert len(projects) == 1 and 'disabled' in projects[0]['objective']
    profiles = active_profiles()
    assert [p['tag'] for p in profiles] == ['plain','profile']
    assert [lane['query_en'] for lane in profiles[1]['lanes']] == ['first','second']
    assert profiles[1]['lanes'][0]['kind'] == 'keyword'
    direction = DirectionStore().get(projects[0]['id'], 1)
    assert direction['source'] == 'migrated' and direction['status'] == 'active'
    assert migration.counts(direction['body']) == (2,3,2)
    backups = list(path.parent.glob(path.name+'.premigrate-*'))
    assert backups and all(p.read_bytes() == original for p in backups)
    assert all(p.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH) == 0 for p in backups)
    assert path.read_bytes() == original
    assert migration.main(['--config',str(path),'--apply']) == 0
    assert len(ProjectStore().list()) == 1
    assert len(DirectionStore().list(projects[0]['id'])['versions']) == 1
    assert ProjectStore().get(projects[0]['id'])['revision'] == 2
    assert path.read_bytes() == original


def test_count_mismatch_rolls_back_only_new_records(setup, monkeypatch, capsys):
    path, root, config = setup
    existing = ProjectStore().create(dict(title='保留课题', objective='保留目标', request_id='f'*32))
    bad = migration.migration_body(config)[0]
    bad['directions'].pop()
    monkeypatch.setattr(DirectionStore, 'get', Mock(return_value={'body':bad}))
    original = path.read_bytes()
    assert migration.main(['--config',str(path),'--apply']) == 2
    assert '订阅/方向数' in capsys.readouterr().out
    assert [p['id'] for p in ProjectStore().list()] == [existing['id']]
    with ProjectStore().connection() as conn:
        assert conn.execute('SELECT count(*) FROM project_directions').fetchone()[0] == 0
    assert path.read_bytes() == original


@pytest.mark.parametrize('name', ['x'*41, 'a/b'])
def test_bad_names_stop_before_any_writes(setup, name):
    path, root, config = setup
    config['subscriptions'] = {name:dict(keywords='q')}
    path.write_text(json.dumps(config), encoding='utf-8')
    assert migration.main(['--config',str(path),'--apply']) == 3
    assert not root.exists() and not list(path.parent.glob('*.premigrate-*'))


def test_replay_count_mismatch_does_not_delete_existing_project(setup, monkeypatch):
    path, root, config = setup
    assert migration.main(['--config',str(path),'--apply']) == 0
    original = active_profiles()
    monkeypatch.setattr(migration, 'verify_counts', Mock(side_effect=migration.CountMismatch('模拟回读不等')))
    assert migration.main(['--config',str(path),'--apply']) == 2
    assert active_profiles() == original and len(ProjectStore().list()) == 1


def test_all_disabled_dry_run_lists_skips_but_apply_does_not_create(setup, capsys):
    path, root, config = setup
    config['subscriptions'] = {'paused':dict(keywords='q', enabled=False)}
    path.write_text(json.dumps(config), encoding='utf-8')
    assert migration.main(['--config',str(path)]) == 0
    assert '跳过未启用订阅：paused' in capsys.readouterr().out
    assert migration.main(['--config',str(path),'--apply']) == 3
    assert not root.exists() and not list(path.parent.glob('*.premigrate-*'))
