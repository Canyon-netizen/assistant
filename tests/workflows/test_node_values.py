"""实际执行、账本与有界预览，不用同构实现代替生产代码。"""
import json
from pathlib import Path

import pytest
import yaml

from workflows import RunHistory, ValueRecorder, run_workflow
from workflows.values import MAX_VALUE_BYTES, MAX_RUN_VALUE_BYTES


def execute(tmp_path, monkeypatch, registry, capture=True, **options):
    monkeypatch.setenv('ASSISTANT_DATA_DIR', str(tmp_path))
    spec={'name':'node_values', 'params':{'paper':{'type':'string','default':'0704.0001'}, 'flag':{'type':'boolean','default':False}},
        'steps':[{'id':'first','skill':'unit_convert','params':{'value':25,'from_unit':'cm','to_unit':'m'},'accept':{'output_contains':'"value": 0.25'}},
            {'id':'second','skill':'unit_convert','depends_on':['first'],'params':{'value':'${steps.first.result.value}','from_unit':'m','to_unit':'cm'},'accept':{'output_contains':'"value": 25.0'}}]}
    spec.update(options.pop('spec', {}));path=tmp_path/'run.yaml';path.write_text(yaml.safe_dump(spec))
    return run_workflow(str(path),registry=registry,capture_values=capture,outputs_dir='',**options)


class Units:
    def call(self, name, **kwargs):
        from skills.math.unit_convert import run
        return run(**kwargs)


def test_opt_in_real_dependency_values_persist_and_types_survive_restart(tmp_path,monkeypatch):
    run=execute(tmp_path,monkeypatch,Units());summary=run.summary()
    assert run.status=='ok' and summary['acceptance']['passed']==2
    assert summary['steps'][1]['values']['inputs']['value']['params']['value']==.25
    assert summary['steps'][1]['values']['output']['value']['value']==25.0
    saved=RunHistory(tmp_path).get(run.run_id)
    assert saved['steps']==summary['steps']
    run.steps[1].result['value']=999
    assert RunHistory(tmp_path).get(run.run_id)['steps'][1]['values']['output']['value']['value']==25.0
    assert summary['steps'][0]['values']['inputs']['state']=='recorded'


def test_default_records_no_values_and_invalid_option_does_not_execute(tmp_path,monkeypatch):
    run=execute(tmp_path,monkeypatch,Units(),capture=False)
    assert all(s['values']=={'state':'not_recorded'} for s in run.summary()['steps'])
    assert 'inputs' not in json.dumps(run.summary())
    with pytest.raises(ValueError,match='布尔'):execute(tmp_path,monkeypatch,Units(),capture='false')


def test_failed_skill_reply_preserved_but_not_passed_down(tmp_path,monkeypatch):
    class Error:
        def call(self,*a,**k):return {'error':'没有实验数据','valid_params':['value']}
    run=execute(tmp_path,monkeypatch,Error())
    first,second=run.summary()['steps']
    assert run.status=='failed' and run.steps[0].result is None
    assert first['values']['output']['state']=='recorded'
    assert first['values']['output']['value']['error']=='没有实验数据'
    assert second['status']=='skipped' and second['values']['state']=='not_executed'


def test_exception_has_inputs_and_explicit_no_return(tmp_path,monkeypatch):
    class Error:
        def call(self,*a,**k):raise RuntimeError('计算失败')
    run=execute(tmp_path,monkeypatch,Error())
    values=run.summary()['steps'][0]['values']
    assert values['inputs']['value']['params']['value']==25
    assert values['output']['state']=='not_returned'


def test_credentials_and_known_echoes_masked_in_values_and_public_error(tmp_path,monkeypatch):
    secret='research-key-98765'
    class Echo:
        def call(self,*a,**k):return {'error':'失败 '+secret,'token':secret,'echo':secret}
    run=execute(tmp_path,monkeypatch,Echo(),spec={'params':{'api_key':{'type':'string','default':secret}}})
    public=json.dumps(run.summary(),ensure_ascii=False)
    saved=json.dumps(RunHistory(tmp_path).get(run.run_id),ensure_ascii=False)
    assert secret not in public and secret not in saved
    assert '[已打码]' in public and run.status=='partial'


