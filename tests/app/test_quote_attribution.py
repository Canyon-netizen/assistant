"""原字出处而非编号存在；模型原答不改写，未知不判通过。"""
import asyncio
import json
import re
import pytest
from app.backend import citation_audit as audit, chat, session

QUOTE='The values represent the means and standard deviations.'
def source(n=1,text=QUOTE,**extras):
    return dict({'n':n,'paper_id':'example','snippet':text},**extras)
def report(text,sources):return audit.audit_for_reply(text,sources)['quote_attribution']

def test_locatable_number_does_not_prove_its_quote_origin():
    text='依据 [1] 和 [2] 均显示："'+QUOTE+'"'
    value=audit.audit_for_reply(text,[source(),source(2,'Numbers: 42.3 and 37.2.')])
    assert value['status']=='resolved'
    q=value['quote_attribution']['entries'][0]
    assert q['cited_numbers']==[1,2]
    assert [x['state'] for x in q['checks']]==['located','not_located']
    assert value['quote_attribution']['attention']==1
    assert text[slice(*q['span'])]==QUOTE

def test_missing_number_retains_matching_source_without_reassigning_reply():
    value=report('原文："'+QUOTE+'"',[source(7)])
    q=value['entries'][0]
    assert q['state']=='uncited' and q['cited_numbers']==[]
    assert q['matches'][0]['n']==7
    assert '未代填编号' in q['reason']

@pytest.mark.parametrize('prefix,suffix',[('依据 [4]："','"'),('原文：“','” [4]'),('原文：「','」 [4]'),('> ',' [4]'),('依据 [4]：`"','"`')])
def test_quote_styles_and_raw_span_are_preserved(prefix,suffix):
    text=prefix+QUOTE+suffix
    value=report(text,[source(4)])
    assert value['attention']==0 and value['entries'][0]['checks'][0]['state']=='located'
    hit=value['entries'][0]['matches'][0]
    assert QUOTE==source()['snippet'][slice(*hit['source_span'])]

def test_only_whitespace_is_folded_and_source_offsets_trace_original():
    raw='Intro. The\nvalues represent   the means and standard deviations. End.'
    hit=report('[1] "'+QUOTE+'"',[source(text=raw)])['entries'][0]['matches'][0]
    assert raw[slice(*hit['source_span'])]==hit['raw_excerpt']
    assert ' '.join(hit['raw_excerpt'].split())==QUOTE
    assert report('[1] "'+QUOTE.lower()+'"',[source()])['attention']==1

def test_machine_transcription_does_not_become_verbatim_source():
    machine='Experimental group C5 = 42.93'
    pdf=dict(page=18,table=4,caption='Retrieval performance on three benchmarks.',text=machine)
    q=report('[1] "'+machine+'"',[source(text='42.93',pdf_tables=[pdf])])
    assert q['entries'][0]['checks'][0]['state']=='machine_only'
    assert q['pdf_page_reference_missing'] and q['pdf_pages'][0]['page']==18
    cap=report('[1] PDF 第18页："'+pdf['caption']+'"',[source(text='42.93',pdf_tables=[pdf])])
    assert cap['entries'][0]['checks'][0]['state']=='located'
    assert cap['entries'][0]['matches'][0]['origin']=='pdf_caption'
    assert not cap['pdf_page_reference_missing']

@pytest.mark.parametrize('rows',[[source(),source()],[source(paper_id='')],[]])
def test_ambiguous_or_missing_source_never_gains_certification(rows):
    value=report('[1] "'+QUOTE+'"',rows)
    assert value['attention']==1 and value['entries'][0]['checks'][0]['state']=='unknown'

@pytest.mark.parametrize('text',['```text\n[1] "'+QUOTE+'"\n```','["'+QUOTE+'"](https://example.test)',r'\"'+QUOTE+r'\"'])
def test_code_links_and_escaped_quote_are_not_audited(text):
    assert report(text,[source()])['entries']==[]

def test_short_or_elliptical_quotes_have_explicit_unchecked_coverage():
    assert report('[1] "All"',[source()])['short_quotes_omitted']==1
    q=report('[1] "The values... standard deviations."',[source()])
    assert q['entries'][0]['state']=='not_assessed' and q['coverage']=='partial'

def test_nearest_source_group_does_not_borrow_prior_unrelated_sentence():
    text='先看 [7]。依据 [2]："'+QUOTE+'"'
    q=report(text,[source(7),source(2,'Unrelated source.')])['entries'][0]
    assert q['cited_numbers']==[2] and q['checks'][0]['state']=='not_located'
    assert q['matches'][0]['n']==7

def test_quote_literal_number_is_not_used_as_source_marker():
    quote='The algorithm writes array [7] in the appendix.'
    q=report('"'+quote+'"',[source(7,quote)])['entries'][0]
    assert q['cited_numbers']==[]

def test_budgets_and_failures_leave_unknown_not_success(monkeypatch):
    from app.backend import quote_attribution as mod
    monkeypatch.setattr(mod,'MAX_SOURCE',8)
    q=report('[1] "'+QUOTE+'"',[source()])
    assert q['coverage']=='partial' and q['entries'][0]['checks'][0]['state']=='unknown'
    monkeypatch.setattr(mod,'audit_quotes',lambda *a:(_ for _ in ()).throw(OSError('private path')))
    value=audit.audit_for_reply('[1] "'+QUOTE+'"',[source()])
    assert value['status']=='resolved' and value['quote_attribution']['status']=='unavailable'
    assert 'private path' not in json.dumps(value)

def test_text_and_quote_count_caps_do_not_claim_complete_coverage(monkeypatch):
    from app.backend import quote_attribution as mod
    monkeypatch.setattr(mod,'MAX_QUOTES',1)
    value=report('[1] "'+QUOTE+'"\n[1] "'+QUOTE+'"',[source()])
    assert value['coverage']=='partial' and value['quotes_omitted']==1
    monkeypatch.setattr(mod,'MAX_TEXT',25)
    assert report('x'*30+'[1] "'+QUOTE+'"',[source()])['coverage']=='partial'

def test_stopped_reply_persists_same_quote_report(tmp_path):
    store=session.SessionStore(tmp_path/'sessions');sid=store.create()['id']
    text='依据 [1]："'+QUOTE+'"';sources=[source()]
    async def run():
        chat._save_stopped_reply(store,sid,[text],[],sources,'example',[])
        for _ in range(100):
            await asyncio.sleep(.01)
            m=store.load(sid)['messages']
            if m:return m[-1]
        raise AssertionError('stopped save did not finish')
    message=asyncio.run(run())
    assert message['content']==text and message['generation_status']=='stopped'
    assert message['citation_audit']==audit.audit_for_reply(text,sources)
