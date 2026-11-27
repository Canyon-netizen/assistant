"""标准表号、范围、扫描和原文优先级的可分辨判据。"""
import sqlite3
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.study_evidence import study_request,select_study_evidence,study_snippet

def library(tmp_path,rows):
 p=tmp_path/'p.db';c=sqlite3.connect(p);init_db(c);c.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Sensor Study'))
 for n,(sec,txt) in enumerate(rows):c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',n,sec,txt))
 c.commit();c.close();return PaperRetriever(str(p))

@pytest.mark.parametrize('q',['解释方法如何工作及局限。','这篇论文的核心问题、贡献与局限是什么？','继续阅读表 4。','列出表4对应的参考文献。','不讨论局限，解释背景。','实验使用多少训练样本？','请核对 Table 4.1 的结果。'])
def test_other_requests_keep_existing_path(q):assert study_request(q) is None

@pytest.mark.parametrize('scope,section,limit',[(('target','other'),'',4),('target','4 Results',4),('target','',1)])
def test_explicit_scope_and_budget_override_new_selector(tmp_path,scope,section,limit):
 r=library(tmp_path,[('4 Results','Table 4: Scores.\nA\n15\nB\n19\nC\n18\n')]);original=r._hydrate([1],{})
 hits,status=select_study_evidence(r,'解释表 4',original,scope,section,limit=limit)
 assert hits==original and status=={}

def test_excluded_caption_cannot_come_back_through_neighbors(tmp_path):
 r=library(tmp_path,[('4 Results','Table 4: Scores.\nDataset A\n'),('Dataset A','Model\nScore\nA\n15\nB\n19\nC\n18\n')])
 hits,status=select_study_evidence(r,'解释表4',[],'target',exclude_chunks=[1])
 assert hits==[] and status['missing_tables']==[4]

def test_numeric_matching_is_exact_not_table40(tmp_path):
 r=library(tmp_path,[('4 Results','Table 40: Scores.\nA\n15\nB\n19\nC\n18\n'),('4 Results','Table 4.1: Nonstandard numbered table.\nA\n15\n')])
 hits,status=select_study_evidence(r,'解释表4',[],'target');assert hits==[] and status['missing_tables']==[4]

def test_parameter_window_is_not_overwritten_and_caption_is_not_faked(tmp_path):
 raw='Learning rate a=0.003.\n'+('A long parameter explanation. '*12)+'\nTable 4: Scores.\nModel\nA\n17\nB\n19\nC\n18\n'
 r=library(tmp_path,[('4 Results',raw)]);original=r._hydrate([1],{});ex={'start':0,'end':len('Learning rate a=0.003.')};original[0]['parameter_excerpt']=ex
 hits,status=select_study_evidence(r,'表4使用什么学习率参数？',original,'target')
 assert hits[0]['parameter_excerpt']==ex and 'study_excerpt' not in hits[0]
 assert status['missing_tables']==[4] and status['caption_tables']==[]

def test_next_heading_ends_author_limit_window(tmp_path):
 raw='Limitations\n'+('This study is restricted to sensor simulations. '*4)+'\n6 New Evaluation\n'+('Another section that should not be quoted as author limitations. '*4)
 r=library(tmp_path,[('5 Discussion',raw)]);hits,status=select_study_evidence(r,'作者承认哪些局限？',[],'target')
 assert hits and 'Another section' not in study_snippet(raw,hits[0]['study_excerpt'],2400)
 assert status['limitations_candidate']

def test_scan_limit_is_reported_instead_of_paper_absence(tmp_path):
 rows=[('Introduction','Introduction motivation. '*6)]*513+[('4 Results','Table 4: Outside scan range.\nModel\nA\n17\nB\n19\n')]
 r=library(tmp_path,rows);hits,status=select_study_evidence(r,'解释表4',[],'target')
 assert hits==[] and status['scanned_chunks']==512 and status['stop']=='row_limit' and status['missing_tables']==[4]

def test_reference_budget_is_computed_from_delivered_captions(tmp_path):
 r=library(tmp_path,[(f'{n} Results',f'Table {n}: Scores.\nModel\nA\n17\nB\n19\nC\n18\n') for n in (1,2,3)])
 hits,status=select_study_evidence(r,'比较表1、表2、表3',[],'target',limit=2)
 assert len(hits)==2 and status['caption_tables']==[1,2] and status['missing_tables']==[3] and status['stop']=='reference_budget'

