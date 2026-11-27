"""真实限定省略的字面提示及漂移边界，不把规则当语义验证。"""
import copy
import pytest
from app.backend.citation_audit import audit_for_reply
from app.backend.method_qualifiers import review_for_reply as review,bound_entries
from app.backend import export

RAW='GRPO uses the same signal. Without a learned value function, it cannot identify earlier credit. If R1 = R2, Eq. 9 gives zero and the group supplies no task gradient.'
REPLY='😀GRPO无价值函数；若回报相同，梯度为零 [4]。'
Q='本文方法如何工作？PPO与GRPO的归因有何不同？'
def sources(raw=RAW,n=4):return [dict(n=n,paper_id='fixture',method_roles=['procedure'],section='Method',snippet=raw)]


def test_actual_two_qualifiers_bind_original_condition_reply_and_sources():
 ss=sources();before=copy.deepcopy(ss);r=review(REPLY,ss)
 assert r['attention']==2 and r['status']=='needs_review' and r['meaning_verified'] is False
 assert {e['kind'] for e in r['entries']}=={'task_gradient','learned_value'}
 for e in r['entries']:
  assert REPLY[slice(*e['span'])]==e['claim'] and REPLY[slice(*e['context_span'])]==e['context']
  for c in e['source_checks'][0]['candidates']:assert RAW[slice(*c['source_span'])]==c['raw']
 task=next(e for e in r['entries'] if e['kind']=='task_gradient')
 assert task['source_checks'][0]['candidates'][0]['raw'].startswith('If R1 = R2')
 assert bound_entries(r,REPLY,ss)==r['entries'] and ss==before


@pytest.mark.parametrize('text',[
 'GRPO没有学习价值函数；任务梯度为零 [4]。',
 'No learned value function; the task gradient is zero [4].',
 '不能断言梯度为零 [4]。','片段不足以说明无价值函数 [4]。',
 '并非梯度为零 [4]。','这不意味着所有梯度为零 [4]。','Task gradient is zero; that does not mean zero gradients [4].',
 '梯度为零？','```text\n梯度为零 [4]。\n```','`无价值函数 [4]`',
 '[梯度为零](https://example.org) [4]。',
 '梯度为零 [5]。','梯度为零。','梯度为零\n[4]。','梯度为零 [4,-5]。',
])
def test_kept_qualified_question_code_links_or_no_actual_same_sentence_source(text):
 r=review(text,sources());assert not r['entries'] and r['status']=='not_checked'


def test_different_algorithm_learned_mention_does_not_suppress_broad_claim():
 r=review('GRPO无价值函数，但PPO使用学习价值函数 [4]。',sources());assert r['attention']==1


@pytest.mark.parametrize('change',[
 lambda s:s.append(copy.deepcopy(s[0])),
 lambda s:s[0].update(evidence_origin='summary_or_note'),
 lambda s:s[0].update(section='References'),
 lambda s:s[0].update(title=RAW),
 lambda s:s[0].update(snippet='```text\n'+RAW+'\n```'),
 lambda s:s[0].update(snippet='The gradient is zero. There is no value function.'),
])
def test_without_actual_qualified_original_no_scientific_alarm_is_invented(change):
 ss=sources();change(ss);assert review(REPLY,ss)['entries']==[]


def test_truncated_and_code_qualified_text_not_completed():
 assert review('梯度为零 [4]。',sources('If R1 = R2, no task gradient'))['entries']==[]
 assert review('梯度为零 [4]。',sources('`If R1 = R2, no task gradient.`'))['entries']==[]
 r=review(REPLY,sources('x'*6001));assert r['coverage']=='partial' and r['entries']==[]


