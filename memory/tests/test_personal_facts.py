"""真实事实文件：损坏不覆盖、原子失败不假成功、跨实例读改写不丢项。"""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from memory import LongTermMemory
from memory import long_term


def test_existing_facts_and_chat_switch_share_one_file_and_survive_instances(tmp_path):
    store = LongTermMemory(tmp_path)
    assert store.remember('direction', {'field': 'retrieval'})
    assert store.snapshot().get('chat_enabled', False) is False
    store.set_chat_enabled(True)
    fresh = LongTermMemory(tmp_path)
    assert fresh.snapshot().get('chat_enabled') is True
    assert fresh.recall('direction') == {'field': 'retrieval'}
    assert fresh.snapshot().get('chat_enabled') is True
    assert store.remember('preference', '中文证据')
    assert fresh.forget('direction')
    assert fresh.snapshot()['facts'] == store.snapshot()['facts']
    store.set_chat_enabled(False)
    assert fresh.snapshot()['facts']['preference']['value'] == '中文证据'


@pytest.mark.parametrize('raw', ['{broken', '[]', '{"facts":null}', '{"facts":{"x":3}}',
                                '{"facts":{},"chat_enabled":"false"}',
                                '{"facts":{},"facts":{"x":{"value":"duplicate"}}}'])
def test_invalid_storage_is_preserved_and_never_reported_as_saved(tmp_path, raw):
    store = LongTermMemory(tmp_path); path = store._facts_path()
    path.parent.mkdir(); path.write_text(raw)
    with pytest.raises((ValueError, TypeError)): store.snapshot()
    assert store.remember('new', 'v') is False
    assert store.forget('x') is False
    with pytest.raises(ValueError): store.set_chat_enabled(True)
    assert path.read_text() == raw


def test_replace_failure_keeps_old_bytes_and_cleans_temporary_file(tmp_path, monkeypatch):
    store = LongTermMemory(tmp_path); store.put_fact('direction', 'old')
    original = store._facts_path().read_bytes()
    def denied(*a): raise OSError('injected atomic failure')
    monkeypatch.setattr(long_term.os, 'replace', denied)
    assert store.remember('direction', 'new') is False
    assert store.forget('direction') is False
    with pytest.raises(OSError): store.set_chat_enabled(True)
    assert store._facts_path().read_bytes() == original
    assert list(store._facts_path().parent.glob('.profile-*')) == []


def test_distinct_instances_update_and_toggle_without_losing_facts(tmp_path):
    def update(i):
        store = LongTermMemory(tmp_path)
        store.put_fact('fact-' + str(i), i)
        store.set_chat_enabled(True)
        store.recall('fact-' + str(i))
    with ThreadPoolExecutor(max_workers=8) as pool: list(pool.map(update, range(40)))
    snapshot = LongTermMemory(tmp_path).snapshot()
    assert snapshot['chat_enabled'] is True
    assert {k: v['value'] for k, v in snapshot['facts'].items()} == {'fact-' + str(i): i for i in range(40)}


def test_file_bounds_and_non_regular_sources_are_refused(tmp_path, monkeypatch):
    store = LongTermMemory(tmp_path); path = store._facts_path(); path.parent.mkdir()
    monkeypatch.setattr(long_term, 'MAX_PROFILE_BYTES', 80)
    path.write_text(json.dumps({'facts': {}, 'extra': 'x' * 200}))
    with pytest.raises(ValueError): store.snapshot()
    path.unlink(); path.mkdir()
    with pytest.raises(ValueError): store.snapshot()
    path.rmdir(); outside = tmp_path / 'outside.json'; outside.write_text('{"facts":{}}')
    path.symlink_to(outside)
    with pytest.raises(ValueError): store.put_fact('new', 'v')
    assert outside.read_text() == '{"facts":{}}'
