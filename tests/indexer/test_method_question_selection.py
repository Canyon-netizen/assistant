"""机制专问优先自己的语义首段，不把整句概述候选当作操作细节。"""
import sqlite3
import struct
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer import question_coverage as coverage

@pytest.fixture
def library(tmp_path,monkeypatch):
 db=tmp_path/'papers.db';con=sqlite3.connect(db);init_db(con)
 con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','An observation matching procedure'))
 ids={}
 for seq,(name,section,text,vec) in enumerate([
  ('detail','Introduction','For each new observation, we normalize the incoming signal before matching to coarser scales. The simulator and matching encoder are unchanged.',[.99,.10,0]),
  ('summary','Method','Our procedure combines observation matching and fast indexing, with broad efficiency gains across the tested settings.',[.94,.34,0]),
  ('assumption','Limitations','The procedure assumes stationary calibration noise. The matching guarantee does not hold when the calibration changes.',[0,0,1]),
 ]):
  cid=con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',seq,section,text)).lastrowid;ids[name]=cid
  con.execute('INSERT INTO embeddings(chunk_id,dim,vector,model) VALUES (?,?,?,?)',(cid,3,struct.pack('3f',*vec),'bge-m3'))
 con.commit();con.close();r=PaperRetriever(str(db));r.semantic_status={'state':'used'}
 monkeypatch.setattr(r,'_embed_query',lambda q,timeout=None:[0,0,1] if 'assumption' in q else [1,0,0])
 return r,ids

@pytest.mark.parametrize('question',['How does the procedure work?','它的工作流程如何运行？','请解释操作机制？'])
def test_mechanism_subquestion_takes_own_nearest_literal_candidate(library,question):
 r,ids=library;original=r._hydrate([ids['summary'],ids['assumption']],{})
 hits,status=coverage.select_question_evidence(r,question+' Which assumptions are made?',original,'target')
 assert hits[0]['chunk_id']==ids['detail']
 assert ids['assumption'] in [h['chunk_id'] for h in hits]
 assert hits[0]['question_indices']==[1]
 assert 'normalize the incoming signal' in hits[0]['text']
 assert status['candidate_questions']==[1,2]

def test_single_explicit_mechanism_question_also_uses_nearest_candidate(library):
 r,ids=library;original=r._hydrate([ids['summary']],{})
 hits,status=coverage.select_question_evidence(r,'How does the procedure work?',original,'target')
 assert hits[0]['chunk_id']==ids['detail'] and status['candidate_questions']==[1]

def test_nonmechanism_questions_keep_existing_near_top_original(library):
 r,ids=library;original=r._hydrate([ids['summary'],ids['assumption']],{})
 hits,_=coverage.select_question_evidence(r,'Which observations are used? Which assumptions are made?',original,'target')
 assert hits[0]['chunk_id']==ids['summary']

def test_offline_mechanism_request_does_not_fabricate_details(library):
 r,ids=library;r.semantic_status={'state':'unavailable'};original=r._hydrate([ids['summary']],{})
 hits,status=coverage.select_question_evidence(r,'How does the procedure work?',original,'target')
 assert hits==original and status=={}

@pytest.mark.parametrize('scope,section',[(['target','foreign'],''),('target','References')])
def test_existing_scope_and_reference_boundaries_still_apply(library,scope,section):
 r,ids=library;original=r._hydrate([ids['summary']],{})
 hits,status=coverage.select_question_evidence(r,'How does the procedure work?',original,scope,section)
 assert hits==original and status=={}


@pytest.mark.parametrize('query',['目标分布、actor 拟合与 SNIS 候选采样如何衔接？','输入模块和输出组件怎样连接？','步骤之间怎么配合？'])
def test_explicit_process_connection_question_activates_method_route(query):
 assert coverage.method_question(query)

@pytest.mark.parametrize('query',['目标分布的数值是多少？','候选采样数量是多少？','实验有什么结果？'])
def test_numeric_or_result_question_does_not_activate_connection_route(query):
 assert not coverage.method_question(query)
