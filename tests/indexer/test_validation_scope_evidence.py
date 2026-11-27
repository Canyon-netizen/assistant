"""验证范围补证的原字/预算/保护边界；候选词语不证明实验已完成。"""
from pathlib import Path
import hashlib
import sqlite3

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.validation_scope_evidence import supplement_validation_scope, scope_request

Q='方法如何工作？请区分作者方法与经济现实验证。'
HEAD='8\nEMPIRICAL RESULTS\nPreviously recorded simulator checks retain their measured values. Confirmatory policy-learning tables contain TBD cells until their logged artifacts arrive; these cells are not numerical claims.\n8.1\nSIMULATOR VALIDATION'
BODY=('Confirmatory policy-learning tables contain TBD cells, not numerical claims.\n8.1\nSIMULATOR VALIDATION\nWe first removed the language model and tested the simulator interface on two models. The ten-case suite checks shocks and mean reversion.\nTable 3: Interface outputs.\nModel\n1\n2\n3')
METHOD='3 Method\nOur method first encodes observations, then validates actions and computes the next state. The interface returns reward, loss and validity. '*2


def library(tmp_path):
 p=tmp_path/'scope.db'
 with sqlite3.connect(p) as c:
  init_db(c);c.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Policy simulator'))
  for seq,text in enumerate([METHOD,HEAD,BODY]):c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',seq,'Related Work',text))
 r=PaperRetriever(str(p));return r,r._hydrate([1],{})


def snippet(h):
 ex=h['study_excerpt'];return h['text'][ex['start']:ex['end']]


def test_single_extra_scope_window_preserves_methods_raw_span_and_database(tmp_path):
 r,base=library(tmp_path);before=hashlib.sha256(Path(r.db_path).read_bytes()).hexdigest()
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert hits[:-1]==base and len(hits)==len(base)+1
 h=hits[-1];assert h['chunk_id']==3 and 'TBD' in snippet(h) and 'removed the language model' in snippet(h)
 assert 'Table 3:' not in snippet(h)
 assert h['study_heading']['chunk_id']==2
 assert st['state']=='used' and st['missing_cues']==['external_evaluation'] and st['meaning_verified'] is False
 assert hashlib.sha256(Path(r.db_path).read_bytes()).hexdigest()==before


@pytest.mark.parametrize('barrier',['gap','duplicate','excluded','note'])
def test_unknown_continuation_cannot_inherit_parent_placeholder_prefix(tmp_path,barrier):
 r,base=library(tmp_path);options={}
 with sqlite3.connect(r.db_path) as c:
  if barrier=='gap':c.execute('UPDATE chunks SET seq=4 WHERE id=3')
  elif barrier=='duplicate':c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',1,'Related Work',HEAD))
  elif barrier=='excluded':options['exclude_chunks']=[2]
  else:
   c.execute('UPDATE chunks SET seq=3 WHERE id=3');c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',2,'','TLDR\n'+HEAD))
 hits,st=supplement_validation_scope(r,Q,base,'target',**options)
 child=next(h for h in hits if h['chunk_id']==3)
 assert 'TBD' not in snippet(child) and snippet(child).startswith('8.1')
 assert child['study_heading']['chunk_id']==3 and st['meaning_verified'] is False


@pytest.mark.parametrize('section,prefix',[('References',''),('TLDR',''),('Related Work','```text\n')])
def test_protected_labels_or_code_headings_never_become_scope_evidence(tmp_path,section,prefix):
 r,base=library(tmp_path)
 with sqlite3.connect(r.db_path) as c:
  c.execute('UPDATE chunks SET section=?,text=? WHERE id>1',(section,prefix+HEAD+'\n'+BODY+('\n```' if prefix else '')))
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert hits==base and st['state']=='not_located' and st['missing_cues']


@pytest.mark.parametrize('query,scope,section,limit,cap',[
 ('方法如何工作？','target','',4,2400),('请继续阅读。','target','',4,2400),
 (Q,['target','other'],'',4,2400),(Q,'target','Results',4,2400),
 (Q,'target','',3,2400),(Q,'target','',4,1200),
 (Q,'target','',True,2400),(Q,'target','',4,True),
 (Q,'target','',None,2400),(Q,'target','',4,None)])
def test_nonqualifying_scope_or_budget_keeps_old_route(tmp_path,query,scope,section,limit,cap):
 r,base=library(tmp_path);assert supplement_validation_scope(r,query,base,scope,section,limit=limit,text_limit=cap)==(base,{})


def test_already_delivered_complete_scope_cues_do_not_add_a_duplicate(tmp_path):
 r,base=library(tmp_path);base[0]['text']=BODY+' External data are reserved for future evaluation.'
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert hits==base and st['state']=='already_present' and st['supplemental_chunks']==[]


def test_unavailable_database_preserves_methods_without_exposing_path(tmp_path):
 class Missing:db_path=str(tmp_path/'secret-token.db')
 base=[dict(paper_id='target',chunk_id=1,text=METHOD)]
 hits,st=supplement_validation_scope(Missing(),Q,base,'target')
 assert hits==base and st['state']=='unavailable' and 'secret' not in str(st)
 assert not Path(Missing.db_path).exists()