@pytest.mark.parametrize('change',[
 lambda r,s:r.update(reply_chars=0),lambda r,s:r.update(attention=1),
 lambda r,s:r['entries'][0].update(span=[0,4]),
 lambda r,s:r['entries'][0].update(context_span=[0,4]),
 lambda r,s:r['entries'][0].update(cited_numbers=[5]),
 lambda r,s:r.update(meaning_verified=True),
 lambda r,s:s[0].update(snippet='changed'),
 lambda r,s:s[0].update(paper_id='changed'),
 lambda r,s:s.append(copy.deepcopy(s[0])),
])
def test_drift_cannot_be_exported_as_bound_original(change):
 ss=sources();r=review(REPLY,ss);change(r,ss);assert bound_entries(r,REPLY,ss) is None
 msg=dict(role='assistant',content=REPLY,sources=ss,citation_audit=dict(qualifier_review=r))
 assert '无法绑定' in '\n'.join(export._qualifier_lines(msg))


def test_exports_escape_raw_qualifier_and_preserve_body_without_model_calls():
 raw=RAW.replace('Without','<img onerror=bad()> Without');ss=sources(raw);r=review(REPLY,ss)
 msg=dict(role='assistant',content=REPLY,sources=ss,citation_audit=dict(qualifier_review=r));data=dict(messages=[msg])
 md=export.to_markdown(data);html=export.to_html(data)
 assert REPLY in md and '限定词回看' in md and 'no task gradient' in md
 assert '限定词回看' in html and '&lt;img' in html and '<img' not in html
 assert msg['content']==REPLY


def test_gate_uses_actual_method_scope_not_single_source_guess():
 assert 'qualifier_review' not in audit_for_reply(REPLY,sources(),question=Q,scoped=False)
 assert 'qualifier_review' not in audit_for_reply(REPLY,sources(),question='结果如何？',scoped=True)
 assert audit_for_reply(REPLY,sources(),question=Q,scoped=True)['qualifier_review']['attention']==2


def test_budget_and_bad_identity_preserve_unknown():
 r=review(('梯度为零 [4]。'*20),sources());assert r['attention']==16 and r['coverage']=='partial' and r['omitted']==4
 assert review(None,sources())['status']=='unavailable'
 assert review(REPLY,sources()+[dict(paper_id='other')])['status']=='unavailable'


def test_new_audit_failure_does_not_drop_existing_source_or_method_audit(monkeypatch):
 from app.backend import method_qualifiers
 monkeypatch.setattr(method_qualifiers,'review_for_reply',lambda *a:(_ for _ in ()).throw(OSError('private/path')))
 r=audit_for_reply(REPLY,sources(),question=Q,scoped=True)
 assert r['status']=='resolved' and 'method_review' in r
 assert r['qualifier_review']['status']=='unavailable' and 'private/path' not in str(r)


@pytest.mark.parametrize('phrase',[
 '无独立价值函数','没有独立的价值函数','不使用单独价值函数','无额外的价值函数',
 'without a separate value function','does not use an independent value function','no additional value function',
])
def test_component_independence_wording_does_not_hide_actual_learned_source_hint(phrase):
 text='😀GRPO '+phrase+' [4]。';ss=sources();r=review(text,ss)
 assert r['attention']==1 and r['entries'][0]['kind']=='learned_value'
 e=r['entries'][0];assert e['claim']==phrase and text[slice(*e['span'])]==phrase
 assert e['source_checks'][0]['candidates'][0]['raw'].startswith('Without a learned')
 assert bound_entries(r,text,ss)==r['entries'] and e['meaning_verified'] is False


@pytest.mark.parametrize('text',[
 'GRPO没有独立学习价值函数 [4]。',
 'GRPO没有独立的学得价值函数 [4]。',
 '这不意味着GRPO无独立价值函数 [4]。',
 '不能断言GRPO无独立价值函数 [4]。',
 'GRPO无独立价值函数？',
 '`GRPO无独立价值函数 [4]。`',
 'GRPO无独立价值函数 [5]。',
])
def test_independence_wording_retains_kept_qualification_negation_and_source_guards(text):
 assert review(text,sources())['entries']==[]


