"""真实编号组、历史协议与保存/导出绑定；不把定位当语义支持。"""
from copy import deepcopy
import pytest
from app.backend import citation_audit as audit, method_relation_evidence as relation
from app.backend import reading_status_evidence as status, export, session
from app.backend.reading_citations import markers

QUESTION='方法如何工作？actor update固定什么？请区分作者方法与经济现实验证。'
RAW='The critic and rollout policy stay fixed within each actor update.'
PLAN='Both external sources remain locked until model selection is complete.'
SOURCES=[dict(n=1,paper_id='fixture',chunk_id=10,method_roles=['procedure'],snippet=RAW),
         dict(n=6,paper_id='fixture',chunk_id=60,study_role='external_validation_scope',snippet=PLAN)]


@pytest.mark.parametrize('group',['[1,6]','[1，6]','[1、6]','[1 6]','[ 1, 6 ]','[1,1,6]','[1][6]'])
def test_group_positions_and_both_reading_cards_follow_actual_numbers(group,tmp_path):
    text='😀方法和验证计划 '+group+'。'
    before=deepcopy(SOURCES)
    report=audit.audit_for_reply(text,SOURCES,QUESTION,True)
    assert report['version']==2 and report['checked']==2 and report['resolved']==2
    for e in report['entries']:
        assert text[slice(*e['span'])]==e['marker']
    cards=[report['method_relation_evidence'],report['reading_status_evidence']]
    for card, module in zip(cards,[relation,status]):
        assert card['version']==2 and card['entries'] and not card['meaning_verified']
        assert all(e['source_cited'] for e in card['entries'])
        assert all(text[slice(*p)]==group or text[slice(*p)] in ('[1]','[6]')
                   for e in card['entries'] for p in e['citation_spans'])
        assert module.bound_report(card,text,SOURCES)==card
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id']
    store.append_message(sid,'assistant',text,sources=SOURCES,citation_audit=report)
    saved=session.SessionStore(store.dir).load(sid)
    assert saved['messages'][0]['citation_audit']==report and saved['messages'][0]['content']==text
    for render in (export.to_markdown,export.to_html):
        out=render(saved)
        assert '回答含该来源数字引用组编号' in out and '不证明语义支持' in out
        assert RAW in out and PLAN in out and '状态未知' not in out
    assert SOURCES==before


@pytest.mark.parametrize('text',[
    '`[1,6]`','`[1,6]','```text\n[1,6]\n```',
    '[1,6](https://example.org)','[1, [x](https://example.org) 6]','[1,6][ref]','[1,6][]',r'\[1,6]',
    '$[1,6]$',r'\([1,6]\)',r'\begin{matrix}[1,6]\end{matrix}',
])
def test_literal_link_and_math_numbers_are_not_citations(text):
    r=audit.audit_for_reply(text,SOURCES,QUESTION,True)
    assert r['checked']==0 and r['status']=='not_checked'
    assert all(not e['source_cited'] for key in ('method_relation_evidence','reading_status_evidence') for e in r[key]['entries'])


@pytest.mark.parametrize('group',['[0,1]','[1-6]','[1,2,3,4,5,6,7,8,9]','[1,x]','[+1,6]','[1,1000000000]','['+' '*140+'1,6]'])
def test_invalid_groups_are_unknown_without_partial_expansion(group):
    r=audit.audit_for_reply('方法 '+group,SOURCES,QUESTION,True)
    assert r['status']=='unresolved' and r['resolved']==0 and r['checked']==1
    assert r['entries'][0]['n'] is None
    assert all(not e['source_cited'] for key in ('method_relation_evidence','reading_status_evidence') for e in r[key]['entries'])


def test_number_binding_counts_and_partial_missing_source_do_not_become_all_resolved():
    r=audit.audit_reply('[1,6] [1,7]',SOURCES)
    assert (r['checked'],r['resolved'],r['unresolved'])==(4,3,1)
    assert r['entries'][-1]['n']==7 and r['status']=='unresolved'
    r=audit.audit_reply('[1,6]',SOURCES+[deepcopy(SOURCES[1])])
    assert r['resolved']==1 and '重复' in r['entries'][-1]['reason']


def test_binding_budget_is_explicit(monkeypatch):
    monkeypatch.setattr(audit,'MAX_MARKERS',1)
    r=audit.audit_reply('[1,6]',SOURCES)
    assert r['checked']==1 and r['coverage']=='partial' and r['status']=='partial'


def legacy_relation(text):
    # 固定旧格式，独立于新的_build；合法编号组在v1原本不算独立角标。
    return dict(version=1,status='candidates',coverage='bounded',wanted=['fixed_scope'],reply_chars=len(text),
        entries=[dict(n=1,raw=RAW,source_span=[0,len(RAW)],source_identity=dict(paper_id='fixture',chunk_id=10),
                      citation_spans=[],source_cited=False,meaning_verified=False,kinds=['fixed_scope'])],
        meaning_verified=False,scope='仅展示本轮所问方法关系的原字候选与独立数字角标定位；未核实对象对应、否定范围或回答完整性。')


