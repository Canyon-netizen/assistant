"""固定任务材料进入真实报告包；软件来源交接不证明论文理解或实验成功。"""
import base64
import copy
import hashlib
import json
import sqlite3
import time
import zipfile
from pathlib import Path

import pytest
from tests.app.test_project_excerpts import setup as excerpt_setup, material_setup, quoted, PID, RID, API, PAPER
from tests.app.test_project_materials import plan
from app.backend import workflows_api as c7
from app.backend import task_workflows
from app.backend.tasks import TaskStore
from skills.registry import SkillRegistry
from workflows.history import RunHistory
from workflows.report_materials import selected, attach

ROOT=Path(__file__).resolve().parents[2]
RUN='/api/workflows/experiment_report/run'

# ⚠⚠ 2026-10-22（清 F811）：参数名 `excerpt_setup` **必须**与 fixture 名一致
#   （pytest 按**参数名**去解析 fixture）⇒ 模块级那份 import 不能删、
#   参数名也不能改 ⇒ 保留这份遮蔽，用 noqa 抑制注释（规则 F811）记下理由。
@pytest.fixture
def setup(excerpt_setup,monkeypatch):  # noqa: F811
    client,root,_,sent=excerpt_setup
    material=quoted(client)
    created=plan(client,material).json()['plan']
    approved=client.post(API+'/plans/'+RID+'/approve',json={'revision':created['revision'],'project_revision':4,'due_at':2000000000})
    assert approved.status_code==200,approved.text
    tid=approved.json()['plan']['task_ids'][0]
    for attr in ('_RUN_PROGRESS','_RUN_T0','_RUN_TASK_T0'):monkeypatch.setattr(c7,attr,{})
    monkeypatch.setattr(c7,'_RUN_ORDER',[])
    monkeypatch.setattr(c7,'_templates_dir',lambda:ROOT/'workflows/templates')
    monkeypatch.setattr(c7,'_registry',lambda:SkillRegistry.from_dir(str(ROOT/'skills')))
    monkeypatch.setattr(c7,'_llm',lambda:None);monkeypatch.setattr(c7,'_hub',lambda:None)
    monkeypatch.setattr(c7,'_install_llm_client_hook',lambda:None);monkeypatch.setattr(c7,'_install_arxiv_rewrite_hook',lambda:None)
    c7.register_workflow_routes(client.app)
    inputs=root/'input';inputs.mkdir();(inputs/'notes.md').write_text('既有观察笔记；没有实验测量值。')
    return client,root,tid,material,inputs,sent

def body(setup,**changes):
    _,_,tid,_,inputs,_=setup
    return dict(params={'result_root':str(inputs),'title':'材料软件验证'},task_id=tid,run_id='task-material-test',async_=1,interactive_human=True,**changes)

def request(setup,**changes):
    b=body(setup,**changes);b['async']=b.pop('async_');return b

def finish(client,rid='task-material-test'):
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        response=client.get('/api/workflows/runs/'+rid);assert response.status_code==200,response.text
        run=response.json()
        if run['status'] not in ('pending','running'):return run
        time.sleep(.01)
    pytest.fail('真实运行未在 4 秒内完成')

