"""固定目录跨度避免重复引句的歧义；不是模型语义证明。"""
import json
from agents import SourceClaimReviewer

TEXT='原文说明方法 [7]。'
CLAIM=dict(id=3,text=TEXT,span=[0,len(TEXT)],citations=[7],citation_spans=[[7,10]],reason='')


def invoke(text,ref='e1',truncated=False):
    calls=[]
    class Model:
        def chat_full(self,**kw):
            calls.append(kw)
            return dict(text=json.dumps(dict(items=[dict(id=3,verdict='supported',reason='受控建议',parts=[dict(text=TEXT,verdict='supported',reason='受控建议',evidence=[ref])])]),ensure_ascii=False),truncated=truncated)
    result=SourceClaimReviewer().review_single(CLAIM,{7:dict(snippet=text),9:dict(snippet='UNSENT')},Model())
    return result,calls


def test_repeat_original_text_is_disambiguated_by_sent_catalog_identity():
    raw='Repeated original evidence.\n'*100;result,calls=invoke(raw,'e2');entry=result.entries[0]
    assert entry['verdict']=='supported';ev=entry['evidence'][0];a,b=ev['quote_span']
    assert a>0 and raw[a:b]==ev['quote'] and raw.count(ev['quote'])>1
    assert ev['evidence_id']=='e2' and ev['quote_origin']=='catalog_selection'
    assert result.prompt_id=='claim_review.single'
    payload=json.loads(calls[0]['user'].split('输入：',1)[1]);assert {r['n'] for r in payload['evidence_catalog']}=={7}


def test_absent_catalog_id_never_uses_unsent_source():
    result,calls=invoke('Actual original evidence.','e9')
    assert result.model_reviewed==0 and result.entries[0]['verdict']=='unknown'
    assert 'UNSENT' not in calls[0]['user']


def test_truncated_native_output_is_not_repaired_or_adopted():
    result,calls=invoke('Actual original evidence.',truncated=True)
    assert result.entries[0]['verdict']=='unknown' and result.model_reviewed==0
    assert calls[0]['temperature']==0 and calls[0]['thinking'] is False and calls[0]['max_tokens']==4096


def test_unavailable_client_preserves_original_unknown_without_call():
    result=SourceClaimReviewer().review_single(CLAIM,{7:dict(snippet='Actual original evidence.')})
    assert result.entries[0]['text']==TEXT and result.entries[0]['verdict']=='unknown' and result.model_reviewed==0