def legacy_status(text):
    return dict(version=1,status='candidates',coverage='bounded',reply_chars=len(text),
        entries=[dict(kind='locked_wording',n=6,raw=PLAN,source_span=[0,len(PLAN)],
                      source_identity=dict(paper_id='fixture',chunk_id=60,study_role='external_validation_scope'),
                      citation_spans=[],source_cited=False,meaning_verified=False)],uncited_sources=[6],meaning_verified=False,
        scope='只展示本轮状态原句候选及独立数字角标定位；未核实验证对象、完成状态或回答语义覆盖，不据此判断整篇没有验证。')


@pytest.mark.parametrize('module,fixture,key',[(relation,legacy_relation,'method_relation_evidence'),(status,legacy_status,'reading_status_evidence')])
def test_saved_v1_retains_independent_marker_meaning_and_is_not_recomputed(module,fixture,key):
    text='😀方法 [1,6]。';old=fixture(text);before=deepcopy(old)
    assert module.bound_report(old,text,SOURCES)==old
    out=export.to_markdown(dict(messages=[dict(role='assistant',content=text,sources=SOURCES,citation_audit={key:old})]))
    assert '未检测到该来源独立数字角标' in out and '状态未知' not in out and old==before
    old['version']=2
    assert module.bound_report(old,text,SOURCES) is None


@pytest.mark.parametrize('module,fixture',[(relation,legacy_relation),(status,legacy_status)])
@pytest.mark.parametrize('version',[True,0,3,'2'])
def test_unknown_or_non_integer_version_is_not_bound(module,fixture,version):
    record=fixture('[1,6]');record['version']=version
    assert module.bound_report(record,'[1,6]',SOURCES) is None


@pytest.mark.parametrize('key,module',[('method_relation_evidence',relation),('reading_status_evidence',status)])
@pytest.mark.parametrize('field,value',[('citation_spans',[[0,5]]),('source_cited',False),('raw','changed')])
def test_v2_drift_is_unknown_at_export(key,module,field,value):
    ss=deepcopy(SOURCES);text='😀原文 [1,6]。'
    card=audit.audit_for_reply(text,ss,QUESTION,True)[key]
    card['entries'][0][field]=value
    assert module.bound_report(card,text,ss) is None
    msg=dict(role='assistant',content=text,sources=ss,citation_audit={key:card})
    assert '状态未知' in export.to_markdown(dict(messages=[msg]))


@pytest.mark.parametrize('key,module',[('method_relation_evidence',relation),('reading_status_evidence',status)])
def test_v2_source_identity_drift_is_not_exported_as_bound(key,module):
    ss=deepcopy(SOURCES);text='😀原文 [1,6]。'
    card=audit.audit_for_reply(text,ss,QUESTION,True)[key]
    n=card['entries'][0]['n'];next(s for s in ss if s['n']==n)['chunk_id']+=1
    assert module.bound_report(card,text,ss) is None


def test_adjacent_numeric_groups_are_not_reference_links_and_emoji_offsets_survive():
    text='😀x [1,6][6,1] and [1,6][ref]'
    got=markers(text)
    assert [m['numbers'] for m in got]==[[1,6],[6,1]]
    assert all(text[slice(*m['span'])]==m['raw'] for m in got)


@pytest.mark.parametrize('text,expected',[
 ('[1][6,1]',[[1],[6,1]]),('[1,6][1]',[[1,6],[1]]),
 ('[1][6,1][ref]',[[1]]),('[1,6][1][ref]',[[1,6]]),
])
def test_mixed_adjacent_groups_and_reference_links_do_not_erase_real_markers(text,expected):
    assert [m['numbers'] for m in markers(text)]==expected


@pytest.mark.parametrize('report',[None,[],False,'bad',{}])
def test_malformed_history_returns_unknown_instead_of_breaking_export(report):
    assert status.bound_report(report,'[1,6]',SOURCES) is None
    assert relation.bound_report(report,'[1,6]',SOURCES) is None


@pytest.mark.parametrize('version',[True,3,'2'])
def test_locator_rejects_non_protocol_version(version):
    with pytest.raises(ValueError):markers('[1,6]',version=version)


def test_legacy_locator_retains_erased_mixed_reference_marker_semantics():
    assert markers('[1][6,1]',version=1)==[]


@pytest.mark.parametrize('group',['[1, `x` 6]','[1, $x$ 6]',r'[1, \(x\) 6]'])
def test_partial_literal_mask_cannot_create_a_valid_group_or_change_raw_marker(group):
    text='😀原文 '+group+'。'
    report=audit.audit_for_reply(text,SOURCES,QUESTION,True)
    assert report['resolved']==0 and report['status']=='unresolved'
    assert all(text[slice(*e['span'])]==e['marker'] for e in report['entries'])
    assert all(not e['source_cited'] for key in ('method_relation_evidence','reading_status_evidence') for e in report[key]['entries'])
