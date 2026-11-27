"""个人定义须能往返、拒绝丢失更新，并固定到运行提交时的内容。"""
from pathlib import Path

import pytest

from workflows import DefinitionStore, DefinitionConflict, validate_source

SOURCE = '''# 用户的实验设置与说明须原样保留
name: experiment_units
description: 实验长度单位归一化
params:
  value: {type: number, default: 25}
  paper: {type: string, default: "0704.0001"}
  flag: {type: boolean, default: false}
  paths: {type: array, default: ["a,b.pdf"]}
steps:
  - id: convert
    skill: unit_convert
    params: {value: "${value}", from_unit: cm, to_unit: m}
    accept: {output_contains: '"value": 0.25'}
'''


def test_round_trip_and_restart_preserve_source_and_types(tmp_path):
    store = DefinitionStore(tmp_path)
    saved = store.save('experiment_units', SOURCE)
    reopened = DefinitionStore(tmp_path).read('experiment_units')
    assert reopened['yaml'] == SOURCE and reopened['revision'] == saved['revision']
    spec = validate_source(reopened['yaml'])
    assert spec['params']['paper']['default'] == '0704.0001'
    assert spec['params']['flag']['default'] is False
    assert spec['params']['paths']['default'] == ['a,b.pdf']
    assert spec['steps'][0]['accept'] == {'output_contains': '"value": 0.25'}


def test_create_and_stale_update_cannot_overwrite(tmp_path):
    store = DefinitionStore(tmp_path)
    old = store.save('experiment_units', SOURCE)
    with pytest.raises(DefinitionConflict):
        store.save('experiment_units', SOURCE.replace('25}', '100}'))
    changed = SOURCE.replace('25}', '100}')
    new = store.save('experiment_units', changed, old['revision'])
    with pytest.raises(DefinitionConflict):
        store.save('experiment_units', SOURCE, old['revision'])
    assert store.read('experiment_units')['yaml'] == changed
    assert new['revision'] != old['revision']


def test_builtin_is_readonly_and_copy_is_separate(tmp_path):
    builtins = tmp_path / 'resources'; builtins.mkdir()
    (builtins / 'experiment_units.yaml').write_text(SOURCE)
    store = DefinitionStore(tmp_path / 'data', builtins)
    assert store.read('experiment_units')['editable'] is False
    with pytest.raises(DefinitionConflict):
        store.save('experiment_units', SOURCE)
    copied = SOURCE.replace('name: experiment_units', 'name: mine')
    store.save('mine', copied)
    assert (builtins / 'experiment_units.yaml').read_text() == SOURCE


def test_execution_snapshot_does_not_change_with_edits(tmp_path):
    store = DefinitionStore(tmp_path)
    old = store.save('experiment_units', SOURCE)
    path = store.execution_path('experiment_units')
    store.save('experiment_units', SOURCE.replace('25}', '100}'), old['revision'])
    assert path.read_text() == SOURCE
    assert store.execution_path('experiment_units') != path


def test_failed_atomic_replace_preserves_previous_definition(tmp_path, monkeypatch):
    from workflows import definitions
    store = DefinitionStore(tmp_path)
    old = store.save('experiment_units', SOURCE)
    replace = definitions.os.replace
    def fail(src, dst):
        if Path(dst).name == 'experiment_units.yaml':
            raise OSError('disk full')
        return replace(src, dst)
    monkeypatch.setattr(definitions.os, 'replace', fail)
    with pytest.raises(OSError):
        store.save('experiment_units', SOURCE.replace('25}', '100}'), old['revision'])
    assert store.read('experiment_units')['yaml'] == SOURCE
    assert not list(tmp_path.glob('.writing-*'))


def test_symlink_cannot_read_or_write_outside_data(tmp_path):
    outside = tmp_path / 'outside.yaml'; outside.write_text(SOURCE)
    root = tmp_path / 'data'; root.mkdir()
    (root / 'experiment_units.yaml').symlink_to(outside)
    store = DefinitionStore(root)
    with pytest.raises(ValueError): store.read('experiment_units')
    with pytest.raises(ValueError): store.save('experiment_units', SOURCE)
    assert outside.read_text() == SOURCE


@pytest.mark.parametrize('source', [
    '[]', '', SOURCE + '\nname: other\n', SOURCE.replace('experiment_units', '../escape'),
    SOURCE.replace('skill: unit_convert', 'type: branch'),
    SOURCE.replace('skill: unit_convert', 'skill: unit_convert\n    condition: true'),
    SOURCE.replace('skill: unit_convert', 'skill: unit_convert\n    on_error: retry:2'),
    SOURCE.replace('skill: unit_convert', 'type: skill'),
    SOURCE.replace('skill: unit_convert', 'skill: unit_convert\n    depends_on: [missing]'),
    SOURCE.replace('skill: unit_convert', 'skill: unit_convert\n    depends_on: [convert]'),
    SOURCE.replace('skill: unit_convert', 'skill: unit_convert\n    depends_on: convert'),
    SOURCE.replace('output_contains', 'invented_accept'),
    SOURCE.replace('type: number', 'type: imaginary'),
    SOURCE.replace('type: number, default: 25', 'type: integer, default: 2.5'),
    SOURCE.replace('default: 25', 'default: .nan'),
    SOURCE.replace('params: {value:', 'params: [value:'),
    SOURCE.replace('skill: unit_convert', 'type: [skill]'),
])
def test_invalid_definition_rejected_before_any_write(tmp_path, source):
    with pytest.raises(ValueError):
        DefinitionStore(tmp_path).save('experiment_units', source)
    assert not list(tmp_path.rglob('*.yaml'))


def test_corrupt_item_is_reported_without_hiding_healthy_definitions(tmp_path):
    store = DefinitionStore(tmp_path)
    store.save('experiment_units', SOURCE)
    (tmp_path / 'broken.yaml').write_text('name: broken\nsteps: wrong')
    items, errors = store.scan()
    assert [spec['name'] for spec, _ in items] == ['experiment_units']
    assert errors[0]['name'] == 'broken'
