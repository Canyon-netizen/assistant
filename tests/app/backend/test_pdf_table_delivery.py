"""坐标组织须进入真实模型请求；模拟 PDF 解析不算真实理解评分。"""
import hashlib,json,sqlite3
from types import SimpleNamespace
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.pipeline import _file_fingerprint

class Page:
    rotation=0;number=0;rect=SimpleNamespace(width=300)
    def get_text(self,kind=None):
        if kind is None:return 'Synthetic Sensor Control Study'
        if kind=='blocks':return [(20,130,280,142,'Table 4: Accuracy and recall measured over repeated trials.',0,0)]
        return [(190,70,210,78,'Accuracy'),(240,70,260,78,'Recall'),
                (25,85,90,93,'Baseline'),(195,85,205,93,'17.2'),(245,85,255,93,'21.3'),
                (25,100,65,108,'Ours'),(195,100,205,108,'19.1'),(245,100,255,108,'24.6')]
    def get_drawings(self):
        pt=lambda x,y:SimpleNamespace(x=x,y=y)
        return [{'items':[('l',pt(20,y),pt(280,y))]} for y in (60,80,110)]

class Doc:
    needs_pass=False
    def __len__(self):return 1
    def __getitem__(self,index):return Page()
    def __enter__(self):return self
    def __exit__(self,*a):pass

@pytest.fixture
def library(tmp_path,monkeypatch):
    from app.backend import chat
    import pymupdf
    path=tmp_path/'papers.db';pdf=tmp_path/'registered.pdf'
    pdf.write_bytes(b'%PDF-1.4 fixture parser stub only')
    with sqlite3.connect(path) as con:
        init_db(con)
        con.execute('INSERT INTO papers(id,title,pdf_path,source,meta_json) VALUES (?,?,?,?,?)',
            ('target','Synthetic Sensor Control Study',str(pdf),'manual',json.dumps({'index_hash':_file_fingerprint(str(pdf))})))
        cid=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',
            ('target',0,'Results','Table 4: Accuracy and recall measured over repeated trials.\nBaseline 17.2 21.3\nOurs 19.1 24.6')).lastrowid
    monkeypatch.setattr(chat,'_papers_db_path',lambda:path)
    monkeypatch.setattr(PaperRetriever,'retrieve',lambda *a,**kw:[])
    monkeypatch.setattr(PaperRetriever,'_embed_query',lambda *a,**kw:None)
    monkeypatch.setattr(pymupdf,'open',lambda *a,**kw:Doc())
    return path,cid,pdf

def test_table_geometry_reaches_actual_generation_request(library,monkeypatch):
    from app.backend import chat
    path,cid,_=library;before=hashlib.sha256(path.read_bytes()).hexdigest()
    q='请核对表 4 的标题、列头及 Baseline 与 Ours 的数值，不能猜列。'
    sources,status=chat.retrieve_sources_detailed(q,paper_id='target')
    source=next(s for s in sources if s['chunk_id']==cid)
    layout=source['pdf_tables'][0]
    assert layout['columns'][0]['headers'][0]['text']=='Accuracy'
    assert layout['rows'][1]['cells'][1]['text']=='24.6'
    assert layout['layout_verified'] is False and status['pdf_table_lookup']['candidate_tables']==[4]
    assert source['snippet'].startswith('Table 4:') and 'C1=' not in source['snippet']
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before
    captured={}
    class Client:
        def chat_full(self,system,user,**kw):captured['user']=user;return {'text':'fixture reply'}
    monkeypatch.setattr(chat,'build_llm_client',lambda:(Client(),''))
    chat.generate_reply_full([{'role':'user','content':q}],context_text=chat.build_context_text(sources,scoped=True,local_status=status),thinking=False)
    assert layout['text'] in captured['user'] and 'C2=24.6' in captured['user']
    assert '坐标组织候选' in captured['user'] and '不是语义核实' in captured['user']
    assert '不声称脚注完整' in captured['user'] and '不要把标题或条件归因' in captured['user']
    assert '不能用引号伪装成 PDF 原文' in captured['user']
    assert '字段归属提纲' in captured['user'] and '"pdf_page": 1' in captured['user']
    assert '"raw_left_labels"' in captured['user'] and '"supplied_comparison_row_count": 2' in captured['user']

def test_changed_local_pdf_does_not_gain_trusted_layout(library):
    from app.backend import chat
    _,cid,pdf=library;pdf.write_bytes(b'%PDF-1.4 changed fixture bytes')
    sources,status=chat.retrieve_sources_detailed('请核对表 4 的列头与数值。',paper_id='target')
    assert all(not s.get('pdf_tables') for s in sources)
    assert status['pdf_table_lookup']['stop']=='local_source_changed_or_unpinned'


def test_pdf_geometry_is_preserved_by_actual_sse_history(library,tmp_path,monkeypatch):
    import asyncio
    from app.backend import chat
    from app.backend.session import SessionStore
    _,cid,_=library;store=SessionStore(tmp_path/'sessions');sid=store.create()['id']
    monkeypatch.setattr(chat,'get_store',lambda:store);captured={}
    def stream(*a,**kw):captured['context']=kw['context_text'];yield {'text':'fixture reply'}
    monkeypatch.setattr(chat,'iter_reply_deltas',stream)
    async def run():return [json.loads(d.decode()[6:]) async for d in chat.stream_chat_response(sid,'请核对表 4 的列头和数值。',paper_id='target')]
    events=asyncio.run(run());done=next(e for e in events if e['type']=='done');notice=next(e for e in events if e['type']=='local_search_status')
    saved=store.load(sid)['messages'][-1];source=next(s for s in done['sources'] if s['chunk_id']==cid)
    assert source['pdf_tables'][0]['text'] in captured['context'] and saved['sources']==done['sources']
    assert '字段归属提纲' in captured['context'] and '全部已投递比较行' in captured['context']
    assert saved['local_search']['pdf_table_lookup']==notice['pdf_table_lookup'] and saved['scoped']

def test_section_exclusions_and_multiple_papers_do_not_gain_pdf_scan(library,monkeypatch):
    from app.backend import chat,paper_pdf
    _,cid,_=library;calls=[]
    monkeypatch.setattr(paper_pdf,'resolve_pdf',lambda *a,**kw:calls.append(True))
    chat.retrieve_sources_detailed('请核对表 4 的列头。',paper_id='target',exclude_chunks=[cid])
    chat.retrieve_sources_detailed('请核对表 4 的列头。',paper_id='target',section='Results')
    assert calls==[]
    assert paper_pdf.enrich_table_sources([{'paper_id':'target','study_role':'table_caption','study_tables':[4]}],{'scoped':True,'scope_papers':['target','other'],'study_lookup':{'requested_tables':[4]}},'missing')==([{'paper_id':'target','study_role':'table_caption','study_tables':[4]}],{})
