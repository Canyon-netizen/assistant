"""画布转换须与真实执行契约一致，并保留未编辑的源片段。"""
import copy
import json
from pathlib import Path

import pytest
import yaml

from workflows import canvas_definition, DefinitionStore, run_workflow

SOURCE = '''# 实验来源与用户注释
name: lab_canvas
description: 实验单位归一化 # 保留标题注释
params:
  paper: {type: string, default: "0704.0001"} # 编号原文
  reuse: {type: boolean, default: false}
  paths: {type: array, default: ["a,b.pdf"]}
extra: {flag: false, unit: "cm"}
steps:
  - id: convert # 用户对第一步的说明
    skill: unit_convert
    params: {value: 25, from_unit: cm, to_unit: m}
    accept: {output_contains: '"value": 0.25'}
'''


def test_read_is_exact_and_returns_real_definition():
    read = canvas_definition(SOURCE)
    assert read['yaml'] == SOURCE and read['rewritten'] is False
    assert read['spec']['steps'][0]['accept']['output_contains'] == '"value": 0.25'


def test_layout_only_preserves_every_original_byte():
    spec = canvas_definition(SOURCE)['spec']
    spec['editor'] = {'layout': {'convert': {'x': 260, 'y': -40}}}
    changed = canvas_definition(SOURCE, spec)
    assert changed['yaml'].startswith(SOURCE)
    assert changed['spec']['editor']['layout']['convert'] == {'x': 260, 'y': -40}


def test_leaf_change_preserves_unedited_comments_fields_and_types():
    spec = canvas_definition(SOURCE)['spec']
    spec['steps'][0]['params']['value'] = 100
    spec['steps'][0]['accept']['output_contains'] = '"value": 1.0'
    changed = canvas_definition(SOURCE, spec)
    expected = SOURCE.replace('value: 25', 'value: 100').replace('output_contains: \'"value": 0.25\'', 'output_contains: "\\\"value\\\": 1.0"')
    assert changed['yaml'] == expected
    assert changed['spec']['params'] == spec['params']
    assert changed['spec']['extra'] == spec['extra']


def test_nested_false_to_zero_is_not_silently_ignored():
    spec = canvas_definition(SOURCE)['spec']; spec['extra']['flag'] = 0
    changed = canvas_definition(SOURCE, spec)
    assert type(changed['spec']['extra']['flag']) is int


@pytest.mark.parametrize('flow', [False, True])
@pytest.mark.parametrize('end_marker', [False, True])
def test_add_field_supports_flow_and_document_end(flow, end_marker):
    source = json.dumps(yaml.safe_load(SOURCE)) if flow else SOURCE
    if end_marker: source = '---\n' + source + '\n...\n'
    spec = canvas_definition(source)['spec']; spec['editor'] = {'layout': {}}
    assert canvas_definition(source, spec)['spec']['editor'] == {'layout': {}}


def test_canvas_saved_definition_executes_real_skills_and_dependency(tmp_path):
    spec = canvas_definition(SOURCE)['spec']
    spec['steps'].append({'id': 'reverse', 'skill': 'unit_convert', 'depends_on': ['convert'],
        'params': {'value': '${steps.convert.result.value}', 'from_unit': 'm', 'to_unit': 'cm'},
        'accept': {'output_contains': '"value": 25.0'}})
    rendered = canvas_definition(SOURCE, spec)['yaml']
    DefinitionStore(tmp_path).save('lab_canvas', rendered)
    class Registry:
        def call(self, name, **kwargs):
            from skills.math.unit_convert import run
            assert name == 'unit_convert'
            return run(**kwargs)
    result = run_workflow(DefinitionStore(tmp_path).execution_path('lab_canvas'), registry=Registry())
    assert result.status == 'ok' and len(result.steps) == 2
    assert result.steps[1].result['value'] == 25.0
    assert all(s.accept == 'passed' for s in result.steps)


def test_legacy_nodes_does_not_generate_a_second_list():
    source = SOURCE.replace('steps:', 'nodes:')
    spec = canvas_definition(source)['spec']; spec['steps'][0]['params']['value'] = 100
    result = canvas_definition(source, spec)
    assert '\nsteps:' not in result['yaml']
    assert result['spec']['steps'][0]['params']['value'] == 100


def test_alias_rewrite_is_explicitly_rejected():
    source = SOURCE.replace('extra: {flag: false, unit: "cm"}', 'extra: &a {flag: false}\nother: *a')
    spec = canvas_definition(source)['spec']; spec['description'] = 'changed'
    with pytest.raises(ValueError, match='锚点'): canvas_definition(source, spec)
    assert canvas_definition(source)['yaml'] == source


def test_large_integer_does_not_get_rounded_through_browser_json():
    source = SOURCE.replace('extra: {flag: false, unit: "cm"}', 'extra: {measurement_id: 9007199254740993}')
    read = canvas_definition(source)
    assert read['editable'] is False and read['yaml'] == source
    rounded = copy.deepcopy(read['spec']); rounded['extra']['measurement_id'] = 9007199254740992
    with pytest.raises(ValueError, match='整数精度'): canvas_definition(source, rounded)


def test_new_large_integer_in_proposal_is_rejected():
    spec = canvas_definition(SOURCE)['spec']
    spec['extra']['measurement_id'] = 9007199254740992
    with pytest.raises(ValueError, match='整数精度'): canvas_definition(SOURCE, spec)


@pytest.mark.parametrize('change', ['cycle', 'missing', 'unsupported', 'lost_field', 'nan'])
def test_invalid_or_destructive_proposal_rejected(change):
    spec = canvas_definition(SOURCE)['spec']
    if change == 'cycle': spec['steps'][0]['depends_on'] = ['convert']
    if change == 'missing': spec['steps'][0]['depends_on'] = ['missing']
    if change == 'unsupported': spec['steps'][0]['type'] = 'branch'
    if change == 'lost_field': del spec['extra']
    if change == 'nan': spec['extra']['flag'] = float('nan')
    with pytest.raises(ValueError): canvas_definition(SOURCE, spec)


def test_all_real_templates_roundtrip_with_layout():
    for path in (Path(__file__).resolve().parents[2] / 'workflows/templates').glob('*.yaml'):
        source = path.read_text()
        spec = canvas_definition(source)['spec']
        original = copy.deepcopy(spec)
        spec['editor'] = {'layout': {s['id']: {'x': i * 280, 'y': 20} for i, s in enumerate(spec['steps'])}}
        result = canvas_definition(source, spec)
        assert result['yaml'].startswith(source), path.name
        result['spec'].pop('editor')
        assert result['spec'] == original, path.name
