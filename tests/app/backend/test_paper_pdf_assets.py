"""PDF 身份与本机缓存判据；解析器注入不冒充真实文件理解。"""
from pathlib import Path
import hashlib,json
import pytest
from types import SimpleNamespace
from app.backend import paper_pdf

TITLE='Synthetic Sensor Control Study'
PID='2610.12345v2'
ROW={'id':PID,'title':TITLE,'pdf_path':None,'source':'arxiv','meta_json':json.dumps({'arxiv_id':PID,'arxiv_version_seen':2,'pdf_url':'https://arxiv.org/pdf/'+PID})}

@pytest.fixture
def assets(tmp_path,monkeypatch):
    import pymupdf
    front=SimpleNamespace(text=TITLE+'\narXiv:'+PID)
    class Doc:
        needs_pass=False
        def __len__(self):return 1
        def __getitem__(self,n):return SimpleNamespace(get_text=lambda:front.text)
        def __enter__(self):return self
        def __exit__(self,*a):pass
    monkeypatch.setattr(pymupdf,'open',lambda *a,**kw:Doc())
    monkeypatch.setattr(paper_pdf,'cache_path',lambda pid:tmp_path/'cache.pdf')
    monkeypatch.setenv('PAPER_TABLE_FETCH','1')
    calls=[]
    def fetch(url):calls.append(url);return b'%PDF-1.4 fixture only'
    monkeypatch.setattr(paper_pdf,'_fetch',fetch)
    return tmp_path,front,calls

def test_pinned_fetch_validates_identity_before_atomic_cache(assets):
    root,_,calls=assets;data,status=paper_pdf.resolve_pdf(ROW)
    assert data and status['sha256']==hashlib.sha256(data).hexdigest() and len(calls)==1
    assert (root/'cache.pdf').read_bytes()==data and not list(root.glob('*.part'))
    second,state=paper_pdf.resolve_pdf(ROW);assert second==data and len(calls)==1 and state['basis'].startswith('cached')

@pytest.mark.parametrize('kind',['title','version','unversioned','foreign_url','different_meta_id','different_meta_version','not_arxiv'])
def test_wrong_identity_or_url_is_not_used(assets,kind):
    root,front,calls=assets;row=dict(ROW);meta=json.loads(row['meta_json'])
    if kind=='title':front.text='Unrelated Study\narXiv:'+PID
    elif kind=='version':front.text=TITLE+'\narXiv:2610.12345v1'
    elif kind=='unversioned':row['id']='2610.12345'
    elif kind=='foreign_url':meta['pdf_url']='http://127.0.0.1/private'
    elif kind=='different_meta_id':meta['arxiv_id']='2610.22222v2'
    elif kind=='different_meta_version':meta['arxiv_version_seen']=1
    else:row['source']='unknown'
    row['meta_json']=json.dumps(meta);data,status=paper_pdf.resolve_pdf(row)
    assert data is None and status['state']=='unavailable' and not (root/'cache.pdf').exists()
    if kind not in ('title','version'):assert calls==[]

def test_offline_and_bad_cache_never_fetch(assets,monkeypatch):
    root,_,calls=assets;monkeypatch.setenv('PAPER_TABLE_FETCH','0')
    data,status=paper_pdf.resolve_pdf(ROW);assert not data and status['reason']=='pdf_unavailable_offline' and not calls
    (root/'cache.pdf').write_bytes(b'not a PDF');data,status=paper_pdf.resolve_pdf(ROW)
    assert not data and not calls

def test_byte_limit_and_parser_failure_are_explicit(assets,monkeypatch):
    root,_,calls=assets;(root/'cache.pdf').write_bytes(b'%PDF-1.4'+b'x'*100)
    monkeypatch.setattr(paper_pdf,'MAX_BYTES',20);data,status=paper_pdf.resolve_pdf(ROW)
    assert data is None and status['state']=='unavailable' and not calls

def test_missing_metadata_does_not_invent_binding(assets):
    _,_,calls=assets;row=dict(ROW,meta_json='{}')
    assert paper_pdf.resolve_pdf(row)[0] is None and calls==[]
