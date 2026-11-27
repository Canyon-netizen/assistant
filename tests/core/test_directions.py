"""方向契约边界及只读加载；所有库均在临时目录。"""
import copy
import sqlite3
from unittest.mock import patch

import pytest

from core.directions import validate_body, active_profiles, active_versions, to_subscription
from app.backend.research_projects import ProjectStore
from app.backend.project_directions import DirectionStore


def body(tag='RL'):
    return {'directions': [{'tag': tag, 'description': '研究方向', 'categories': ['cs.AI'],
                            'lanes': [{'query_en': 'reinforcement learning', 'requirement': '研究需求'}],
                            'exclude': []}], 'note': ''}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))


def activate(path, pid, tag='RL'):
    projects = ProjectStore(path)
    projects.create(dict(title='研究', objective='目标', request_id=pid))
    store = DirectionStore(projects)
    store.create_draft(pid, body(tag), source='user', request_id=pid)
    store.confirm(pid, 1, 1)
    return projects


def test_normalization_and_exact_upper_boundaries():
    value = body(' '+ '方'*40+' ')
    item = value['directions'][0]
    item.update(description='描'*300, categories=[' cs.AI ', 'cs.AI'], exclude=['排'*60]*20)
    item['lanes'] = [{'lane_id': 'untrusted', 'query_en': ' q ', 'requirement': ' need '}]*6
    value['note'] = '注'*500
    normalized = validate_body(value)
    assert normalized['directions'][0]['categories'] == ['cs.AI']
    assert normalized['directions'][0]['lanes'][-1] == dict(
        lane_id='方'*40+'/k6', kind='keyword', query_en='q', requirement='need')
    assert normalized['note'] == '注'*500
    assert item['lanes'][0]['lane_id'] == 'untrusted'
    value = body()
    value['directions'] = [dict(copy.deepcopy(value['directions'][0]), tag=str(i)) for i in range(8)]
    assert len(validate_body(value)['directions']) == 8
    value['directions'][0]['lanes'][0]['query_en'] = 'q'*300
    value['directions'][0]['categories'] = ['cs.A'+str(i) for i in range(10)]
    assert len(validate_body(value)['directions'][0]['categories']) == 10


@pytest.mark.parametrize('key,value', [
    ('tag',''), ('tag','x'*41), ('tag','a/b'), ('tag',None),
    ('description',''), ('description','x'*301), ('description',3),
    ('categories',['cs.AI']*11), ('categories',['1cs']), ('categories',['a/b']),
    ('categories',['a'*41]), ('categories','cs.AI'),
    ('lanes',[]), ('lanes',[{'query_en':'q'}]*7), ('lanes',[{'query_en':' '}]),
    ('lanes',[{'query_en':'q'*301}]), ('lanes',[{'query_en':3}]),
    ('lanes',[{'query_en':'q','kind':'intent'}]), ('lanes',[{'query_en':'q','requirement':4}]),
    ('exclude',['x']*21), ('exclude',['']), ('exclude',['x'*61]), ('exclude','x'),
])
def test_invalid_direction_fields_name_the_item(key, value):
    value_body = body()
    value_body['directions'][0][key] = value
    with pytest.raises(ValueError, match=key):
        validate_body(value_body)


@pytest.mark.parametrize('value', [None, [], {}, {'directions': []}, {'directions':[None]},
                                   {'directions':[body()['directions'][0]]*9}])
def test_invalid_body(value):
    with pytest.raises(ValueError):
        validate_body(value)


def test_duplicate_tags_and_note():
    value = body()
    value['directions'] *= 2
    with pytest.raises(ValueError, match='唯一'):
        validate_body(value)
    for note in ('x'*501, 3):
        value = dict(body(), note=note)
        with pytest.raises(ValueError, match='note'):
            validate_body(value)


def test_missing_database_and_tables_do_not_create_anything(tmp_path):
    path = tmp_path/'absent'/'projects.db'
    assert active_profiles(path) == [] and active_versions(path) == {}
    assert not path.parent.exists()
    path = tmp_path/'empty.db'
    with sqlite3.connect(path):
        pass
    before = path.read_bytes()
    assert active_profiles(path) == [] and active_versions(path) == {}
    assert path.read_bytes() == before


def test_active_only_collision_and_read_only_uri(tmp_path):
    path = tmp_path/'projects.db'
    projects = activate(path, 'a'*32)
    activate(path, 'b'*32)
    activate(path, 'c'*32, 'RL-2')
    activate(path, 'd'*32, 'archived')
    projects.update('d'*32, dict(status='archived', revision=2))
    projects.create(dict(title='草稿', objective='目标', request_id='e'*32))
    DirectionStore(projects).create_draft('e'*32, body('draft'), source='user', request_id='e'*32)
    before = path.read_bytes()
    with patch('core.directions.sqlite3.connect', wraps=sqlite3.connect) as connect:
        profiles = active_profiles(path)
    assert all(call.args[0].endswith('?mode=ro') and call.kwargs['uri'] for call in connect.call_args_list)
    assert [p['tag'] for p in profiles] == ['RL','RL-3','RL-2']
    assert profiles[1]['lanes'][0]['lane_id'] == 'RL-3/k1'
    assert active_versions(path) == {'a'*32:1, 'b'*32:1, 'c'*32:1}
    assert path.read_bytes() == before
    sub = to_subscription(profiles[0])
    assert sub == dict(name='RL', keywords=['reinforcement learning'], categories=['cs.AI'],
                       max_results=5, enabled=True, profile=dict(description='研究方向', lanes=profiles[0]['lanes']))
