"""实际文件读取与 ZIP 快照；不复制生成器逻辑，不把骨架当报告内容。"""
import base64
import copy
import hashlib
import json
import re
import zipfile
from pathlib import Path

import pytest
from core import report_delivery
from skills.research.report_generator import run


@pytest.fixture
def material_root(tmp_path):
    root=tmp_path/'experiment';root.mkdir()
    (root/'config.yaml').write_text('seed: 7\nlearning_rate: 0.001\n')
    (root/'metrics.json').write_text('{"accuracy":0.851,"executed_runs":2}')
    (root/'results.tsv').write_text('model\taccuracy\tseed\nQwen\t0.851\t0007\nBase\t0.730\t0007\n')
    (root/'notes.md').write_text('只实际运行了两个种子；结果差异尚未作显著性检验。\n```python\nprint(7)\n```')
    # 实际合法 1×1 PNG；不把一个空图片占位当图表。
    (root/'图 (1).png').write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII='))
    return root


def test_generate_actual_values_provenance_and_portable_bundle(material_root,tmp_path):
    original={p.name:p.read_bytes() for p in material_root.iterdir()}
    out=tmp_path/'export/report.md';result=run(action='generate',root=str(material_root),title='实际实验报告',output=str(out))
    assert result['warnings'] is None and result['placeholders']==1
    assert result['markdown']==out.read_text()
    assert '| Qwen | 0.851 | 0007 |' in result['markdown']
    assert 'seed: 7' in result['markdown'] and '"executed_runs": 2' in result['markdown']
    assert '未作显著性检验' in result['markdown'] and '未运行的实验' in result['markdown']
    assert '_TODO:' not in result['markdown']
    assert all(s['sha256']==hashlib.sha256(original[s['path']]).hexdigest() for s in result['sources'])
    bundle=Path(result['bundle_path']);assert bundle.is_file()
    material_root.rename(material_root.with_name('removed-original'))
    with zipfile.ZipFile(bundle) as archive:
        assert archive.read('report.md').decode()==result['markdown']
        assert json.loads(archive.read('sources.json'))==result['sources']
        folder=result['report_delivery']['directory']
        for name,raw in original.items():assert archive.read(folder+'/'+name)==raw
    image_link=re.search(r'!\[.*?\]\(([^)]+)\)',result['markdown'])[1]
    from urllib.parse import unquote
    assert (out.parent/unquote(image_link)).read_bytes()==original['图 (1).png']


def test_outline_still_skeleton_render_uses_actual_content_and_explicit_root(material_root,tmp_path):
    outline=run(root=str(material_root),output=str(tmp_path/'outline.yaml'))
    assert '_TODO:' in outline['markdown']
    import yaml
    stored=yaml.safe_load((tmp_path/'outline.yaml').read_text());stored['root']=str(tmp_path/'absent')
    (tmp_path/'outline.yaml').write_text(yaml.safe_dump(stored))
    rendered=run(action='render',outline=str(tmp_path/'outline.yaml'),root=str(material_root),output=str(tmp_path/'render.md'))
    assert not rendered.get('error'),rendered
    assert 'seed: 7' in rendered['markdown'] and '| Qwen | 0.851 | 0007 |' in rendered['markdown']
    assert '未作显著性检验' in rendered['markdown']


@pytest.mark.parametrize('kind',['bad_json','bad_tsv','symlink','oversize','truncated'])
def test_reading_limits_and_real_errors_do_not_silently_claim_complete(material_root,kind,tmp_path):
    if kind=='bad_json':(material_root/'metrics.json').write_text('{"accuracy":NaN}')
    if kind=='bad_tsv':(material_root/'results.tsv').write_text('x\tx\n1\t2\n')
    if kind=='symlink':
        external=tmp_path/'secret.txt';external.write_text('should-not-read-secret-value')
        (material_root/'escaped.txt').symlink_to(external)
    if kind=='oversize':(material_root/'oversized.txt').write_bytes(b'x'*(report_delivery.MAX_SOURCE_BYTES+1))
    if kind=='truncated':(material_root/'notes.md').write_text('actual-note-'*3000)
    result=run(action='generate',root=str(material_root),output=str(tmp_path/'report.md'))
    assert result['warnings'] and '限制' in result['markdown'] and result.get('bundle_path') and Path(result['bundle_path']).is_file()
    if kind=='symlink':
        assert 'should-not-read-secret-value' not in result['markdown']
        assert 'escaped.txt' not in [f['path'] for f in result['report_delivery']['files']]
    if kind=='oversize':
        assert 'oversized.txt' not in [f['path'] for f in result['report_delivery']['files']]
        assert any('2 MiB' in w for w in result['warnings'])
    if kind=='truncated':
        assert any('截断' in w for w in result['warnings'])
        with zipfile.ZipFile(result['bundle_path']) as archive:
            assert archive.read(result['report_delivery']['directory']+'/notes.md').decode()=='actual-note-'*3000


