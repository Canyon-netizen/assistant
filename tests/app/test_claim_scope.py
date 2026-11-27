"""限定字面候选不能被模型支持建议清除；核查范围不借用未提供原文。"""
from copy import deepcopy
import pytest
from app.backend.claim_scope import apply_qualifier_scope, bound_scope_entries
from app.backend.claim_review import prepare

RAW='Without a learned value function, GRPO supplies no task gradient when returns coincide.'
TEXT='GRPO无价值函数，回报相同时梯度为零 [4]。'

def source(n=4, **extra):
    return dict(n=n,paper_id='fixture',chunk_id=40,snippet=RAW,**extra)

def entry(text=TEXT,verdict='supported',citations=None):
    return dict(id=1,text=text,span=[0,len(text)],citations=[4] if citations is None else citations,
                verdict=verdict,reason='原始建议',parts=[dict(text=text,verdict=verdict,reason='原始分项',evidence=['e1'])],
                evidence=[dict(n=4,quote=RAW,evidence_id='e1')])

def test_supported_scope_pending_preserves_original_parts_and_sources():
    e=entry(); before=deepcopy(e);sources={4:source()};old=deepcopy(sources)
    assert apply_qualifier_scope([e],sources,scoped=True)==(1,1)
    assert e['verdict']=='unknown' and e['model_verdict']=='supported'
    assert e['parts']==before['parts'] and e['evidence']==before['evidence']
    assert sources==old and e['text']==before['text'] and e['span']==before['span']
    hints=bound_scope_entries(e,list(sources.values()))
    assert {h['kind'] for h in hints}=={'learned_value','task_gradient'}
    assert all(h['meaning_verified'] is False for h in hints)

@pytest.mark.parametrize('verdict',['insufficient','contradicted'])
def test_negative_advice_remains_negative_with_pending_scope(verdict):
    e=entry(verdict=verdict)
    assert apply_qualifier_scope([e],{4:source()},scoped=True)==(1,0)
    assert e['verdict']==verdict and e['scope_review']['previous_verdict']==verdict
    assert 'model_verdict' not in e

@pytest.mark.parametrize('text',[
    'GRPO没有学得价值函数，回报相同时任务梯度为零 [4]。',
    '不能断言GRPO无价值函数 [4]。',
    'GRPO并非无价值函数 [4]。',
    '`GRPO无价值函数 [4]`',
    'GRPO无价值函数。另一句 [4]。',
])
def test_kept_qualifiers_negation_code_and_other_sentence_do_not_trigger(text):
    e=entry(text);old=deepcopy(e)
    assert apply_qualifier_scope([e],{4:source()},scoped=True)==(0,0) and e==old

@pytest.mark.parametrize('scoped',[False,None,1,'true'])
def test_only_explicit_single_paper_scope(scoped):
    e=entry();old=deepcopy(e)
    assert apply_qualifier_scope([e],{4:source()},scoped=scoped)==(0,0) and e==old

@pytest.mark.parametrize('rows',[
    {5:source(5)},
    {4:source(evidence_origin='summary_or_note')},
    {4:source(section='References')},
    {4:source(title=RAW)},
    {4:dict(n=4,paper_id='fixture',chunk_id=40,snippet='There is no matching literal qualifier.'),5:source(5)},
    {4:source(),5:dict(n=5,paper_id='other',chunk_id=50,snippet=RAW)},
])
def test_missing_note_reference_title_uncited_or_multiple_papers_do_not_supply_scope(rows):
    # 多篇分支必须确实同句引用两个编号，否则另一篇本来不在核查输入中。
    e=entry(TEXT.replace('[4]','[4,5]'),citations=[4,5]) if len(rows)==2 and rows[4]['snippet']==RAW else entry()
    old=deepcopy(e)
    assert apply_qualifier_scope([e],rows,scoped=True)==(0,0) and e==old

def test_source_beyond_actual_sent_budget_is_not_used():
    s=source();s['snippet']='Neutral content. '*260+RAW
    claims,sent,coverage=prepare(dict(content=TEXT,sources=[s]))
    assert coverage['snippets_limited'] and len(sent[4]['snippet'])==4000
    e=entry()
    assert apply_qualifier_scope([e],sent,scoped=True)==(0,0)
    assert apply_qualifier_scope([entry()],{4:s},scoped=True)==(1,1) # 差异确实在未发送尾部

@pytest.mark.parametrize('change',[
    lambda e,s:e.update(text='变更后的原句'),
    lambda e,s:s[0].update(chunk_id=41),
    lambda e,s:s[0].update(snippet=' changed'),
    lambda e,s:e['scope_review'].update(meaning_verified=True),
])
def test_history_rebinding_rejects_drift_without_recomputation(change):
    e=entry();sources={4:source()};apply_qualifier_scope([e],sources,scoped=True)
    saved=list(sources.values());change(e,saved)
    assert bound_scope_entries(e,saved) is None

def test_hint_and_quote_budget_retains_rebinding_and_marks_partial():
    text='；'.join(['无价值函数']*12)+' [4]。'
    e=entry(text);sources={4:source(),5:source(5)}
    assert apply_qualifier_scope([e],sources,scoped=True)==(1,1)
    r=e['scope_review']['qualifier_report'];assert len(r['entries'])==8 and r['coverage']=='partial'
    assert all(sum(len(c['candidates']) for c in h['source_checks'])<=2 for h in r['entries'])
    assert bound_scope_entries(e,list(sources.values()))==r['entries']

def test_invalid_or_unknown_model_output_never_becomes_scope_success():
    for verdict in ['unknown','non_claim']:
        e=entry(verdict=verdict);old=deepcopy(e)
        assert apply_qualifier_scope([e],{4:source()},scoped=True)==(0,0) and e==old


@pytest.mark.parametrize('phrase',['不提供任何梯度','不产生任何梯度信号','does not provide any gradient'])
def test_negative_provision_supported_advice_cannot_clear_task_scope(phrase):
 text='回报相同时，该组'+phrase+' [4]。';e=entry(text);original=deepcopy(e)
 assert apply_qualifier_scope([e],{4:source()},scoped=True)==(1,1)
 assert e['verdict']=='unknown' and e['model_verdict']=='supported' and e['parts']==original['parts']
 assert e['evidence']==original['evidence'] and e['text']==text
 assert bound_scope_entries(e,[source()])[0]['kind']=='task_gradient'