def test_json_types_identifier_and_large_integer_precision():
    data={'paper':'0704.0001','flag':False,'paths':['a,b.pdf'],'n':9007199254740993,'nested':{'v':.25}}
    result=ValueRecorder().snapshot(data)
    assert result['value']['paper']=='0704.0001' and result['value']['flag'] is False
    assert result['value']['paths']==['a,b.pdf']
    assert result['value']['n']=={'$integer':'9007199254740993'}
    assert result['state']=='partial' and '大整数以文本保留精度' in result['reasons']


def test_depth_cycles_unknown_and_nonfinite_are_explicit_without_repr():
    class Dangerous:
        def __repr__(self):raise AssertionError('不能调用 repr')
    cyclic=[];cyclic.append(cyclic)
    for data,reason in [(cyclic,'循环引用'),(float('nan'),'非有限数值'),(Dangerous(),'非 JSON 对象')]:
        report=ValueRecorder().snapshot(data)
        assert report['state']=='partial' and reason in report['reasons']
        json.dumps(report,allow_nan=False)
    nested={};cursor=nested
    for _ in range(20):cursor['next']={};cursor=cursor['next']
    assert '嵌套过深' in ValueRecorder().snapshot(nested)['reasons']


def test_large_text_collections_and_total_value_bytes_are_bounded():
    recorder=ValueRecorder();data={str(i):'研究'*5000 for i in range(300)}
    reports=[recorder.snapshot(data) for _ in range(400)]
    encoded=[json.dumps(r,ensure_ascii=False).encode() for r in reports]
    assert all(len(raw)<=MAX_VALUE_BYTES for raw in encoded)
    assert sum(len(raw) for r,raw in zip(reports,encoded) if 'value' in r)<=MAX_RUN_VALUE_BYTES
    assert reports[0]['state']=='partial'
    assert reports[-1]['state']=='unavailable' and 'value' not in reports[-1]


def test_credentials_urls_are_masked_without_known_source():
    report=ValueRecorder().snapshot({'Authorization':'Bearer abc','cookie':'session=abc','link':'https://u:pw@host/path?api_key=abc&x=1'})
    assert report['redacted'] and report['state']=='partial'
    assert 'Bearer abc' not in json.dumps(report) and 'u:pw' not in json.dumps(report) and 'api_key=abc' not in json.dumps(report)


def test_escaped_text_budget_keeps_early_values_instead_of_discarding_everything():
    report=ValueRecorder().snapshot({'early':1,'text':'\n'*10000,'rest':['\\'*5000]*10})
    assert report['state']=='partial' and report['value']['early']==1
    assert len(json.dumps(report,ensure_ascii=False).encode())<=MAX_VALUE_BYTES


def test_snapshot_is_a_copy_and_does_not_mutate_execution_objects():
    original={'values':[25,False],'nested':{'paper':'0704.0001'}}
    report=ValueRecorder().snapshot(original)
    original['values'][0]=99
    assert report['value']['values'][0]==25
    report['value']['nested']['paper']='changed'
    assert original['nested']['paper']=='0704.0001'


def test_preview_failure_does_not_stop_actual_skill(tmp_path,monkeypatch):
    class Broken(dict):
        def items(self):raise RuntimeError('预览不可遍历')
    original=ValueRecorder.snapshot
    monkeypatch.setattr(ValueRecorder,'snapshot',lambda self,value:original(self,Broken(x=1)))
    run=execute(tmp_path,monkeypatch,Units())
    assert run.status=='ok' and run.summary()['acceptance']['passed']==2
    assert run.summary()['steps'][0]['values']['output']['state']=='unavailable'