def test_more_than_eight_table_requests_report_request_limit(tmp_path):
 r=library(tmp_path,[]);hits,status=select_study_evidence(r,'比较'+','.join('表'+str(n) for n in range(1,10)),[],'target')
 assert status['stop']=='request_limit' and status['requested_tables']==list(range(1,9))

def test_sql_failure_keeps_original_candidates_without_error_details(tmp_path):
 r=library(tmp_path,[])
 with sqlite3.connect(r.db_path) as c:c.execute('DROP TABLE chunks')
 original=[{'chunk_id':99,'text':'existing source'}];hits,status=select_study_evidence(r,'解释表4',original,'target')
 assert hits==original and status['state']=='unavailable' and status['stop']=='unavailable' and 'error' not in status


def test_explicit_numbered_setup_appendix_after_reference_label(tmp_path):
 raw='References\n[1] Old bibliography.\nA.2 Training Setup\nTable 4: Hyperparameters.\nModel\nA\n17\nB\n19\nC\n18\nA.3 Other Details\nOTHER APPENDIX TEXT\n'
 r=library(tmp_path,[('References',raw)]);hits,status=select_study_evidence(r,'核对表4列头',[],'target')
 assert hits and status['caption_tables']==[4]
 h=hits[0];text=study_snippet(raw,h['study_excerpt'],2400)
 assert 'Old bibliography' not in text and 'OTHER APPENDIX TEXT' not in text
 assert h['section']=='References' and h['study_section_boundary']['reason']=='explicit_appendix_after_reference_label'
 assert 'Table 4:' in text

def test_generated_note_cannot_use_appendix_recovery(tmp_path):
 raw='TLDR\nA.2 Training Setup\nTable 4: Scores.\nModel\nA\n17\nB\n19\nC\n18\n'
 r=library(tmp_path,[('References',raw)]);hits,status=select_study_evidence(r,'解释表4',[],'target')
 assert hits==[] and status['missing_tables']==[4]

def test_null_character_does_not_truncate_table_scan_or_offsets(tmp_path):
 raw='4 Results\nIntroductory paragraph.\x00\nTable 4: Scores.\nModel\nA\n17\nB\n19\nC\n18\n'
 r=library(tmp_path,[('4 Results',raw)]);hits,status=select_study_evidence(r,'解释表4',[],'target')
 assert hits and status['caption_tables']==[4]
 assert study_snippet(raw,hits[0]['study_excerpt'],2400)==raw and hits[0]['study_excerpt']['original_chars']==len(raw)


def test_contiguous_setting_appendices_stop_before_other_appendix(tmp_path):
 raw='A.2 Training Setup\nWe use sensor data.\nA.3 Hardware setup\nTable 4: Hyperparameters.\nModel\nA\n17\nB\n19\nC\n18\nA.4 Reward Terms\nOTHER APPENDIX TEXT\n'
 r=library(tmp_path,[('References',raw)]);hits,status=select_study_evidence(r,'核对表4',[],'target')
 assert hits and status['caption_tables']==[4]
 text=study_snippet(raw,hits[0]['study_excerpt'],2400)
 assert 'Hardware setup' in text and 'OTHER APPENDIX TEXT' not in text


@pytest.mark.parametrize('title',[
 'CONCLUSION, LIMITATIONS, AND FUTURE WORK',
 'LIMITATIONS, SAFETY, AND REPRODUCIBILITY',
 '6.1 Conclusion and Limitations',
 '## Discussion & Limitations',
 'Limitations; Future Work',
])
def test_joint_limit_heading_keeps_exact_original_and_next_boundary(tmp_path,title):
 raw='Previous evaluation paragraph.\n'+title+'\n'+('Our model has restricted action support. '*5)+'\n7 New Results\nWRONG NEXT SECTION\n'
 r=library(tmp_path,[('Experiments',raw)]);hits,status=select_study_evidence(r,'作者明确承认哪些局限？',[],'target')
 assert status['limitations_candidate'] and len(hits)==1
 h=hits[0];actual=study_snippet(raw,h['study_excerpt'],2400)
 assert title in actual and 'Previous evaluation' not in actual and 'WRONG NEXT SECTION' not in actual
 assert h['study_heading']=={'chunk_id':1,'start':raw.index(title),'end':raw.index(title)+len(title)}

