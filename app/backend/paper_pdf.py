"""论文表号问的 PDF 资产与坐标证据；不写论文库，不自动信任表格语义。"""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import hashlib,json,os,re,sqlite3,unicodedata,urllib.request,uuid
from core.paths import data_path

MAX_BYTES=20*1024*1024
MAX_PAGES=80
MAX_TABLES=2
MAX_TEXT=6000

def _fold(text):
    return ''.join(c for c in unicodedata.normalize('NFKC',text).casefold() if c.isalnum())

def cache_path(paper_id):
    return data_path('paper_pdfs',hashlib.sha256(paper_id.encode()).hexdigest()+'.pdf')

def _read(path):
    if path.stat().st_size>MAX_BYTES:raise ValueError('byte_limit')
    with path.open('rb') as f:data=f.read(MAX_BYTES+1)
    if not data.startswith(b'%PDF-') or len(data)>MAX_BYTES:raise ValueError('invalid_pdf')
    return data

def _arxiv_url(row,meta):
    pid=str(row['id']).removeprefix('arxiv:')
    m=re.fullmatch(r'\d{4}\.\d{4,5}v([1-9]\d*)',pid)
    canonical='https://arxiv.org/pdf/'+pid
    if (not m or row['source']!='arxiv' or meta.get('arxiv_id')!=pid or meta.get('pdf_url')!=canonical
        or meta.get('arxiv_version_seen',int(m.group(1)))!=int(m.group(1))):return '', ''
    return canonical,pid

def _fetch(url):
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            # 只允许完全相同的规范版本 URL；不跟随任意服务器或私网地址。
            if newurl!=url:raise ValueError('redirect_not_pinned')
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    opener=urllib.request.build_opener(Redirect())
    with opener.open(urllib.request.Request(url,headers={'User-Agent':'research-assistant-table-evidence'}),timeout=8) as response:
        if response.geturl()!=url:raise ValueError('redirect_not_pinned')
        length=response.headers.get('Content-Length')
        if length and int(length)>MAX_BYTES:raise ValueError('byte_limit')
        data=response.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES or not data.startswith(b'%PDF-'):raise ValueError('invalid_pdf')
    return data

def resolve_pdf(row,allow_fetch=True):
    """注册本地文件须仍匹配索引时指纹；arXiv 只使用版本绑定文件。"""
    try:
        meta=json.loads(row.get('meta_json') or '{}')
        if not isinstance(meta,dict):return None,{'state':'unavailable','reason':'metadata_invalid'}
        url,pid=_arxiv_url(row,meta);basis=''
        local=row.get('pdf_path')
        if local:
            from indexer.pipeline import _file_fingerprint
            if not meta.get('index_hash') or _file_fingerprint(local)!=meta['index_hash']:
                return None,{'state':'unavailable','reason':'local_source_changed_or_unpinned'}
            data=_read(Path(local))
            if _file_fingerprint(local)!=meta['index_hash']:
                return None,{'state':'unavailable','reason':'local_source_changed_or_unpinned'}
            basis='registered_local_fingerprint_and_title'
        elif url:
            path=cache_path(str(row['id']))
            if path.exists():data=_read(path);basis='cached_arxiv_version_and_title'
            elif allow_fetch and os.environ.get('PAPER_TABLE_FETCH','1')!='0':
                data=_fetch(url);basis='downloaded_arxiv_version_and_title'
            else:return None,{'state':'unavailable','reason':'pdf_unavailable_offline'}
        else:return None,{'state':'unavailable','reason':'pdf_identity_unpinned'}
        import pymupdf
        with pymupdf.open(stream=data,filetype='pdf') as doc:
            if not len(doc) or doc.needs_pass:return None,{'state':'unavailable','reason':'pdf_unreadable'}
            front=doc[0].get_text()[:32000];title=_fold(row.get('title') or '')
            if len(title)<20 or title not in _fold(front):return None,{'state':'unavailable','reason':'title_mismatch'}
            if pid and not re.search(r'arXiv\s*:\s*'+re.escape(pid)+r'(?![A-Za-z0-9])',front,re.I):
                return None,{'state':'unavailable','reason':'version_mismatch'}
        sha=hashlib.sha256(data).hexdigest()
        if basis.startswith('downloaded'):
            path.parent.mkdir(parents=True,exist_ok=True)
            temporary=path.with_suffix('.'+uuid.uuid4().hex+'.part')
            try:temporary.write_bytes(data);temporary.replace(path)
            finally:temporary.unlink(missing_ok=True)
        return data,{'state':'available','basis':basis,'sha256':sha,'source_url':url,'paper_id':str(row['id'])}
    except Exception:
        # 底层异常可能含本地路径；阅读状态仅给出降级类别。
        return None,{'state':'unavailable','reason':'pdf_load_unavailable'}

