"""真实结构选段必须承载阶段/目标/梯度，不能用反复出现的训练词替代。"""
import sqlite3
import pytest
from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever
from indexer.method_evidence import select_method_evidence,method_snippet
from indexer.training_evidence import training_topics,training_status

Q='请说明训练阶段、训练损失和参数更新、梯度阻断路径，以及推理阶段启用哪些模块。固定的是哪些对象？'

def library(tmp_path,rows):
    p=tmp_path/'train.db';c=sqlite3.connect(p);init_db(c)
    c.execute('INSERT INTO papers(id,title) VALUES (?,?)',('target','Sensor Control Study'))
    for n,(sec,txt) in enumerate(rows):
        c.execute('INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)',('target',n,sec,txt))
    c.commit();c.close();return PaperRetriever(str(p))

def test_training_question_without_method_word_uses_body(tmp_path):
    rows=[('Abstract','Training improves performance. '*12),
          ('3 Training Stages','Stage 0 pretrains the encoder before Stage 1 initialization from its checkpoint. The encoder is held fixed during stage 1. '+('The two stages are ordered. '*4)),
          ('3.1 Objectives','The policy parameters use Adam. Our loss combines value and prediction objectives. Gradients from the prediction loss update the encoder; the planner rollout is detached. '+('The policy is updated separately. '*4)),
          ('4 Deployment','At inference the planner is enabled only if the fixed threshold admits advice. During training the planner is disabled and no gradient reaches it. '+('This distinction concerns the planner. '*4))]
    r=library(tmp_path,rows);hits,status=select_method_evidence(r,Q,[],'target')
    assert {h['chunk_id'] for h in hits}=={2,3,4}
    assert status['training_lookup']['basis']=='literal_window_cues'
    assert status['training_lookup']['missing_topics']==[]
    assert status['requested_roles']==['training']
    assert all(h['method_excerpt'] for h in hits)

def test_loss_in_middle_is_not_lost_to_repeated_train_tokens(tmp_path):
    pre='Training is discussed here. '*75
    middle='The objective loss updates the policy parameters using Adam. Auxiliary gradients reach the encoder while the rollout is detached. '
    raw=pre+middle+('Training is discussed here. '*75)
    r=library(tmp_path,[('3 Training',raw)])
    hits,status=select_method_evidence(r,'解释训练损失、参数更新与梯度阻断。',[],'target',text_limit=650)
    assert len(hits)==1
    ex=hits[0]['method_excerpt'];snippet=method_snippet(raw,ex,650)
    assert middle in snippet
    assert snippet==raw[ex['start']:ex['end']]
    assert status['training_lookup']['missing_topics']==[]

def test_partial_cues_are_not_treated_as_training_complete(tmp_path):
    r=library(tmp_path,[('3 Training','We train the policy with a prediction loss. '+('The training data are collected from sensors. '*4))])
    hits,status=select_method_evidence(r,Q,[],'target')
    assert hits
    assert 'gradient_routing' in status['training_lookup']['missing_topics']
    assert 'fixed_items' in status['training_lookup']['missing_topics']
    assert status['training_lookup']['candidate_topics']==['objectives']

@pytest.mark.parametrize('query',['这篇论文的方法如何工作？哪些组件训练、固定或复用？','不讨论训练，解释方法如何工作。','实验使用了多少训练样本？'])
def test_generic_queries_do_not_request_training_detail_allocation(query):
    assert training_topics(query)==[]

def test_cue_is_not_semantic_freeze_verdict():
    status=training_status(['fixed_items'],['The encoder is not frozen.'])
    assert status['candidate_topics']==['fixed_items']
    assert 'verdict' not in status and 'is_frozen' not in status

@pytest.mark.parametrize('scope,section,query',[(('target','other'),'',Q),('target','3 Training',Q),('target','','继续阅读训练阶段。'),('target','','列出训练部分的参考文献。')])
def test_scopes_continuation_and_references_keep_existing_path(tmp_path,scope,section,query):
    r=library(tmp_path,[('3 Training','We optimize the loss with Adam. '+('The policy parameters are updated. '*6))]);original=r._hydrate([1],{})
    hits,status=select_method_evidence(r,query,original,scope,section)
    assert hits==original and status=={}

def test_explicit_parameter_window_remains_primary(tmp_path):
    raw='Learning rate a=0.003. '+('We train the policy with Adam. '*10)
    r=library(tmp_path,[('3 Training',raw)]);original=r._hydrate([1],{})
    ex={'start':0,'end':len('Learning rate a=0.003.')};original[0]['parameter_excerpt']=ex
    hits,status=select_method_evidence(r,'解释训练损失与梯度。',original,'target')
    assert hits[0]['parameter_excerpt']==ex
    assert status['training_lookup']['candidate_topics']==['updates']
    assert status['training_lookup']['missing_topics']==['objectives','gradient_routing']

def test_references_and_generated_note_do_not_become_training_details(tmp_path):
    note='TLDR\n'+('Stage 0 updates gradients with Adam while the teacher is frozen. '*5)
    refs='[1] A. Loss, arXiv preprint, 2020. [2] B. Gradients, Proceedings, 2021. [3] C. Training, Journal, 2022.'
    r=library(tmp_path,[('',note),('References',refs)])
    hits,status=select_method_evidence(r,Q,[],'target')
    assert not hits and status['training_lookup']['missing_topics']==training_topics(Q)


def test_detail_budget_does_not_fill_with_procedure_words(tmp_path):
    overview='Stage 0 initializes a teacher; the loss uses Adam and gradients reach the student. The teacher is frozen at inference. '+('The training procedure has two stages. '*4)
    objective='The full objective loss updates two parameter groups using Adam. The encoder receives auxiliary gradients but policy gradients are detached. '+('These are separately optimized parameter groups. '*4)
    filler='The input procedure first encodes sensor inputs, second normalizes the data, and third constructs a map. '+('The stages of this pipeline contain many steps and components. '*9)
    r=library(tmp_path,[('3 Training',overview),('3.1 Parameter Groups',objective),('3.2 Input Procedure',filler),('3.3 Matching Algorithm',filler)])
    hits,_=select_method_evidence(r,Q,[],'target',limit=2)
    assert {h['chunk_id'] for h in hits}=={1,2}


def test_training_parameter_request_keeps_existing_appendix_boundary(tmp_path):
    raw='Old bibliography.\nA\nTraining Details\nPretraining uses a batch size of 19 and a learning rate of 3e-5.'
    r=library(tmp_path,[('References',raw)])
    original=r._hydrate([1],{});original[0]['parameter_excerpt']={'start':raw.index('Training Details'),'end':len(raw)}
    hits,status=select_method_evidence(r,'预训练和微调的 `batch_size` 参数各是多少？',original,'target')
    assert hits==original and status=={}
