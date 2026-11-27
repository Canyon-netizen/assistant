"""可行性字词回看与保存字数；不把字面候选当语义验证。"""
import copy
import pytest
from app.backend.method_claim_review import review_for_reply as review
Q='方法如何从目标到采样，固定条件是什么？控制在600字以内。'
def sources(raw='We estimate the expectation with candidate samples.',n=1):
 return [dict(n=n,paper_id='p',method_roles=['procedure'],snippet=raw)]


def test_absolute_sampling_claim_records_original_span_grouped_labels_without_certifying_support():
 data=sources()+sources('We construct the next target weights.',3);before=copy.deepcopy(data)
 text='😀Actor使用SNIS，因为q*不可采样[1,3]。'
 out=review(text,data,Q,True);e=out['entries'][0]
 assert text[e['span'][0]:e['span'][1]]==e['claim']=='不可采样'
 assert e['cited_numbers']==[1,3] and all(c['state']=='not_located' for c in e['source_checks'])
 assert out['status']=='needs_review' and out['attention']==1 and data==before
 assert '不代表论文没有' in out['scope']


@pytest.mark.parametrize('text',['不能断言q*无法直接采样[1]。','片段不足以说明q*不可采样[1]。','q*不可采样尚未证实[1]。','q*无法直接采样？','```text\nq*不可采样[1]\n```','`q*不可采样`','[无法直接采样](https://example.org)'])
def test_question_qualified_and_code_or_link_mentions_not_counted_as_claim(text):
 out=review(text,sources(),Q,True);assert out['entries']==[] and out['status']=='not_checked'


@pytest.mark.parametrize('text,raw,topic',[('It cannot be directly sampled [1].','This target cannot be directly sampled.','sampling'),('无法直接求解[1]。','该条件下无法直接求解。','solving'),('cannot compute [1].','It cannot compute this value.','computing')])
def test_matching_source_words_still_require_object_condition_and_support_review(text,raw,topic):
 out=review(text,sources(raw),Q,True);e=out['entries'][0];c=e['source_checks'][0]
 assert e['topic']==topic and c['state']=='literal_candidate' and e['state']=='needs_review'
 for m in c['candidates']:assert raw[m['source_span'][0]:m['source_span'][1]]==m['raw']
 assert out['status']=='needs_review'


@pytest.mark.parametrize('data',[sources()+sources('Other text.'),sources(n=2),sources(''),sources('x'*6001)])
def test_ambiguous_missing_unreadable_or_clipped_source_is_unknown(data):
 out=review('q*不可采样[1]。',data,Q,True);assert out['entries'][0]['source_checks'][0]['state']=='unknown'


def test_saved_unicode_count_and_current_limit_do_not_claim_completion_or_rewrite():
 text='😀'*601;out=review(text,sources(),Q,True)
 assert out['length']['saved_characters']==601 and out['length']['requested_max']==600
 assert out['length']['state']=='over_limit' and out['status']=='needs_review'
 assert out['length']['generation_completeness_verified'] is False
 assert review('方法过程[1]',sources(),Q,True)['length']['state']=='within_saved_limit'
 assert review(text,sources(),'方法如何工作？旧引语“100字以内”，本次不限篇幅。',True)['length']['state']=='not_requested'


@pytest.mark.parametrize('q,data,scope',[(Q,sources(),False),('结果是多少？',sources(),True),(Q,[],True),(Q,[dict(paper_id='p',snippet='method_roles procedure')],True)])
def test_no_scope_or_method_question_candidate_does_not_infer_applicability(q,data,scope):
 assert review('不可采样[1]',data,q,scope) is None


def test_wrong_identity_bad_text_and_exception_keep_unknown(monkeypatch):
 from app.backend import method_claim_review
 assert review('不可采样',sources()+[dict(paper_id='other')],Q,True)['status']=='unavailable'
 assert review(None,sources(),Q,True)['status']=='unavailable'
 monkeypatch.setattr(method_claim_review,'review',lambda *a:(_ for _ in ()).throw(OSError('private/path')))
 out=method_claim_review.review_for_reply('原答',sources(),Q,True);assert out['status']=='unavailable' and 'private/path' not in str(out)


def test_entry_budget_keeps_original_positions_and_reports_partial():
 text='不可采样[1]。'*20;out=review(text,sources(),Q,True)
 assert len(out['entries'])==16 and out['omitted']==4 and out['coverage']=='partial'
 assert all(text[e['span'][0]:e['span'][1]]==e['claim'] for e in out['entries'])