def enrich_table_sources(sources,status,db_path):
    """只增强已投递的单篇标题窗；原 snippet 与块身份保持不变。"""
    study=status.get('study_lookup') or {}
    requested=[n for n in study.get('requested_tables',[]) if type(n) is int and 0<n<1000][:8]
    numbers=requested[:MAX_TABLES]
    eligible=[s for s in sources if s.get('study_role')=='table_caption' and set(s.get('study_tables',[]))&set(numbers)]
    if not eligible or not status.get('scoped') or status.get('scoped_section') or (len(status.get('scope_papers') or [])>1 or len({s['paper_id'] for s in sources})!=1):
        return sources,{}
    pid=eligible[0]['paper_id']
    lookup={'state':'unavailable','candidate_tables':[],'missing_tables':requested[:],
            'layout_verified':False,'scanned_pages':0,'stop':'request_limit' if len(requested)>MAX_TABLES else ''}
    try:
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri()+'?mode=ro',uri=True,timeout=.5)) as con:
            con.row_factory=sqlite3.Row
            row=con.execute('SELECT id,title,pdf_path,source,meta_json FROM papers WHERE id=?',(pid,)).fetchone()
        if row is None:return sources,lookup
        data,identity=resolve_pdf(dict(row))
        if data is None:lookup['stop']=identity.get('reason','pdf_unavailable');return sources,lookup
        from indexer.pdf_table_layout import extract_table_layout,format_layout,_CAPTION
        import pymupdf
        found={};reasons={};caption_pages={}
        with pymupdf.open(stream=data,filetype='pdf') as doc:
            for index in range(min(len(doc),MAX_PAGES)):
                page=doc[index];lookup['scanned_pages']+=1
                for block in page.get_text('blocks'):
                    if len(block)<5 or not isinstance(block[4],str):continue
                    m=_CAPTION.match(block[4])
                    if m and int(m.group(1)) in numbers:caption_pages.setdefault(int(m.group(1)),[]).append(index)
            if len(doc)>MAX_PAGES:lookup['stop']='page_limit'
            for n,pages in caption_pages.items():
                if len(pages)!=1:reasons[n]='caption_not_unique';continue
                layout,reason=extract_table_layout(doc[pages[0]],n)
                if not layout:reasons[n]=reason;continue
                text=format_layout(layout)
                if len(text)>MAX_TEXT:reasons[n]='text_limit';continue
                layout.update(pdf_sha256=identity['sha256'],pdf_identity_basis=identity['basis'],
                              source_url=(identity['source_url']+'#page='+str(layout['page'])) if identity['source_url'] else '',
                              text=text)
                found[n]=layout
        out=[];delivered=[]
        for source in sources:
            copy=dict(source)
            if source in eligible:
                tables=[found[n] for n in source.get('study_tables',[]) if n in found]
                if tables:copy['pdf_tables']=tables;delivered += [t['table'] for t in tables]
            out.append(copy)
        lookup.update(state='used' if delivered else 'not_located',candidate_tables=sorted(set(delivered)),
                      missing_tables=[n for n in requested if n not in delivered],reasons={str(n):r for n,r in reasons.items()},
                      identity_basis=identity['basis'])
        return out,lookup
    except Exception:
        lookup['stop']='pdf_layout_unavailable';return sources,lookup
