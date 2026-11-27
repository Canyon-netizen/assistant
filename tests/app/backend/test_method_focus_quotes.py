"""原句候选的实质边界：条件/对象、实际聊天投递、普通请求保持。"""
import copy

import pytest

from app.backend import chat
from app.backend.method_focus import focus_quotes, format_focus_quotes

Q='方法如何从观测到行动再到新状态？PPO与GRPO对延迟奖励的归因怎样不同？'
TEXTS=[
 'Our wrapper adds capabilities: (i) cloning; and (ii) an RL step that validates an action, advances the simulator, and returns the next observation, loss, reward, termination flag, and validity flag.',
 '3\nGROUNDED POLICY ENVIRONMENT\nAt turn t, the observed state is o, and tokens encode policy action u.',
 'Every token receives a group-relative signal. If R1 = R2, Eq. 9 becomes zero and the whole group supplies\nno task gradient. Other losses may still update the actor.',
]

def sources():return [dict(n=i+1,paper_id='test-paper',snippet=t,method_roles=['process'],section='Method') for i,t in enumerate(TEXTS)]
STATUS={'method_lookup':{'process_lookup':{'meaning_verified':False}}}


def test_exact_conditions_objects_and_original_number_offsets():
 ss=sources();before=copy.deepcopy(ss);rows=focus_quotes(ss,Q)
 assert [r['kind'] for r in rows]==['input_action','execution_return','gradient_scope']
 assert rows[0]['quote'].startswith('At turn t')
 assert rows[1]['n']==1 and 'termination flag, and validity flag' in rows[1]['quote']
 assert rows[2]['quote']=='If R1 = R2, Eq. 9 becomes zero and the whole group supplies\nno task gradient.'
 for r in rows:assert ss[r['n']-1]['snippet'][slice(*r['span'])]==r['quote'] and not r['meaning_verified']
 assert ss==before


@pytest.mark.parametrize('change',[
 lambda s:s[0].update(paper_id='other'),
 lambda s:s[0].update(paper_id=[]),
 lambda s:s[0].update(n=True),
 lambda s:s[0].update(n=2),
])
def test_invalid_or_mixed_catalog_does_not_emit(change):
 ss=sources();change(ss);assert focus_quotes(ss,Q)==[]


@pytest.mark.parametrize('field,value',[('evidence_origin','summary_or_note'),('section','References'),('method_roles',[])])
def test_non_method_source_is_not_used(field,value):
 ss=sources();ss[2][field]=value
 assert not any(r['kind']=='gradient_scope' for r in focus_quotes(ss,Q))


@pytest.mark.parametrize('wrap',[lambda t:'```text\n'+t+'\n```',lambda t:'`'+t+'`'])
def test_code_literals_do_not_supply_conditions(wrap):
 ss=sources();ss[2]['snippet']=wrap(TEXTS[2]);assert not any(r['kind']=='gradient_scope' for r in focus_quotes(ss,Q))


def test_truncated_or_overlong_condition_is_not_repaired():
 ss=sources();ss[2]['snippet']=TEXTS[2].split('gradient.')[0]+'gradient'
 assert not any(r['kind']=='gradient_scope' for r in focus_quotes(ss,Q))
 ss[2]['snippet']='If '+('x '*500)+'there is no task gradient.'
 assert not any(r['kind']=='gradient_scope' for r in focus_quotes(ss,Q))


def test_conditional_prefix_to_execution_is_kept():
 ss=sources();ss[0]['snippet']='Only if calibrated, the wrapper exposes an RL step that validates an action, advances the simulator, and returns the next observation.'
 row=next(r for r in focus_quotes(ss,Q) if r['kind']=='execution_return');assert row['quote'].startswith('Only if calibrated')


def test_next_observation_or_unqualified_gradient_is_not_input_or_scoped():
 ss=sources();ss[1]['snippet']='The action advances the simulator and produces the next observation.';ss[2]['snippet']='If returns coincide, the gradient is zero.'
 assert [r['kind'] for r in focus_quotes(ss,Q)]==['execution_return']


def test_generic_or_ferpo_question_and_unscoped_context_keep_original_path():
 ss=sources()
 for q in ['总结论文','forward-KL actor拟合与SNIS采样如何衔接？']:
  assert format_focus_quotes(ss,q)==''
 assert '原字重点候选' not in chat.build_context_text(ss,scoped=False,local_status=STATUS,question=Q)
 assert '原字重点候选' not in chat.build_context_text(ss,scoped=True,question=Q)


def test_real_context_keeps_full_source_and_appends_exact_focus():
 ss=sources();text=chat.build_context_text(ss,scoped=True,local_status=STATUS,question=Q)
 assert '原字重点候选' in text
 for s in ss:assert s['snippet'] in text
 for r in focus_quotes(ss,Q):assert r['quote'] in text
 assert '[3] 梯度条件' in text and '所有梯度' in text


@pytest.mark.parametrize('prefix',['We do not expose','We never implement','Without calibration we expose','If calibrated we expose','We may someday expose','We will expose'])
def test_prefix_negation_condition_and_modality_are_not_removed(prefix):
 ss=sources();ss[0]['snippet']=prefix+' an RL step that validates an action, advances the simulator, and returns the next observation.'
 row=next(r for r in focus_quotes(ss,Q) if r['kind']=='execution_return');assert row['quote']==ss[0]['snippet']