def test_unrelated_english_suffix_is_not_an_operation_claim():
 assert review('cannot samplerates [1].',sources(),Q,True)['entries']==[]


@pytest.mark.parametrize('phrase',[
 '无法直接从 $q^*$ 采样','不能从q*直接采样','不可从 $q(a|s)$ 直接采样',
 r'无法从\(q^*\)采样',
])
def test_sampling_target_in_phrase_keeps_raw_span_and_same_sentence_sources(phrase):
 text='😀'+phrase+' [1,3]。';data=sources()+sources('Another candidate estimate.',3)
 r=review(text,data,Q,True);assert r['attention']==1
 e=r['entries'][0];assert e['claim']==phrase and text[slice(*e['span'])]==phrase
 assert e['topic']=='sampling' and e['cited_numbers']==[1,3]
 assert [c['state'] for c in e['source_checks']]==['not_located','not_located']
 assert e['state']=='needs_review' and '不认证对象对应' in r['scope']


@pytest.mark.parametrize('text',[
 '不能断言无法直接从 $q^*$ 采样 [1]。', '这不意味着无法直接从 $q^*$ 采样 [1]。',
 '这**不意味着**无法直接从 $q^*$ 采样 [1]。', '这不代表 **无法直接从 $q^*$ 采样 [1]。',
 '无法直接从 $q^*$ 采样？', '无法从$q$的描述证明采样不可行 [1]。',
 '无法从 $q 未闭合采样 [1]。', '无法从 $ $ 采样[1]。', r'无法从\( \)采样[1]。', '无法从q^{采样[1]。', '无法从 $q\n^*$ 采样 [1]。',
 '无法从'+('$'+'q'*129+'$')+'采样 [1]。',
 '`无法直接从 $q^*$ 采样 [1]`', '无法从 $`q`$ 采样 [1]。',
 '无法从 [`q`](https://example.org) 采样 [1]。',
])
def test_sampling_target_never_crosses_uncertainty_math_or_protected_regions(text):
 assert review(text,sources(),Q,True)['entries']==[]


def test_sampling_target_source_quote_stays_literal_without_object_or_support_certification():
 raw='😀无法直接从 $p^*$ 采样。';r=review('无法直接从 $q^*$ 采样 [1]。',sources(raw),Q,True)
 e=r['entries'][0];check=e['source_checks'][0];assert check['state']=='literal_candidate'
 quote=check['candidates'][0];assert raw[slice(*quote['source_span'])]==quote['raw']=='无法直接从 $p^*$ 采样'
 assert e['state']=='needs_review' and r['status']=='needs_review'


def test_code_inside_source_math_cannot_become_sampling_candidate():
 r=review('无法直接从 $q^*$ 采样 [1]。',sources('无法从 $`q`$ 采样。'),Q,True)
 assert r['entries'][0]['source_checks'][0]['state']=='not_located'



def test_protected_sampling_phrase_does_not_consume_omission_budget():
 text='不可采样 [1]。'*16+'无法从 $`q`$ 采样 [1]。'
 r=review(text,sources(),'方法如何采样？',True)
 assert len(r['entries'])==16 and r['omitted']==0 and r['coverage']=='bounded'


def test_closed_sampling_math_target_length_boundary():
 assert review('无法从$'+'q'*128+'$采样 [1]。',sources(),Q,True)['attention']==1
 assert review('无法从$'+'q'*129+'$采样 [1]。',sources(),Q,True)['attention']==0



def test_denied_consequence_does_not_hide_an_earlier_sampling_claim():
 text='无法直接从 $q^*$ 采样，但这不意味着 Actor 不训练 [1]。'
 r=review(text,sources(),Q,True)
 assert r['attention']==1 and r['entries'][0]['claim']=='无法直接从 $q^*$ 采样'


def message(text='😀无法直接从 $q^*$ 采样 [1]。', raw='The target cannot be directly sampled.'):
 data=sources(raw);data[0].update(chunk_id=12,url='https://example.org/paper')
 return dict(role='assistant',content=text,sources=data,citation_audit=dict(method_review=review(text,data,Q,True)))


def test_bound_export_keeps_original_claim_candidates_length_and_scope():
 from app.backend import export,method_claim_review as mod
 m=message();before=copy.deepcopy(m)
 assert mod.bound_report(m['citation_audit']['method_review'],m['content'],m['sources']) is not None
 for output in (export.to_markdown(dict(messages=[m])),export.to_html(dict(messages=[m]))):
  assert '方法断言回看（有限字面规则）' in output and '需核对的回复原字' in output
  assert 'cannot be directly sampled' in output and '保存文字' in output and '上限 600' in output
  assert '不证明答复完整或内容正确' in output and '具体对象与条件仍需核对' in output
 assert m==before


