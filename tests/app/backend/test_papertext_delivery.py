"""正文交付：冷启动真实路由与自包含的公式/代码保真判据。"""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from core import papertext


@pytest.mark.parametrize('region', [
    '$x * y$', '$x^{*} + y$',
    '$$\nx * y = z\nN = 17\n$$',
    '\\[\nx * y = z\n\\]', '\\(x * y\\)',
    '`x * y`', '``a ` b * c``',
    '```python\ndef f(x):\n    if x:\n        return x * 2\n```',
    '~~~text\n    x * y\nTitle: literal\n~~~',
    '```text\n    unfinished * code',
    '$$\nx * y\nunfinished display',
    '    def f(x):\n        return x * 2',
    '\tif x:\n\t\treturn x * 2',
])
def test_protected_scientific_regions_survive_cleaning(region):
    raw = 'Abstract\nExisting work describes ex-\nisting methods.\n\n' + region
    result = papertext.clean(raw)
    assert region in result['body']
    assert 'existing methods.' in result['body']


def test_marker_in_paper_or_code_does_not_discard_earlier_content():
    for raw in ('Abstract\nThis paper discusses conversion formats.\nMarkdown Content:\nmore text.',
                '```text\nTitle: literal\nMarkdown Content:\n    return x * y\n```'):
        got = papertext.clean(raw)
        assert not got['preamble_stripped']
        assert 'Markdown Content:' in got['body']
        assert raw.splitlines()[0] in got['body']


def test_converter_header_removed_but_scientific_values_remain():
    raw = ('Title: Delivery Fixture\nURL Source: https://example.invalid/paper\n'
           'Markdown Content:\nAbstract\nThe ex-\nisting multi-\nagent method '
           'uses $N = 17$ and $T_{max} = 4$.\n'
           '| Name | Value |\n| --- | --- |\n| **delta** | -0.015 |\n')
    got = papertext.clean(raw)
    assert got['preamble_stripped']
    assert 'URL Source:' not in got['body']
    assert 'existing multi-agent method' in got['body']
    assert '$N = 17$' in got['body'] and '$T_{max} = 4$' in got['body']
    assert '| **delta** | -0.015 |' in got['body']


def test_protected_regions_restore_front_matter_and_keep_footnotes():
    raw = 'Author*\n`x * y`\nAbstract\nA simple method.'
    got = papertext.clean(raw)
    assert '`x * y`' in got['front_matter']
    assert 'Author\\*' in got['body']
    assert '\x00' not in got['body'] + got['front_matter']


def test_cold_application_has_real_library_routes_and_reads_both_paths(tmp_path):
    root = Path(__file__).resolve().parents[3]
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'config.json').write_text(json.dumps({'llm': {
        'provider': 'ollama', 'llm_base_url': 'http://127.0.0.1:9',
        'llm_model': 'local-unavailable', 'ollama_model': 'local-unavailable',
        'web_search_enabled': False, 'embed_url': 'http://127.0.0.1:9'}}))
    env = os.environ.copy()
    env.update(ASSISTANT_DATA_DIR=str(data), PAPERS_DB=str(data / 'papers.db'),
               C8_SCHEDULER_ENABLED='0', PAPER_EMBED_URL='http://127.0.0.1:9',
               PYTHONPATH=str(root))
    code = r'''
import hashlib, json, os
from pathlib import Path
from db import connect
from core import papertext
root=Path(os.environ['PYTHONPATH']).resolve()
assert Path(papertext.__file__).resolve().is_relative_to(root)
data=Path(os.environ['ASSISTANT_DATA_DIR']);db=data/'papers.db'
formula='$$\nx * y = z\nN = 17\n$$'
fragment=r'\begi n {aligned}x=y\end{aligned}'
code='```python\ndef f(x):\n    if x:\n        return x * 2\n```'
table='| Name | Value |\n| --- | --- |\n| **delta** | -0.015 |'
methods='1 Methods\nThe ex-\nisting method uses $T_{max} = 4$.\n\n'+formula+'\n\n'+code+'\n\n'+fragment+'\n\n'+table
content='Title: Delivery Fixture\nURL Source: https://example.invalid/paper\nMarkdown Content:\nAbstract\n'+('Local fixture text is sufficiently long. '*100)+'\n\n'+methods
file=data/'fixture.txt';file.write_text(content)
conn=connect(str(db))
for pid in ('file','chunks'):
    meta={'local_txt':str(file),'dpr_txt':str(file)} if pid=='file' else {}
    conn.execute('INSERT INTO papers(id,title,meta_json) VALUES (?,?,?)',(pid,'Delivery Fixture',json.dumps(meta)))
    conn.execute('INSERT INTO chunks(paper_id,seq,text,section) VALUES (?,?,?,?)',(pid,0,methods,'1 Methods'))
conn.commit();conn.close()
before=(hashlib.sha256(db.read_bytes()).hexdigest(),file.read_bytes())
from app.backend.server import app
from fastapi.testclient import TestClient
with TestClient(app) as client:
    settings=client.get('/settings').json()['settings']
    assert settings['llm_base_url']=='http://127.0.0.1:9' and settings['ollama_model']=='local-unavailable'
    health=client.get('/health').json()
    assert 'library' in health['modules'], health['modules']
    listing=client.get('/api/papers')
    assert listing.status_code==200, listing.text
    assert {paper['id'] for paper in listing.json()['papers']}=={'file','chunks'}
    for pid,expected in (('file','dpr_txt'),('chunks','chunks')):
        response=client.get('/api/papers/'+pid+'/fulltext')
        assert response.status_code==200,response.text
        result=response.json()
        assert result['source']==expected,result
        assert formula in result['text'] and code in result['text'] and table in result['text']
        assert fragment in result['text']
        assert result['formula_evidence']['state']=='needs_review'
        assert 'fragmented_marker' in result['formula_evidence']['issues']
        assert result['formula_evidence']['offset_unit']=='utf16'
        assert 'existing method' in result['text']
        assert result['chars']==len(result['text']) and not result['truncated']
    response=client.get('/api/papers/file/fulltext',params={'section':'1 Methods'})
    assert response.status_code==200, response.text
    section=response.json()
    assert not section['section_missing'] and formula in section['text'] and code in section['text']
    assert 'sufficiently long' not in section['text']
    after=(hashlib.sha256(db.read_bytes()).hexdigest(),file.read_bytes())
    assert before==after, '读取改写了源文件或论文库'
print('library registered; file/chunks/section delivered; sources unchanged')
'''
    proc = subprocess.run([sys.executable, '-c', code], cwd=tmp_path,
                          env=env, text=True, capture_output=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert 'file/chunks/section delivered; sources unchanged' in proc.stdout


@pytest.mark.parametrize('region', [
    '```text\narXiv:2501.00001v1 [cs.AI] 1 Jan 2025\n```',
    r'A \* literal footnote remains escaped.',
    r'Cost is \$5, not an equation.',
    '```text\n\x00TBL0\x00\n```',
])
def test_literal_content_is_not_reinterpreted(region):
    assert region in papertext.clean('Abstract\n\n' + region)['body']