def test_failed_packaging_keeps_actual_markdown_without_fake_bundle(material_root,tmp_path,monkeypatch):
    def fail(*a,**k):raise OSError('磁盘写入失败')
    monkeypatch.setattr(report_delivery.zipfile,'ZipFile',fail)
    output=tmp_path/'report.md';result=run(action='generate',root=str(material_root),output=str(output))
    assert output.is_file() and '| Qwen | 0.851 | 0007 |' in output.read_text()
    assert not result.get('bundle_path') and any('磁盘写入失败' in w for w in result['warnings'])
    assert not list(tmp_path.glob('.bundle-*')) and not list(tmp_path.glob('.report-*'))
    assert not (tmp_path/'report.zip').exists()


@pytest.mark.parametrize('damage',['hash','traversal','duplicate','base64','manifest','shape'])
def test_delivery_validates_snapshots_before_creating_any_package(material_root,tmp_path,damage):
    result=run(action='generate',root=str(material_root));payload=copy.deepcopy(result['report_delivery'])
    if damage=='hash':payload['files'][0]['sha256']='0'*64
    if damage=='traversal':payload['files'][0]['path']='../outside'
    if damage=='duplicate':payload['files'].append(payload['files'][0])
    if damage=='base64':payload['files'][0]['data']='!bad!'
    if damage=='manifest':payload['manifest'][0]['sha256']='0'*64
    if damage=='shape':payload['files']=None
    output=tmp_path/'report.md';output.write_text(result['markdown'])
    with pytest.raises(ValueError):report_delivery.save_report_bundle(output,payload)
    assert not (tmp_path/'report.zip').exists() and not list(tmp_path.glob('materials-*'))


def test_missing_required_data_and_scan_limit_are_explicit(tmp_path,monkeypatch):
    root=tmp_path/'inputs';root.mkdir();(root/'a.txt').write_text('本次只提供笔记')
    result=run(action='generate',root=str(root))
    assert any('results' in w for w in result['warnings']) and any('setup' in w for w in result['warnings'])
    assert result['missing']==['setup','results','figures']
    for i in range(101):(root/f'{i:03}.txt').write_text('x')
    result=run(action='generate',root=str(root))
    assert result['assets_total']==100 and any('100 项' in w for w in result['warnings'])


@pytest.mark.parametrize('outline',[{'sections':None},{'sections':[{}],'title':'T'},{'sections':[{'sources':[None]}]}])
def test_render_rejects_unreadable_structure_or_preserves_explicit_missing(tmp_path,outline):
    import yaml
    path=tmp_path/'outline.yaml';path.write_text(yaml.safe_dump(outline))
    result=run(action='render',outline=str(path),root=str(tmp_path),output=str(tmp_path/'report.md'))
    if outline['sections']==[{}]:assert result['placeholders']==1
    else:assert result.get('error') and not result.get('output')


def test_discovery_cache_exposes_generate_with_same_actual_schema(tmp_path):
    import shutil
    import yaml
    from skills.registry import SkillRegistry
    from skills.router_registry import SkillRouterRegistry
    skills=Path(__file__).resolve().parents[1]
    definition=yaml.safe_load((skills/'research'/'report_generator.yaml').read_text())
    for name in ('report_generator.py','report_generator.yaml'):shutil.copyfile(skills/'research'/name,tmp_path/name)
    router=SkillRouterRegistry(str(tmp_path))
    assert router.scan()==1
    router.save(str(tmp_path/'registry.json'))
    cached=json.loads((tmp_path/'registry.json').read_text())['metadata']['report_generator']
    actual=SkillRegistry.from_dir(str(skills))._skills['report_generator']
    assert cached['version']==definition['version']==actual.version=='1.2.0'
    assert cached['inputs']==definition['input_schema']==actual.inputs
    assert cached['outputs']==definition['output_schema']==actual.outputs
    assert 'generate' in actual.inputs['properties']['action']['enum']


def test_material_named_directory_is_not_confused_with_generated_assets(material_root):
    nested=material_root/'materials-analysis';nested.mkdir();(nested/'notes.txt').write_text('actual nested notes')
    result=run(action='generate',root=str(material_root))
    assert 'actual nested notes' in result['markdown']


def test_metric_scan_never_opens_named_pipe(material_root,monkeypatch):
    import os
    if not hasattr(os,'mkfifo'):pytest.skip('平台不支持命名管道')
    pipe=material_root/'metrics-pipe.json';os.mkfifo(pipe)
    original=Path.open
    def guarded(path,*args,**kwargs):
        assert path!=pipe,'不能把命名管道当成可有界读取的普通文件'
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'open',guarded)
    result=run(action='generate',root=str(material_root))
    assert any('不是普通文件' in w for w in result['warnings'])
    assert 'metrics-pipe.json' not in {f['path'] for f in result['report_delivery']['files']}


def test_unavailable_pdf_format_is_explicit_in_actual_report(material_root,tmp_path):
    result=run(action='generate',root=str(material_root),formats=['pdf'],output=str(tmp_path/'report.md'))
    assert result['formats_written']==['md'] and result['formats_requested']==['pdf']
    assert any('未生成格式 pdf' in w for w in result['warnings'])
    assert '未生成格式 pdf' in Path(result['output']).read_text()