def test_scope_candidate_without_completion_wording_reports_missing_status(tmp_path):
 r,base=library(tmp_path)
 with sqlite3.connect(r.db_path) as c:
  c.execute('DELETE FROM chunks WHERE id=2');c.execute('UPDATE chunks SET text=? WHERE id=3',('8 Results\nWe tested the simulator interface on two models. '+('These checks use controlled shocks and observe response timing. '*3),))
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert len(hits)==2 and st['missing_cues']==['completion_status','external_evaluation'] and st['meaning_verified'] is False


@pytest.mark.parametrize('question',['方法如何工作？区分本文方法与真实世界验证。','Explain how the method works. Distinguish it from empirical validation.'])
def test_explicit_validation_scope_request_is_recognized(question):
 assert scope_request(question)


def test_study_worded_paper_title_does_not_open_a_scope_section(tmp_path):
 r,base=library(tmp_path)
 raw='EMPIRICAL RESULTS\nWe tested the simulator interface on two models. Policy-learning results remain TBD, not numerical claims. '+('The paper title is front matter. '*4)
 with sqlite3.connect(r.db_path) as c:
  c.execute('UPDATE papers SET title=? WHERE id=?',('Empirical Results','target'))
  c.execute('UPDATE chunks SET section=?,text=? WHERE id>1',('Empirical Results',raw))
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert hits==base and st['state']=='not_located'


def test_validation_axis_label_does_not_recover_related_work(tmp_path):
 r,base=library(tmp_path)
 raw='9\nValidation Accuracy\nWe tested the simulator interface and report pending results. '+('The plotted comparison uses fixed axes. '*4)
 with sqlite3.connect(r.db_path) as c:c.execute('UPDATE chunks SET text=? WHERE id>1',(raw,))
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert hits==base and st['state']=='not_located'


def test_related_authors_test_wording_is_not_assigned_to_current_author(tmp_path):
 r,base=library(tmp_path)
 raw='8 Results\nEarlier authors tested the simulator interface on two models. Their policy results remain TBD. '+('Their study is cited for comparison. '*4)
 with sqlite3.connect(r.db_path) as c:c.execute('UPDATE chunks SET text=? WHERE id>1',(raw,))
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert hits==base and st['state']=='not_located'


def test_result_status_and_external_event_plan_use_two_separate_original_windows(tmp_path):
 r,base=library(tmp_path)
 with sqlite3.connect(r.db_path) as c:
  head='9 Datasets and Scenario Construction\nOur reference simulator uses controlled scenarios. External data are reserved for future evaluation. '+('These scenarios remain distinct from learned policies. '*3)
  plan='comparison reports its planned metrics.\nThe external evaluation uses historical event windows. The planned metrics cover response timing. Both external sources remain locked until model selection is complete.\n10 Experimental Protocol\nWe evaluate proposed hypotheses. '+('The protocol contains separate research questions. '*4)
  for seq,text in [(3,head),(4,plan)]:c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',seq,'Related Work',text))
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert hits[0]==base[0] and len(hits)==3
 assert hits[1]['chunk_id']==3 and 'TBD' in snippet(hits[1])
 assert hits[2]['chunk_id']==5 and hits[2]['study_role']=='external_validation_scope'
 assert snippet(hits[2]).startswith('The external evaluation')
 assert 'planned metrics' in snippet(hits[2]) and 'remain locked' in snippet(hits[2])
 assert 'Experimental Protocol' not in snippet(hits[2])
 assert st['supplemental_chunks']==[3,5] and st['missing_cues']==[] and st['meaning_verified'] is False


def test_external_scope_after_excluded_parent_does_not_inherit_report_fragment(tmp_path):
 r,base=library(tmp_path)
 with sqlite3.connect(r.db_path) as c:
  c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',3,'Related Work','9 Datasets\nOur external data are reserved for planned evaluation. '+('These measurements are separate from training. '*3)))
  c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',4,'Related Work','comparison reports metrics from historical event windows. The external sources remain locked. '+('The planned metrics await model selection. '*3)))
 hits,st=supplement_validation_scope(r,Q,base,'target',exclude_chunks=[4])
 assert all(h['chunk_id']!=5 for h in hits)
 assert 'external_evaluation' in st['missing_cues']


def test_result_status_declaration_wins_over_long_protocol_continuation(tmp_path):
 r,base=library(tmp_path)
 declaration='8 Empirical Results\nWe organize evidence by research questions. Previously recorded simulator checks and the calibration diagnostic retain measured values. Confirmatory policy-learning cells remain TBD, not numerical claims.\n8.1 Simulator Validation'
 with sqlite3.connect(r.db_path) as c:c.execute('UPDATE chunks SET text=? WHERE id=2',(declaration,))
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert hits[1]['chunk_id']==2 and 'calibration diagnostic' in snippet(hits[1])
 assert 'TBD' in snippet(hits[1]) and st['meaning_verified'] is False


def test_code_self_wording_cannot_authorize_related_author_claims(tmp_path):
 r,base=library(tmp_path)
 raw='8 Results\n`we tested`\nEarlier authors tested the simulator interface. Their tables remain TBD. '+('Their study is cited for comparison. '*4)
 with sqlite3.connect(r.db_path) as c:c.execute('UPDATE chunks SET text=? WHERE id>1',(raw,))
 hits,st=supplement_validation_scope(r,Q,base,'target')
 assert hits==base and st['state']=='not_located'


def test_invalid_source_text_is_preserved_without_attempting_a_scope_scan(tmp_path):
 r,base=library(tmp_path);base[0]['text']=b'not a text snippet'
 assert supplement_validation_scope(r,Q,base,'target')==(base,{})