@pytest.mark.parametrize('change',[
 lambda m:m.update(content=m['content']+'后续更改'),
 lambda m:m['sources'][0].update(snippet=m['sources'][0]['snippet']+' altered'),
 lambda m:m['sources'][0].update(chunk_id=13),lambda m:m['sources'][0].update(paper_id='other'),
 lambda m:m['sources'][0].update(url='https://example.org/different'),
 lambda m:m['sources'][0].update(evidence_origin='summary_or_note'),
 lambda m:m['sources'].append(copy.deepcopy(m['sources'][0])),
 lambda m:m['citation_audit']['method_review'].pop('binding',None),
 lambda m:m['citation_audit']['method_review'].update(version=True),
 lambda m:m['citation_audit']['method_review']['entries'][0].update(claim='<img onerror=bad()>'),
 lambda m:m['citation_audit']['method_review']['entries'][0]['source_checks'][0].update(state='not_located'),
 lambda m:m['citation_audit']['method_review']['length'].update(requested_max=4000),
])
def test_changed_inputs_report_or_legacy_export_unknown_without_recalculation(change,monkeypatch):
 from app.backend import export,method_claim_review as mod
 m=message();change(m)
 monkeypatch.setattr(mod,'review',lambda *a:pytest.fail('导出不得重算历史'))
 for output in (export.to_markdown(dict(messages=[m])),export.to_html(dict(messages=[m]))):
  assert '方法断言回看（有限字面规则）' in output and '无法绑定，状态未知' in output
  assert '需核对的回复原字' not in output and '用户上限 600' not in output


def test_export_unknown_missing_source_budget_length_and_escaped_candidate():
 from app.backend import export
 m=message(raw='😀<img onerror=bad()> cannot be directly sampled.');text='😀无法直接从 $q^*$ 采样 [1,3]。'+'x'*601
 m['content']=text;m['citation_audit']['method_review']=review(text,m['sources'],Q,True)
 output=export.to_html(dict(messages=[m]));assert '超出所要求篇幅' in output
 assert '&lt;img onerror=bad()&gt;' in output and '<img onerror=bad()>' not in output
 assert '[3]' in output and '可读原文或编号不足' in output
 m=message(raw='x'*6001);out=export.to_markdown(dict(messages=[m]))
 assert '预算' in out and '未知' in out and '已核实' not in out


def test_empty_review_exports_finite_scope_without_asserting_completion():
 from app.backend import export
 m=message(text='方法说明 [1]。')
 out=export.to_markdown(dict(messages=[m]))
 assert '未触发这项有限规则' in out and '其它方法论断未核对' in out
 assert '字数不证明答复完整或内容正确' in out


@pytest.mark.parametrize('change',[
 lambda r:r.update(attention=True),lambda r:r.update(omitted=-1),
 lambda r:r['entries'][0].update(span=[True,6]),
 lambda r:r['entries'][0].update(cited_numbers=[True]),
 lambda r:r['entries'][0]['source_checks'][0].update(n=3),lambda r:r['entries'][0]['source_checks'][0].update(n=True),
 lambda r:r['entries'][0]['source_checks'][0]['candidates'][0].update(raw='other'),
 lambda r:r['entries'][0]['source_checks'][0].update(state='unknown'),
 lambda r:r['length'].update(generation_completeness_verified=True),
 lambda r:r['length'].update(saved_characters=True),lambda r:r['length'].update(requested_max=True),
])
def test_invalid_structure_is_unknown_even_with_consistent_checksum(change):
 from app.backend import method_claim_review as mod
 m=message();r=m['citation_audit']['method_review'];change(r)
 r['binding']=mod._binding(r,m['content'],m['sources'])
 assert mod.bound_report(r,m['content'],m['sources']) is None


def test_digest_budget_is_explicit_unknown_and_does_not_duplicate_original_text():
 from app.backend import method_claim_review as mod,export
 m=message();r=m['citation_audit']['method_review']
 assert set(r['binding'])=={'version','algorithm','reply','sources','report'}
 assert m['content'] not in str(r['binding']) and m['sources'][0]['snippet'] not in str(r['binding'])
 m=message(raw='x'*(mod._MAX_BIND_CHARS+1));r=m['citation_audit']['method_review']
 assert r['binding'] is None and r['coverage']=='partial'
 assert '无法绑定，状态未知' in export.to_html(dict(messages=[m]))
