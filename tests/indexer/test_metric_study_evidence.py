"""指标原文候选的身份/范围判据，不用关键词数量判理解。"""
import sqlite3
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.study_evidence import select_study_evidence,study_snippet

Q='表 9 的 Recall@7，Variant 和 Control 分别多少，差多少百分点？'
DEFINITION='4.1 Metrics\nFor each question Recall@7 measures supporting documents among the top seven divided by all supporting documents. We averaged these values across questions. Only corpus document retrievers are comparable. Summary retrieval is undefined.'

def library(tmp_path,rows):
 path=tmp_path/'p.db'
 with sqlite3.connect(path) as c:
  init_db(c);c.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Sensor Study'))
  for seq,(sec,text) in enumerate(rows):c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',seq,sec,text))
 return PaperRetriever(str(path))

def rows():return [('Results','Table 9: Recall@7 (R@7).\nControl 17\nVariant 21\n'),('4.1 Metrics',DEFINITION)]

def test_definition_appended_preserves_table_identity_and_original_spans(tmp_path):
 r=library(tmp_path,rows());before=open(r.db_path,'rb').read()
 original,_=select_study_evidence(r,'表9 的列头',[],'target')
 hits,status=select_study_evidence(r,Q,[],'target')
 assert hits[0]==original[0] and hits[1]['chunk_id']==2 and hits[1]['study_role']=='metric_definition'
 assert study_snippet(hits[1]['text'],hits[1]['study_excerpt'],2400)==DEFINITION
 assert status['metric_definitions']['candidate_chunks']==[2] and status['metric_definitions']['semantic_verified'] is False
 assert 'Recall@7' in status['metric_definitions']['delivered_terms']
 assert open(r.db_path,'rb').read()==before

@pytest.mark.parametrize('q',[Q.replace('9','10'), '表9 的标题和方法行是什么？', '继续表9', '表9与表8差多少？'])
def test_absent_caption_non_numeric_continuation_or_multiple_tables_do_not_append(tmp_path,q):
 r=library(tmp_path,rows());hits,st=select_study_evidence(r,q,[],'target')
 assert not any(h.get('study_role')=='metric_definition' for h in hits)
 assert 'metric_definitions' not in st

@pytest.mark.parametrize('sec,text',[
 ('Related Work',DEFINITION),('References',DEFINITION),('Notes','TLDR\n'+DEFINITION),
 ('Results','Recall@7 improves performance; the displayed values usually look like percentages.'),
 ('4.1 Metrics',DEFINITION.replace('Recall@7','Recall@8')),
 ('Introduction','We evaluate a system. Recall@7 improves over baselines.'),
])
def test_unrelated_note_reference_or_inferred_unit_is_not_a_definition_candidate(tmp_path,sec,text):
 r=library(tmp_path,[rows()[0],(sec,text)]);hits,st=select_study_evidence(r,Q,[],'target')
 assert len(hits)==1 and st['metric_definitions']['candidate_chunks']==[]
 assert st['metric_definitions']['state']=='not_located'


def test_author_report_evaluation_protocol_and_split_heading_boundary(tmp_path):
 raw='Experiments\n4.1\nDatasets\nInfoSeek benchmark. We report VQA accuracy and relaxed accuracy when applicable.\n4.2\nBaselines\nEXCLUDED OTHER SECTION'
 r=library(tmp_path,[('Results','Table 9: Accuracy.\nControl 17\nVariant 21\n'),('Experiments',raw)])
 hits,st=select_study_evidence(r,Q.replace('Recall@7','Accuracy'),[],'target')
 actual=study_snippet(raw,hits[-1]['study_excerpt'],2400)
 assert 'We report VQA accuracy' in actual and 'EXCLUDED OTHER SECTION' not in actual
 assert 'Baselines' not in actual and st['metric_definitions']['candidate_chunks']==[2]


def test_budget_exclusions_and_explicit_scope_are_respected(tmp_path):
 r=library(tmp_path,rows()+[('Dataset','Model\nRecall\nControl\n17\nVariant\n21\n')])
 hits,st=select_study_evidence(r,Q,[],'target',exclude_chunks=[2])
 assert not any(h.get('study_role')=='metric_definition' for h in hits)
 # 两张原表用满预算时不替换来源以容纳定义。
 other=tmp_path/'other';other.mkdir()
 rr=library(other,[('Results','Table 9: Recall@7.\nDataset\n'),('Dataset','Model\nControl\n17\nVariant\n21\nThird\n24\n'),('Metrics',DEFINITION)])
 hits,st=select_study_evidence(rr,Q,[],'target',limit=2)
 assert len(hits)==2 and st['metric_definitions']['candidate_chunks']==[] and st['stop']=='reference_budget'
 for scope,section in [(('target','other'),''),('target','Metrics')]:
  base=[{'chunk_id':99,'text':'existing'}];out,status=select_study_evidence(rr,Q,base,scope,section)
  assert out==base and status=={}


def test_numeric_context_does_not_choose_metric_by_magnitude(tmp_path):
 r=library(tmp_path,[rows()[0],('Metrics',DEFINITION.replace('Recall@7','OtherMetric')+' Values are 17 and 21.')])
 hits,st=select_study_evidence(r,Q,[],'target');assert len(hits)==1
 assert st['metric_definitions']['missing_terms']


def test_redundant_generic_evaluation_mentions_do_not_consume_another_source(tmp_path):
 r=library(tmp_path,rows()+[('Introduction','We evaluate a retrieval system. Recall@7 improves performance over baselines.')])
 hits,st=select_study_evidence(r,Q,[],'target')
 assert [h['chunk_id'] for h in hits]==[1,2]
 assert st['metric_definitions']['candidate_chunks']==[2]


@pytest.mark.parametrize('text,expected',[
 ('We follow the official split and evaluation protocol,\nrestrict retrieval to the provided knowledge base,\nand report VQA accuracy and relaxed accuracy when applicable.',True),
 ('We follow the official evaluation protocol. Accuracy is mentioned in a later unrelated sentence.',False),
])
def test_continued_author_protocol_is_same_statement_not_later_sentence(tmp_path,text,expected):
 r=library(tmp_path,[('Results','Table 9: Accuracy.\nControl 17\nVariant 21\n'),('Experiments',text)])
 hits,st=select_study_evidence(r,Q.replace('Recall@7','Accuracy'),[],'target')
 assert any(h.get('study_role')=='metric_definition' for h in hits)==expected
