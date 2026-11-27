"""语义专问不能被无关结构词频覆盖；诊断附录不是普通方法解释。"""
import sqlite3
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.method_evidence import select_method_evidence,method_snippet

Q='How does the method work? Explain input processing, trained components and assumptions.'

def library(tmp_path,rows):
 path=tmp_path/'relevance.db'
 with sqlite3.connect(path) as con:
  init_db(con);con.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Signal calibration'))
  for i,(sec,text) in enumerate(rows):con.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',i,sec,text))
 return PaperRetriever(str(path))

def test_single_method_question_keeps_its_valid_semantic_candidate(tmp_path):
 r=library(tmp_path,[
  ('3 Method','Our pipeline first normalizes observations, then trains the encoder. '+('The method uses three steps. '*8)),
  ('3.2 Sequence Planning','The planner evaluates three temporal patterns over a bounded horizon and combines their costs with the policy score. '+('It produces action logits from the modeled trajectories. '*5)),
  ('4 Training','The encoder is trained using sensor grids and is held fixed after calibration. '+('Each training batch uses synchronized measurements. '*5))])
 hit=dict(r._hydrate([2],{})[0],match='semantic',source='vector',question_indices=[1])
 hits,status=select_method_evidence(r,'Explain how the method works.',[hit],'target')
 assert 2 in [h['chunk_id'] for h in hits]
 kept=next(h for h in hits if h['chunk_id']==2)
 assert kept['question_indices']==[1] and kept['text']==hit['text']
 assert status['state']=='used'