def test_independence_source_alone_does_not_invent_learned_qualification():
 ss=sources('Without an independent value function, GRPO cannot identify earlier credit.')
 assert review('GRPO无独立价值函数 [4]。',ss)['entries']==[]


@pytest.mark.parametrize('phrase',['无梯度','没有梯度','无任何梯度','没有任何梯度','无梯度信号','没有任何梯度信号'])
def test_absence_wording_keeps_same_sentence_task_scope_candidate(phrase):
 text='😀若回报相同，'+phrase+' [4]。';ss=sources();r=review(text,ss)
 assert r['attention']==1 and r['entries'][0]['kind']=='task_gradient'
 e=r['entries'][0];assert e['claim']==phrase and text[slice(*e['span'])]==phrase
 assert e['source_checks'][0]['candidates'][0]['raw'].startswith('If R1 = R2')
 assert bound_entries(r,text,ss)==r['entries'] and e['meaning_verified'] is False


@pytest.mark.parametrize('text',[
 '若回报相同，没有任务梯度 [4]。','若回报相同，无任务梯度 [4]。',
 '没有证据说明无梯度 [4]。','无证据证明没有任何梯度 [4]。','没有证据能确认无梯度 [4]。',
 '并非无梯度 [4]。','这不意味着没有任何梯度 [4]。','无梯度 [4]？',
 '`无梯度 [4]`','无梯度。另一句 [4]。','无梯度 [5]。',
 '这是一种无梯度优化方法 [4]。','采用无梯度算法 [4]。','采用无梯度方法 [4]。','无梯度下降 [4]。',
 '使用无梯度信号估计 [4]。',
])
def test_absence_wording_retains_qualified_cautious_code_source_and_term_guards(text):
 assert review(text,sources())['entries']==[]


def test_absence_wording_needs_actual_qualified_original_and_does_not_recompute_old_report():
 text='无梯度 [4]。';ss=sources('The method has no gradient.')
 assert review(text,ss)['entries']==[]
 ss=sources();old=review('无任务梯度 [4]。',ss);old['reply_chars']=len(text)
 assert old['entries']==[] and bound_entries(old,text,ss)==[]
 msg=dict(role='assistant',content=text,sources=ss,citation_audit=dict(qualifier_review=old))
 assert '未触发' in '\n'.join(export._qualifier_lines(msg)) and msg['citation_audit']['qualifier_review']==old
 assert review(text,ss)['attention']==1 # 只有显式新计算才引入新词形提示


@pytest.mark.parametrize('phrase',[
 '不提供梯度','不提供任何梯度','不再提供梯度','不产生任何梯度信号','不贡献梯度',
 'does not provide any gradient','does not produce gradients','do not supply any gradients','provides no gradients',
])
def test_negative_provision_keeps_actual_task_scope_pending(phrase):
 text='回报相同时，该组'+phrase+' [4]。';ss=sources();r=review(text,ss)
 assert r['attention']==1 and r['entries'][0]['kind']=='task_gradient'
 hint=r['entries'][0];assert text[slice(*hint['span'])]==phrase
 assert bound_entries(r,text,ss)==r['entries']
 assert RAW[slice(*hint['source_checks'][0]['candidates'][0]['source_span'])]==hint['source_checks'][0]['candidates'][0]['raw']

@pytest.mark.parametrize('text',[
 '回报相同时不提供任务梯度 [4]。','The group does not provide any task gradient [4].',
 '不能断言该组不提供任何梯度 [4]。','这不意味着不提供任何梯度 [4]。',
 '该组不提供梯度下降算法 [4]。','该组不产生梯度估计 [4]。','This does not provide gradient descent [4].',
 '`不提供任何梯度 [4]`','[不提供任何梯度](https://example.org) [4]。',
 '该组不提供任何梯度。另一事实[4]。',
])
def test_negative_provision_preserves_qualified_cautious_literal_and_term_guards(text):
 assert not review(text,sources())['entries']
