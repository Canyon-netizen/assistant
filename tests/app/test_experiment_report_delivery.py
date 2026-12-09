"""内置模板、真实技能、任务与账本串联：离线也有实际报告和可下载材料包。"""
import base64
import hashlib
import io
import json
import sqlite3
import time
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.backend import workflows_api as c7
from app.backend.proactive_api import register_proactive_routes
from app.backend.tasks import TaskStore
from core import report_delivery
from skills.registry import SkillRegistry
from workflows.history import RunHistory, TERMINAL

BASE='/api/proactive/task-reminders'

@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path));monkeypatch.setenv('PAPERS_DB',str(tmp_path/'papers.db'));monkeypatch.setenv('ARXIV_DAILY_CONFIG',str(tmp_path/'arxiv_daily.json'))
    root=tmp_path/'experiment';root.mkdir();(root/'config.yaml').write_text('seed: 7\n')
    (root/'metrics.json').write_text('{"accuracy":0.851,"executed_runs":2}')
    (root/'results.tsv').write_text('model\taccuracy\nQwen\t0.851\nBase\t0.730\n')
    (root/'notes.md').write_text('差异尚未做显著性检验。')
    (root/'chart.png').write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII='))
    task=TaskStore().create({'title':'整理这次实际实验的材料','due_at':2000000000})
    registry=SkillRegistry.from_dir(str(Path(__file__).resolve().parents[2]/'skills'))
    monkeypatch.setattr(c7,'_registry',lambda:registry);monkeypatch.setattr(c7,'_llm',lambda:None);monkeypatch.setattr(c7,'_hub',lambda:None)
    for key in ('_RUN_PROGRESS','_RUN_T0','_RUN_TASK_T0'):monkeypatch.setattr(c7,key,{})
    monkeypatch.setattr(c7,'_RUN_ORDER',[])
    app=FastAPI();register_proactive_routes(app);c7.register_workflow_routes(app)
    with TestClient(app) as client:yield client,tmp_path,root,task


def start(setup,rid='report-run'):
    client,_,root,task=setup
    body={'task_id':task['id'],'run_id':rid,'async':True,'interactive_human':True,'params':{'result_root':str(root),'title':'真实实验材料报告'}}
    response=client.post('/api/workflows/experiment_report/run',json=body)
    assert response.status_code==200 and response.json()['status']=='accepted',response.text
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        run=client.get('/api/workflows/runs/'+rid).json()
        if run['status'] in TERMINAL:return run,body
        time.sleep(.01)
    pytest.fail('实际报告工作流未结束')


def test_builtin_template_actual_files_packaging_preview_download_and_restart(setup):
    client,data,root,task=setup;raw={p.name:p.read_bytes() for p in root.iterdir()}
    run,body=start(setup);assert run['status']=='ok',run
    report=run['steps'][0];assert report['status']=='ok' and report['values']['state']=='not_recorded'
    text=client.get('/api/workflows/output',params={'path':report['output_path']}).json()['content']
    assert '| Qwen | 0.851 |' in text and '"executed_runs": 2' in text and 'seed: 7' in text
    assert '差异尚未做显著性检验' in text and '科研结论不据此推断' in text
    assert report.get('bundle_path') and Path(report['bundle_path']).is_file()
    assert client.get('/api/workflows/runs').json()['legacy_artifacts']==[]
    root.rename(root.with_name('removed-root'))
    download=client.get('/api/workflows/output/download',params={'path':report['bundle_path']})
    assert download.status_code==200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert archive.read('report.md').decode()==text
        sources=json.loads(archive.read('sources.json'))
        for source in sources:
            assert source['sha256']==hashlib.sha256(raw[source['path']]).hexdigest()
            entry=next(n for n in archive.namelist() if n.endswith('/'+source['path']))
            assert archive.read(entry)==raw[source['path']]
    c7._RUN_PROGRESS.clear()
    saved=client.get(BASE+'/'+task['id']+'/runs').json()['runs'][0]
    assert saved['steps']==run['steps'] and saved['task_context']==run['task_context']
    replay=client.post('/api/workflows/experiment_report/run',json=body)
    assert replay.json()['replayed'] is True and RunHistory().list()['total']==1
    assert TaskStore().get(task['id'])['task_status']=='pending'
    assert not (data/'papers.db').exists()


@pytest.mark.parametrize('failure',['json','zip','body_save','delivery_shape'])
def test_actual_delivery_failures_preserve_available_content_and_never_fake_package(setup,monkeypatch,failure):
    client,data,root,task=setup
    if failure=='json':(root/'metrics.json').write_text('{not-json')
    if failure=='zip':
        def unavailable(*a,**kw):raise OSError('ZIP 写盘失败')
        monkeypatch.setattr(report_delivery.zipfile,'ZipFile',unavailable)
    if failure=='body_save':
        from workflows import engine
        monkeypatch.setattr(engine,'_save_step_output',lambda *a,**k:('','报告写盘失败'))
    if failure=='delivery_shape':
        from skills.research import report_generator
        original=report_generator.run
        def bad(**params):
            result=original(**params);result['report_delivery']=[];return result
        monkeypatch.setattr(report_generator,'run',bad)
    run,_=start(setup);step=run['steps'][0]
    assert run['status']=='partial' and step['warning'],run
    if failure=='body_save':assert not step['output_path'] and not step.get('bundle_path')
    else:
        assert Path(step['output_path']).is_file() and '| Qwen | 0.851 |' in Path(step['output_path']).read_text()
        if failure=='json':assert Path(step['bundle_path']).is_file() and '无法呈现' in Path(step['output_path']).read_text()
        else:assert not step.get('bundle_path')
    assert TaskStore().get(task['id'])['task_status']=='pending'


def test_required_result_directory_is_not_invented_or_replaced_by_a_default(setup):
    client,data,root,task=setup
    before=RunHistory().list()['total']
    response=client.post('/api/workflows/experiment_report/run',json={'params':{},'async':True})
    assert response.status_code==422 and RunHistory().list()['total']==before
    root.rename(root.with_name('removed'))
    run,_=start(setup)
    assert run['status']=='failed' and run['steps'][0]['status']=='failed'
    assert not run['steps'][0]['output_path'] and not run['steps'][0].get('bundle_path')


def test_package_download_cannot_escape_existing_artifact_boundary(setup):
    client,data,root,task=setup;run,_=start(setup)
    outside=data/'outside.zip';outside.write_bytes(b'private-file')
    assert client.get('/api/workflows/output/download',params={'path':str(outside)}).status_code==422
    output=Path(run['steps'][0]['output_path']);alias=output.parent/'escaped.zip';alias.symlink_to(outside)
    assert client.get('/api/workflows/output/download',params={'path':str(alias)}).status_code==422


def test_known_material_snapshots_are_not_early_artifacts_but_unknown_files_still_are(setup):
    client,data,root,task=setup;run,_=start(setup)
    output=Path(run['steps'][0]['output_path'])
    unrelated=output.parent/'unregistered.md';unrelated.write_text('未登记文件')
    early=data/'workflow_runs/early'/('materials-'+'0'*32);early.mkdir(parents=True)
    unknown=early/'unknown.md';unknown.write_text('仅凭目录名不能推断有关联运行')
    listing=client.get('/api/workflows/runs').json()
    assert {r['path'] for r in listing['legacy_artifacts']}=={str(unrelated),str(unknown)}