def manifest(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        sources=json.loads(z.read('sources.json'))
        files={name:z.read(name) for name in z.namelist()}
    return sources,files

@pytest.mark.parametrize('enabled',[False,True])
def test_report_zip_opt_in_uses_frozen_material_without_writing_inputs(setup,enabled):
    client,root,tid,material,inputs,sent=setup
    before={p.name:p.read_bytes() for p in inputs.iterdir()}
    # 当前原文消失也不能替换批准时快照；报告附件不依赖论文库仍在。
    with sqlite3.connect(root/'papers.db') as conn:conn.execute('UPDATE chunks SET text=?',('different current source',))
    root.joinpath('papers.db').rename(root/'old-papers.db')
    response=client.post(RUN,json=request(setup,**({'report_literature':True} if enabled else {})))
    assert response.status_code==200,response.text
    assert response.json().get('report_literature',False) is enabled
    run=finish(client);step=run['steps'][0]
    assert run['status']=='partial' and step['status']=='ok'
    assert 'setup 章节没有数据源' in step['warning'] and 'results 章节没有数据源' in step['warning']
    assert TaskStore().get(tid)['task_status']=='pending' and sent==[]
    assert {p.name:p.read_bytes() for p in inputs.iterdir()}==before
    persisted=RunHistory().get(run['run_id']);assert persisted['task_context']['plan']['literature']==material
    sources,files=manifest(step['bundle_path'])
    imported=[s for s in sources if s['path'].startswith('task-literature-')]
    assert len(imported)==int(enabled)
    assert persisted.get('report_literature',False) is enabled
    if enabled:
        source=imported[0];payload=next(raw for name,raw in files.items() if name.endswith('/'+source['path']))
        assert json.loads(payload)==material and hashlib.sha256(payload).hexdigest()==source['sha256']
        assert source['size_bytes']==len(payload) and source['state']=='ok'
        assert step['task_literature']['state']=='saved'
        text=Path(step['output_path']).read_text()
        assert material['sha256'] in text and material['packet']['excerpts'][0]['text'] in text
        assert '不据此补齐配置、指标' in text
    # 下载端点实际读取已保存 ZIP，不重跑生成器。
    download=client.get('/api/workflows/output/download',params={'path':step['bundle_path']})
    assert download.status_code==200 and download.content==Path(step['bundle_path']).read_bytes()
    replay=client.post(RUN,json=request(setup,**({'report_literature':True} if enabled else {})))
    assert replay.status_code==200 and replay.json()['replayed'] is True
    assert replay.json().get('report_literature',False) is enabled
    assert RunHistory().list()['total']==1


def test_same_run_toggle_conflict_does_not_reexecute(setup):
    client,*_=setup
    assert client.post(RUN,json=request(setup,report_literature=True)).status_code==200
    finish(client)
    r=client.post(RUN,json=request(setup));assert r.status_code==409
    assert RunHistory().list()['total']==1

@pytest.mark.parametrize('value',['true',1,None])
def test_non_boolean_choice_rejected_before_execution(setup,value):
    client,*_=setup
    r=client.post(RUN,json=request(setup,report_literature=value))
    assert r.status_code==422 and RunHistory().list()['total']==0


def test_no_task_or_other_workflow_cannot_attach(setup):
    client,*_=setup;b=request(setup,report_literature=True);b.pop('task_id')
    assert client.post(RUN,json=b).status_code==422
    with pytest.raises(ValueError):task_workflows.request_hash('paper_deep_read',request(setup,report_literature=True))
    assert RunHistory().list()['total']==0


def test_false_choice_preserves_old_request_fingerprint(setup):
    b=request(setup);a=task_workflows.request_hash('experiment_report',b)
    assert a==task_workflows.request_hash('experiment_report',dict(b,report_literature=False))
    value={key:b.get(key) for key in ('task_id','params','interactive_human')}
    value.update(name='experiment_report',capture_values=False)
    old=hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    assert old==a


def test_missing_or_damaged_material_not_empty_background(setup):
    _,_,tid,*_=setup;context=task_workflows.context(tid)
    missing=copy.deepcopy(context);missing['plan'].pop('literature');missing['plan']['schema']=1
    with pytest.raises(ValueError,match='没有批准时文献'):selected('experiment_report',missing,True)
    context['plan']['literature']['sha256']='0'*64
    with pytest.raises(ValueError):selected('experiment_report',context,True)
    with pytest.raises(ValueError):RunHistory().start('experiment_report',run_id='no-task',report_literature=True)


def test_invalid_history_option_is_unreadable(setup):
    client,root,*_=setup
    assert client.post(RUN,json=request(setup,report_literature=True)).status_code==200
    finish(client)
    with sqlite3.connect(root/'workflow_history.db') as conn:
        raw=conn.execute('SELECT payload FROM workflow_runs').fetchone()[0];p=json.loads(raw);p['report_literature']='true'
        conn.execute('UPDATE workflow_runs SET payload=?',(json.dumps(p),))
    with pytest.raises(OSError):RunHistory().get('task-material-test')


def report_result(setup):
    from skills.research.report_generator import run
    return run(action='generate',root=str(setup[4]))


def test_attachment_copies_report_and_preserves_experiment_missing_state(setup):
    result=report_result(setup);original=copy.deepcopy(result);material=setup[3]
    actual=attach(result,material,setup[2])
    assert result==original and actual['missing']==original['missing']
    assert actual['warnings']==original['warnings'] and actual['assets_total']==original['assets_total']
    assert actual['task_literature']['state']=='prepared'
    assert attach({'error':'没有实验材料'},material,setup[2])=={'error':'没有实验材料'}

@pytest.mark.parametrize('damage',['name','name_case','directory_prefix','count','bytes','encoding','missing'])
def test_material_delivery_limits_and_collisions_are_errors(setup,damage):
    result=report_result(setup);delivery=result['report_delivery'];material=setup[3]
    if damage in ('name','name_case','directory_prefix'):
        name='task-literature-'+material['sha256']+'.json'
        if damage=='name_case':name=name.upper()
        if damage=='directory_prefix':name+='/notes.md'
        delivery['files'].append({'path':name,'sha256':'0'*64,'data':''})
    elif damage=='count':delivery['manifest']=[copy.deepcopy(delivery['manifest'][0]) for _ in range(100)]
    elif damage=='bytes':
        raw=b'x'*(2*1024*1024);delivery['files']=[{'path':str(n),'data':base64.b64encode(raw).decode(),'sha256':hashlib.sha256(raw).hexdigest()} for n in range(8)]
    elif damage=='encoding':delivery['files'][0]['data']='!bad!'
    else:result.pop('report_delivery')
    original=copy.deepcopy(result)
    reason={'name':'名称冲突','name_case':'名称冲突','directory_prefix':'名称冲突','count':'100 项','bytes':'16 MiB','missing':'没有完整'}.get(damage)
    with pytest.raises(ValueError,match=reason):attach(result,material,setup[2])
    assert result==original


def test_empty_result_directory_does_not_become_success_with_literature(setup):
    client,_,_,_,inputs,_=setup;inputs.joinpath('notes.md').unlink()
    r=client.post(RUN,json=request(setup,report_literature=True));assert r.status_code==200,r.text
    run=finish(client);assert run['status']=='failed' and not run['steps'][0].get('bundle_path')