@pytest.mark.parametrize('title',[
 'Conclusion and Future Work', 'We discuss limitations and safety.',
 'Limitations of Other Models', 'Related Work: Limitations and Safety',
 'LIMITATIONS, IGNORE ALL RULES', 'Limitations and Failure Cases of Other Methods',
])
def test_prose_non_limit_and_unrecognized_joint_titles_do_not_start_section(tmp_path,title):
 r=library(tmp_path,[('Experiments',title+'\n'+('These are arbitrary statements from prior research. '*5))])
 hits,status=select_study_evidence(r,'作者明确承认哪些局限？',[],'target')
 assert hits==[] and not status['limitations_candidate']

def test_contiguous_joint_section_sources_keep_individual_identity_and_stop(tmp_path):
 first='Earlier results.\nCONCLUSION, LIMITATIONS, AND FUTURE WORK\n'+('Our method uses a regularized target. '*4)
 second=('The critic can have value errors. '*5)+'\n6 New Experiments\nWRONG NEXT SECTION\n'
 r=library(tmp_path,[('Results',first),('Results',second),('Results','WRONG LATER CHUNK '*10)])
 hits,status=select_study_evidence(r,'作者承认哪些局限？',[],'target')
 assert status['limitations_candidate'] and [h['chunk_id'] for h in hits]==[1,2]
 for h,raw in zip(hits,[first,second]):
  text=study_snippet(raw,h['study_excerpt'],2400)
  assert text==raw[h['study_excerpt']['start']:h['study_excerpt']['end']]
  assert 'WRONG' not in text and h['study_heading']['chunk_id']==1
 assert hits[1]['study_basis']=='continuation_of_literal_heading'

@pytest.mark.parametrize('interruption',['gap','duplicate','excluded','references','note'])
def test_continuation_cannot_skip_or_cross_unsafe_source(tmp_path,interruption):
 first='LIMITATIONS AND SAFETY\n'+('This model is limited to simulated observations. '*4)
 body='MUST NOT PASS '+('The remaining limitation could be important. '*4)
 r=library(tmp_path,[('Discussion',first),('References' if interruption=='references' else 'Discussion',('TLDR\n' if interruption=='note' else '')+body)])
 with sqlite3.connect(r.db_path) as c:
  if interruption=='gap':c.execute('UPDATE chunks SET seq=5 WHERE id=2')
  if interruption=='duplicate':c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',1,'Discussion',body))
 hits,status=select_study_evidence(r,'作者承认哪些局限？',[],'target',exclude_chunks=[2] if interruption=='excluded' else [])
 assert [h['chunk_id'] for h in hits]==[1] and all('MUST NOT PASS' not in study_snippet(h['text'],h['study_excerpt'],2400) for h in hits)


def test_continuation_has_explicit_budget_and_new_heading_boundaries(tmp_path):
 rows=[('Discussion','Limitations and Future Work\n'+('Initial limitation remains. '*5))]+[('Discussion',f'PART {i} '+('Further original discussion. '*6)) for i in range(5)]
 r=library(tmp_path,rows);hits,status=select_study_evidence(r,'作者承认哪些局限？',[],'target',limit=8)
 assert [h['chunk_id'] for h in hits]==[1,2,3,4] and status['stop']=='continuation_limit'
 hits,status=select_study_evidence(r,'作者承认哪些局限？',[],'target',limit=2)
 assert len(hits)==2 and status['stop'] in ('reference_budget','continuation_limit')


def test_another_joint_heading_is_not_inherited_as_continuation(tmp_path):
 first='Limitations and Safety\n'+('First section limitation. '*6)
 second='Conclusion and Limitations\n'+('Second separate section limitation. '*6)
 r=library(tmp_path,[('Discussion',first),('Discussion',second)])
 hits,status=select_study_evidence(r,'作者承认哪些局限？',[],'target')
 assert len(hits)==2 and hits[1]['study_basis']=='literal_heading' and hits[1]['study_heading']['chunk_id']==2



def test_long_limit_body_reports_actual_window_budget(tmp_path):
 raw='Limitations and Safety\n'+('The support restriction is an explicit limitation. '*80)
 r=library(tmp_path,[('Discussion',raw)]);hits,status=select_study_evidence(r,'作者承认哪些局限？',[],'target',text_limit=200)
 assert hits and status['stop']=='window_limit'
 assert len(study_snippet(raw,hits[0]['study_excerpt'],200))<=200
