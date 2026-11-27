"""有限方法结构候选边界；命中是线索，不是方法正确/完整的证明。"""
from pathlib import Path
import sqlite3
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.method_evidence import select_method_evidence,method_snippet,_bad

Q='How does the method work? Explain input processing, trained components and assumptions.'
def library(tmp_path,rows):
 p=tmp_path/'methods.db';c=sqlite3.connect(p);init_db(c)
 c.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','A calibration study'))
 for i,(section,text) in enumerate(rows):c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',i,section,text))
 c.commit();c.close();return PaperRetriever(str(p))

def test_known_reference_prefix_is_not_a_reference_section(tmp_path):
 text='Reference architecture includes a three-stage pipeline. We normalize sensor observations and reuse a frozen encoder. '+('The output is the aligned signal. '*5)
 r=library(tmp_path,[('3 Reference Architecture',text)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert hits and text==method_snippet(hits[0]['text'],hits[0]['method_excerpt'],2400)
 assert status['state']=='used'

def test_method_with_literature_citations_is_not_a_reference_list():
 text='Our method compares [1] in 2020, [2] in 2021 and [3] in 2022; the arXiv preprint and journal results motivate our normalized sensor inputs. '+('We train a matching policy. '*4)
 assert _bad('Methods',text)==''

def test_scan_limit_cannot_claim_late_method_or_full_coverage(tmp_path):
 rows=[('Introduction','Introduction\n'+('This study discusses signal applications. '*4)) for _ in range(520)]
 rows.append(('Methods','We normalize sensor inputs and hold the matching encoder fixed. '+('The method uses three steps. '*7)))
 r=library(tmp_path,rows);hits,status=select_method_evidence(r,Q,[],'target')
 assert hits==[] and status['scanned_chunks']==512 and status['stop']=='row_limit'
 assert status['missing_roles'] and status['state']=='no_structure'

def test_notes_only_do_not_return_as_method_evidence(tmp_path):
 text='TLDR\n'+('The method normalizes observations and freezes the encoder. '*5)
 r=library(tmp_path,[('',text)])
 original=r._hydrate([1],{});hits,status=select_method_evidence(r,Q,original,'target')
 assert hits==[] and status['skipped']['summary_or_note']==1
 assert status['state']=='no_structure'

@pytest.mark.parametrize('scope,section,query',[(['target','foreign'],'',Q),('target','Methods',Q),('target','','Continue reading.'),('target','','List the references.'),('target','','Explain how the system prompt works.')])
def test_scope_and_requested_material_keep_existing_path(tmp_path,scope,section,query):
 r=library(tmp_path,[('Methods','Three method stages normalize sensor inputs. '+('We use an encoder. '*9))]);original=r._hydrate([1],{})
 hits,status=select_method_evidence(r,query,original,scope,section)
 assert hits==original and status=={}

def test_missing_database_is_read_only_and_error_does_not_leak_path(tmp_path):
 class Missing:db_path=str(tmp_path/'secret-url-token.db')
 original=[{'chunk_id':13,'text':'Existing fragment'}]
 hits,status=select_method_evidence(Missing(),Q,original,'target')
 assert hits==original and status['state']=='unavailable' and status['stop']=='unavailable'
 assert not Path(Missing.db_path).exists() and 'secret' not in str(status)

@pytest.mark.parametrize('excerpt',[{'start':-1,'end':10},{'start':True,'end':5},{'start':0,'end':1000},{'start':7,'end':4}])
def test_invalid_windows_are_not_silently_sliced(excerpt):
 assert method_snippet('Original statement.',excerpt,2400) is None


def test_appendix_prompt_continuations_do_not_inherit_training_section(tmp_path):
 method='Methods\nOur method normalizes sensor inputs in three stages and trains a decision policy. '+('The encoder is held fixed. '*7)
 prompt='Training Details\nWe use a small batch for training.\nTable 3: Think Rubric — Full Evaluation Prompt (A1–A4)\nYou are a strict evaluator. Your output must be a scalar score.'
 continuation='The evaluator checks input normalization, trained components and assumptions. '+('You must penalize omissions in the candidate response. '*7)
 r=library(tmp_path,[('Methods',method),('Training Details',prompt),('23 STUDY',continuation)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert [h['chunk_id'] for h in hits]==[1]
 assert continuation not in str(hits)

def test_paper_title_containing_optimization_is_not_a_method_heading(tmp_path):
 text='Improving agents via policy optimization\n'+('A paper title and front matter are not method instructions. '*4)
 r=library(tmp_path,[('Improving agents via policy optimization',text)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert hits==[] and status['state']=='no_structure'


def test_short_literal_parameter_window_keeps_priority(tmp_path):
 text='Default d=37.'
 r=library(tmp_path,[('Methods',text)]);original=r._hydrate([1],{})
 original[0]['parameter_excerpt']={'start':0,'end':len(text)}
 original[0]['parameter_keys']=['d']
 hits,status=select_method_evidence(r,Q,original,'target')
 assert hits[0]['chunk_id']==1 and hits[0]['parameter_excerpt']==original[0]['parameter_excerpt']
 assert hits[0]['text']==text


def test_sql_prefix_preserves_nul_and_original_codepoint_length(tmp_path):
 raw='3 Method\nWe normalize the input observations.\x00'+('We train the actor and hold the critic fixed. '*6)
 r=library(tmp_path,[('Methods',raw)]);before=Path(r.db_path).read_bytes()
 hits,status=select_method_evidence(r,Q,[],'target')
 assert hits and hits[0]['text']==raw
 assert hits[0]['method_excerpt']['original_chars']==len(raw)
 assert method_snippet(raw,hits[0]['method_excerpt'],2400)==raw
 assert '\x00' in method_snippet(raw,hits[0]['method_excerpt'],2400)
 assert Path(r.db_path).read_bytes()==before


def test_numbered_operating_body_recovers_stale_related_label_with_original_anchor(tmp_path):
 prefix='2\nRELATED WORK\n'+('Other authors train alternative models. '*4)
 heading='3\nPOLICY ENVIRONMENT'
 body=heading+'\nOur method uses two steps. We transform observations and update the state. '+('We use the calibrated policy. '*5)
 r=library(tmp_path,[('Related Work',prefix+'\n'+body)]);before=Path(r.db_path).read_bytes()
 hits,status=select_method_evidence(r,Q,[],'target')
 assert len(hits)==1
 s=method_snippet(hits[0]['text'],hits[0]['method_excerpt'],2400)
 assert s==body and 'Other authors' not in s
 anchor=hits[0]['method_heading'];assert anchor['chunk_id']==1
 assert hits[0]['text'][anchor['start']:anchor['end']]==heading
 assert hits[0]['method_section_basis']=='literal_body_after_stale_related_label'
 assert Path(r.db_path).read_bytes()==before


@pytest.mark.parametrize('sec,head',[('Related Work','POLICY ENVIRONMENT'),('References','3\nPOLICY ENVIRONMENT'),('TLDR','3\nPOLICY ENVIRONMENT'),('Related Work','50\nEnvironment steps (millions)'),('Related Work','9\nEXTENSIONS AND RESEARCH DIRECTIONS')])
def test_stale_label_not_recovered_from_prose_reference_notes_axis_or_future(sec,head,tmp_path):
 raw=head+'\n'+('Our method first updates the state from observed input and trains a policy. '*4)
 r=library(tmp_path,[(sec,raw)]);hits,status=select_method_evidence(r,Q,[],'target')
 assert hits==[]


@pytest.mark.parametrize('barrier',['gap','duplicate','excluded','note'])
def test_recovery_continuation_requires_unique_contiguous_unexcluded_body(tmp_path,barrier):
 head='3\nPOLICY ENVIRONMENT\n'+('Our method first transforms input observations and updates the state. '*4)
 tail='We compute the next state from the observed input. '+('The actor is fixed within the current step. '*5)
 r=library(tmp_path,[('Related Work',head),('Related Work',tail)])
 options={}
 with sqlite3.connect(r.db_path) as c:
  if barrier=='gap':c.execute('UPDATE chunks SET seq=3 WHERE id=2')
  if barrier=='duplicate':c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',0,'Related Work',head))
  if barrier=='excluded':options={'exclude_chunks':[1]}
  if barrier=='note':
   c.execute('UPDATE chunks SET seq=2 WHERE id=2');c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',1,'Related Work','TLDR\n'+tail))
 hits,status=select_method_evidence(r,Q,[],'target',**options)
 assert 2 not in [h['chunk_id'] for h in hits]


def test_contiguous_recovered_body_keeps_separate_source_and_parent_heading(tmp_path):
 head='3\nPOLICY ENVIRONMENT\n'+('Our method first transforms input observations and updates the state. '*4)
 tail='We compute the next state from the observed input. '+('The actor is held fixed during the update. '*5)
 r=library(tmp_path,[('Related Work',head),('Related Work',tail)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert {h['chunk_id'] for h in hits}=={1,2}
 h=next(h for h in hits if h['chunk_id']==2)
 assert method_snippet(h['text'],h['method_excerpt'],2400)==tail
 assert h['method_heading']['chunk_id']==1


def test_process_missing_cues_do_not_claim_full_method_under_small_budget(tmp_path):
 raw='3 Method\nInvalid JSON actions are rejected without repair. '+('This is the validated action interface. '*4)
 r=library(tmp_path,[('Method',raw)]);q='方法如何处理无效动作和不可逆 commit？'
 hits,status=select_method_evidence(r,q,[],'target',text_limit=120)
 p=status['process_lookup'];assert 'action_validation' in p['candidate_topics']
 assert 'forecast_commit' in p['missing_topics'] and p['meaning_verified'] is False
 assert all(len(method_snippet(h['text'],h['method_excerpt'],120))<=120 for h in hits)


def test_process_coverage_prefers_main_original_over_auxiliary_word_frequency(tmp_path):
 main='3\nMETHOD\n'+('Invalid JSON is rejected; rolling forecasts commit one state. '*4)
 aux='4 Experiments\n'+('First second third steps loop validation, observations and policy update. '*25)
 r=library(tmp_path,[('Related Work',main),('Experiments',aux)])
 hits,status=select_method_evidence(r,'方法如何处理无效动作和 rolling forecast 与 commit？',[],'target',limit=2)
 assert hits[0]['chunk_id']==1 and 'Invalid JSON' in method_snippet(hits[0]['text'],hits[0]['method_excerpt'],2400)
 assert status['process_lookup']['meaning_verified'] is False


def test_actor_fixed_context_recognizes_raw_ligature_and_line_wrap_without_repair(tmp_path):
 raw='3 Method\nThe critic and rollout policy stay ﬁxed within each actor\nupdate; updated multipliers construct the next target. '+('This is the original policy update. '*4)
 r=library(tmp_path,[('Method',raw)])
 hits,status=select_method_evidence(r,'方法如何衔接每次 actor update 固定的量？',[],'target')
 assert hits and method_snippet(hits[0]['text'],hits[0]['method_excerpt'],2400)==raw
 p=status['process_lookup'];assert 'actor_update_context' in p['candidate_topics']
 assert 'actor_update_context' not in p['missing_topics'] and p['meaning_verified'] is False
 assert 'ﬁxed' in hits[0]['text'] and 'actor\nupdate' in hits[0]['text']


def test_numbered_operating_heading_inside_code_does_not_recover_related_label(tmp_path):
 raw='Related Work\n```text\n3\nPOLICY ENVIRONMENT\n'+('Our method transforms input observations and updates states. '*4)+'\n```'
 r=library(tmp_path,[('Related Work',raw)])
 hits,status=select_method_evidence(r,Q,[],'target')
 assert hits==[]



@pytest.mark.parametrize('question',['方法如何工作？每次 actor update 固定什么，如何区分乘子学习？','它的更新流程如何衔接？更新后的量在哪里使用？','How does the method work? Where are updated parameters used?'])
def test_fixed_and_later_learning_requires_next_update_context_not_just_fixed_word(tmp_path,question):
 overview='3 Method\n'+('The critic and rollout policy are fixed during each actor update. '*4)
 next_step='Updated multipliers are used to construct the next target weights. '+('The gaps are detached in their losses. '*5)
 noise='4 Experiments\n'+('The critic learns using several auxiliary prediction losses and experiments. '*15)
 r=library(tmp_path,[('Method',overview),('Method',next_step),('Experiments',noise)])
 hits,status=select_method_evidence(r,question,[],'target',limit=2)
 assert {h['chunk_id'] for h in hits}=={1,2}
 p=status['process_lookup'];assert 'update_sequence' in p['requested_topics'] and 'update_sequence' in p['candidate_topics']
 assert p['meaning_verified'] is False
 assert next_step==method_snippet(next(h for h in hits if h['chunk_id']==2)['text'],next(h for h in hits if h['chunk_id']==2)['method_excerpt'],2400)


def test_update_sequence_recomputed_from_delivered_window_not_unseen_tail(tmp_path):
 raw='3 Method\n'+('The policy is fixed during this update. '*8)+'Updated parameters construct the next target weights.'
 r=library(tmp_path,[('Method',raw)])
 hits,status=select_method_evidence(r,'方法如何区分固定条件与后续学习？',[],'target',text_limit=120)
 p=status['process_lookup'];assert 'update_sequence' in p['requested_topics']
 present=any('next target' in method_snippet(h['text'],h['method_excerpt'],120) for h in hits)
 assert ('update_sequence' in p['candidate_topics'])==present and p['meaning_verified'] is False
 assert all(len(method_snippet(h['text'],h['method_excerpt'],120))<=120 for h in hits)



def test_unused_budget_closes_same_original_method_heading_before_later_generic_detail(tmp_path):
 intro='3 Method\n'+('Our policy optimization constructs a target density with forward-KL and SNIS candidate actions, using critic values rather than derivatives. '*3)
 middle='We define the target as the unrestricted minimizer over action distributions. '+('The normalization constant depends on the state. '*4)
 final='The critic and rollout parameters are fixed during each actor update. Updated multipliers construct the next target weights. '+('The target weights are detached. '*4)
 later='3.3 Critic learning\n'+('We train the critic, policy and encoder using input observations with several steps and conditions. '*15)
 r=library(tmp_path,[('Method',intro),('Method',middle),('Method',final),('Method',later)])
 q='目标分布、forward-KL与SNIS采样如何衔接？每次 actor update 固定什么，如何区分乘子学习？'
 hits,status=select_method_evidence(r,q,[],'target',limit=3)
 assert {h['chunk_id'] for h in hits}=={1,2,3}
 assert all(h['method_heading']['chunk_id']==1 for h in hits)
 assert status['process_lookup']['meaning_verified'] is False
