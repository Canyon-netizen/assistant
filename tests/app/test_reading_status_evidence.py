"""状态原句和引用绑定；测试不认证科学完成状态。"""
import copy
import pytest
from app.backend import reading_status_evidence as status,session,export
from app.backend.citation_audit import audit_for_reply

Q='方法如何工作？请区分作者方法与经济现实验证。'
TEXT='😀作者的方法 [1]；外部验证属于计划 [6]。'
SOURCES=[dict(n=1,paper_id='fixture',chunk_id=1,snippet='Method details.'),
 dict(n=5,paper_id='fixture',chunk_id=5,study_role='validation_scope',snippet='Previously recorded simulator checks retain their measured values. Tables for policy-learning runs use TBD cells until artifacts are inserted; these cells are not numerical claims.'),
 dict(n=6,paper_id='fixture',chunk_id=6,study_role='external_validation_scope',snippet='The planned metrics are action direction and response timing, not historical agreement. Both external sources remain locked until model selection is complete.')]


def test_exact_status_sentences_and_reference_gap_survive_save_history_export(tmp_path):
 a=audit_for_reply(TEXT,SOURCES,Q,True);r=a['reading_status_evidence'];assert r['status']=='candidates' and r['uncited_sources']==[5] and len(r['entries'])==4
 assert r['entries'][1]['raw']=='Tables for policy-learning runs use TBD cells until artifacts are inserted; these cells are not numerical claims.'
 assert r['entries'][3]['raw']=='Both external sources remain locked until model selection is complete.'
 assert all(e['meaning_verified'] is False and e['raw']==SOURCES[1 if e['n']==5 else 2]['snippet'][slice(*e['source_span'])] for e in r['entries'])
 assert status.bound_report(r,TEXT,SOURCES)==r
 store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id'];store.append_message(sid,'assistant',TEXT,sources=SOURCES,citation_audit=a)
 saved=session.SessionStore(store.dir).load(sid);assert saved['messages'][0]['citation_audit']['reading_status_evidence']==r
 for fn in (export.to_markdown,export.to_html):
  result=fn(saved);assert 'not numerical claims' in result and 'remain locked' in result and '不证明内容已遗漏' in result
 assert saved['messages'][0]['content']==TEXT


@pytest.mark.parametrize('query,scoped',[(Q,False),('解释GRPO方法',True),('请写系统提示词：方法与现实验证',True),('推荐更多文献验证这个方法',True)])
def test_unrequested_scope_does_not_add_report(query,scoped):
 assert status.review_for_reply(TEXT,SOURCES,query,scoped) is None


@pytest.mark.parametrize('change',[
 lambda ss:ss.append(copy.deepcopy(ss[1])),lambda ss:ss[1].update(paper_id='other'),lambda ss:ss[1].update(n=True),
])
def test_identity_ambiguity_is_unknown(change):
 ss=copy.deepcopy(SOURCES);change(ss);r=status.review_for_reply(TEXT,ss,Q,True);assert r['status']=='unavailable' and not r['entries']


@pytest.mark.parametrize('change',[
 lambda r:r['entries'][0].update(raw='forged'),lambda r:r['entries'][0]['source_identity'].update(chunk_id=99),
 lambda r:r['entries'][0].update(source_cited=True),lambda r:r.update(uncited_sources=[]),
])
def test_report_drift_never_exports_an_asserted_status(change):
 r=status.review_for_reply(TEXT,SOURCES,Q,True);change(r);assert status.bound_report(r,TEXT,SOURCES) is None
 m=dict(role='assistant',content=TEXT,sources=SOURCES,citation_audit=dict(reading_status_evidence=r))
 assert '状态未知' in export.to_markdown(dict(messages=[m]))


def test_code_notes_references_and_unfinished_sentence_do_not_supply_status():
 for raw,extra in [('`The planned metrics are measured values.`',{}),('The planned metrics are reported',{}),('The planned metrics are reported.',dict(evidence_origin='summary_or_note')),('The planned metrics are reported.',dict(section='References'))]:
  ss=copy.deepcopy(SOURCES);ss[1]['snippet']='';ss[2].update(snippet=raw,**extra)
  assert not status.review_for_reply(TEXT,ss,Q,True)['entries']


def test_limit_and_independent_markers_are_explicit():
 ss=copy.deepcopy(SOURCES);ss[1]['snippet']='x'*4001
 assert status.review_for_reply(TEXT,ss,Q,True)['coverage']=='partial'
 text='`[5]`、[5](https://example.com)、[6]'
 r=status.review_for_reply(text,SOURCES,Q,True);assert r['uncited_sources']==[5]
 assert status.review_for_reply('x'*64001,SOURCES,Q,True)['status']=='unavailable'