def test_appendix_diagnostics_do_not_displace_operation_body(tmp_path):
 r=library(tmp_path,[
  ('3 Method','Our method consists of two stages: encode the observations, then match trajectories. '+('The procedure uses the resulting vector. '*5)),
  ('3.1 Inputs','We convert input sensor observations into a normalized vector before matching. '+('This input representation preserves relative geometry. '*5)),
  ('4 Training','We train the encoder with synchronized sensor samples. '+('The parameters are updated with matching loss. '*5)),
  ('5 Limitations','The method assumes stationary calibration. '+('If calibration changes the guarantee does not apply. '*5)),
  ('F Per-seed diagnostics','The diagnostics include input data, training, optimization, assumptions and a procedure loop. '*7),
  ('G Artifact map and implementation checks','The training pipeline consists of steps for checking input data and assumptions. '*7),
  ('C Development evidence and rejected variants','Our rejected method consists of three steps, inputs and training. '*7)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert {h['chunk_id'] for h in hits}=={1,2,3,4}
 assert all('diagnostic' not in method_snippet(h['text'],h['method_excerpt'],2400).lower() for h in hits)


def test_mixed_case_roman_method_heading_recovers_body_and_stops_related_work(tmp_path):
 related='II. Related Work\nOther authors train alternative models. '+('Their input observations are encoded using three steps. '*5)
 method='III. Proposed Methodology\nOur method uses two stages. First normalize sensor observations and then match the resulting vector. '+('We reuse a frozen encoder during deployment. '*5)
 r=library(tmp_path,[('Signal calibration',related),('Signal calibration',method)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert [h['chunk_id'] for h in hits]==[2] and status['state']=='used'
 assert method_snippet(hits[0]['text'],hits[0]['method_excerpt'],2400)==method


def test_explicit_diagnostic_method_question_keeps_existing_retrieval(tmp_path):
 r=library(tmp_path,[('G Artifact map and implementation checks','The artifact map describes how the implementation checks work. '*5)])
 original=r._hydrate([1],{})
 hits,status=select_method_evidence(r,'Explain how the method artifact checks work.',original,'target')
 assert hits==original and status=={}


def test_explicit_parameter_window_survives_diagnostic_appendix_filter(tmp_path):
 text='Table 5: Default calibration settings. Default d=37. '+('These settings are shared by the reported benchmarks. '*4)
 r=library(tmp_path,[('Methods','Our method first calibrates observations and then matches trajectories. '*5),('C Development evidence and rejected variants',text)])
 hit=r._hydrate([2],{})[0];a=text.index('Default d=');b=a+len('Default d=37.')
 hit['parameter_excerpt']={'start':a,'end':b};hit['parameter_keys']=['d']
 hits,_=select_method_evidence(r,'Explain how the method works and the default d.',[hit],'target')
 kept=next((h for h in hits if h['chunk_id']==2),None)
 assert kept and kept['parameter_excerpt']==hit['parameter_excerpt']
 assert kept['text'][a:b]=='Default d=37.'


def test_invalid_parameter_offsets_cannot_bypass_diagnostic_filter(tmp_path):
 text='Diagnostics describe input data and training. '*5
 r=library(tmp_path,[('G Artifact map and implementation checks',text)])
 hit=r._hydrate([1],{})[0];hit['parameter_excerpt']={'start':True,'end':99999}
 hits,_=select_method_evidence(r,Q,[hit],'target')
 assert hits==[]



def test_unrecognized_body_boundary_keeps_semantic_method_candidate(tmp_path):
 r=library(tmp_path,[
  ('2 Method','Our pipeline uses three steps. First normalize observations, then match samples. '*5),
  ('3 Signal Geometry','We compute the aligned output by backward recursion over the input states. '+('This step preserves geometric constraints during each update. '*5)),
  ('4 Limitations','The alignment assumes synchronized measurements. '*6)])
 hit=dict(r._hydrate([2],{})[0],match='semantic',source='vector',question_indices=[1])
 hits,status=select_method_evidence(r,'Explain how the method works.',[hit],'target')
 assert hits[0]['chunk_id']==2 and hits[0]['question_indices']==[1]
 kept=hits[0];ex=kept['method_excerpt']
 assert kept['text'][ex['start']:ex['end']]==method_snippet(kept['text'],ex,2400)
 assert kept['method_section_basis']=='literal_body_boundary'
 assert 'procedure' in kept['method_roles']


def test_unknown_roman_body_starts_after_introduction_and_stops_at_related_work(tmp_path):
 intro='I. Introduction\nOther methods process measurements. '+('Earlier work is discussed for context. '*5)
 body='III. S PECTRAL ALIGNMENT\nWe derive the output by backward recursion. '+('Each step computes the new state from the previous state. '*5)
 related='IV. Related Work\nOther authors derive a different policy. '+('Their input normalization has three steps. '*5)
 raw=intro+'\n'+body+'\n'+related
 r=library(tmp_path,[('Signal calibration',raw)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert len(hits)==1 and status['state']=='used'
 assert method_snippet(raw,hits[0]['method_excerpt'],2400).strip()==body.strip()


def test_auxiliary_conditions_do_not_imply_procedure_candidate(tmp_path):
 r=library(tmp_path,[('5 Limitations','The evaluation assumes a known calibration profile. '+('If the calibration changes the bound no longer applies. '*6))])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert hits and 'procedure' not in hits[0]['method_roles']
 assert 'procedure' not in status['candidate_roles']
 assert 'procedure' in status['missing_roles']


def test_unknown_heading_does_not_inherit_method_identity_without_operations(tmp_path):
 r=library(tmp_path,[
  ('Methods','Our method first normalizes sensor inputs and then matches states. '*5),
  ('3 Signal Geometry','This section assumes a fixed measurement range. '+('If the range changes these conditions no longer apply. '*5))])
 hits,status=select_method_evidence(r,Q,[],'target')
 auxiliary=next(h for h in hits if h['chunk_id']==2)
 assert 'procedure' not in auxiliary['method_roles']
 assert auxiliary['method_section_basis']=='literal_body_boundary'


def test_unknown_boundary_cannot_unblock_prompt_or_reference_continuations(tmp_path):
 r=library(tmp_path,[
  ('Methods','Our method first normalizes sensor inputs and then matches states. '*5),
  ('Training Details','Table 3: Full Evaluation Prompt\nYou are an evaluator. Your output must be a scalar.'),
  ('23 Signal Geometry','We derive output by backward recursion over input states. '+('You must rate the candidate response for each step. '*6)),
  ('References','REFERENCES\n'+('[1] Example, arXiv preprint, 2020. '*8)),
  ('24 Signal Geometry','We compute the output by backward recursion. '+('Each step encodes observations and trains the policy. '*6))])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert [h['chunk_id'] for h in hits]==[1]


def test_formula_symbols_are_not_neutral_body_headings(tmp_path):
 r=library(tmp_path,[('Signal calibration','1 ∑\n'+('The equation assumes a restricted domain. '*7))])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert hits==[] and status['state']=='no_structure'



def test_unknown_split_chart_labels_do_not_create_method_section(tmp_path):
 raw='3\nScore\n'+('The plot reports the first step, second step and training comparison. '*7)
 r=library(tmp_path,[('Experiments',raw)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert all('procedure' not in h.get('method_roles',[]) for h in hits)
 assert 'procedure' in status['missing_roles']


def test_literal_neutral_procedure_competes_with_known_method_overview(tmp_path):
 r=library(tmp_path,[
  ('3 Signal Decomposition','3 Signal Decomposition\nOur procedure consists of three steps. First decompose the signal, second align the components, third reconstruct the output. '+('Each step uses the preceding state. '*4)),
  ('4 Policy Optimization','4 Policy Optimization\nThe method uses a learned policy and updates its weights. '+('The optimizer trains the policy from recorded examples. '*5))])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert hits[0]['chunk_id']==1
 assert hits[0]['method_section_basis']=='literal_body_boundary'


def test_result_and_metric_headings_do_not_displace_operation_body(tmp_path):
 r=library(tmp_path,[
  ('3 Signal Geometry','3 Signal Geometry\nWe derive the output by backward recursion. '+('Each step updates the aligned state. '*6)),
  ('4.2 Main Result','The first three training steps outperform earlier models. '+('The input images are normalized for this comparison. '*6)),
  ('Appendix','B.2\nMetric Definitions\n'+('The first metric encodes input images and reports optimization steps. '*7))])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert 2 not in [h['chunk_id'] for h in hits]
 assert all('procedure' not in h['method_roles'] for h in hits if h['chunk_id']==3)



def test_multiword_plot_labels_keep_experimental_context(tmp_path):
 raw='3\nRelative Score\n'+('The first step is compared against a second step and third step. '*7)
 r=library(tmp_path,[('Experiments',raw)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert all('procedure' not in h.get('method_roles',[]) for h in hits)
 assert 'procedure' in status['missing_roles']


def test_operation_body_input_precedes_introduction_summary(tmp_path):
 r=library(tmp_path,[
  ('Introduction','Our method transforms input observations and maps input images. '+('Our method transforms input observations for a pipeline. '*6)),
  ('3 Signal Geometry','3 Signal Geometry\nWe compute the aligned output. We convert input observations into a normalized grid. '+('The grid preserves the geometry used by the controller. '*5))])
 hits,status=select_method_evidence(r,Q,[],'target',limit=2)
 assert hits[0]['chunk_id']==2
 assert any(h['chunk_id']==2 and 'input' in h['method_roles'] for h in hits)



def test_adjacent_body_sections_share_bounded_literal_window(tmp_path):
 inputs='3 Signal Geometry\nWe convert input observations into a normalized grid. '+('The grid preserves spatial information for the controller. '*4)
 training='4 Policy Updates\nWe update the policy using calibrated grids and hold the encoder fixed. '+('The training loss changes the policy weights only. '*4)
 related='5 Related Work\nOther authors train alternative policies. '+('Their input transformations differ from ours. '*4)
 raw=inputs+'\n'+training+'\n'+related
 r=library(tmp_path,[('Methods',raw)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert len(hits)==1
 snippet=method_snippet(raw,hits[0]['method_excerpt'],2400)
 assert inputs in snippet and training in snippet and 'Other authors' not in snippet
 assert {'input','training'}<=set(hits[0]['method_roles'])
 assert len(snippet)<=2400
