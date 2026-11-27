"""故意错误的整句建议不能盖过逐项不足；不是实际模型质量成绩。"""
import json
import pytest
from agents import SourceClaimReviewer

QUOTE='We estimate the action expectation using candidate samples.'
TEXT='采用采样估计，因此目标不能采样 [1]。'
CLAIM=dict(id=1,text=TEXT,span=[0,len(TEXT)],citations=[1],reason='')
SOURCE={1:dict(n=1,paper_id='fixture',snippet=QUOTE)}

def part(text,verdict='supported',refs=None):
    return dict(text=text,verdict=verdict,reason='逐项受控建议',evidence=[1] if refs is None else refs)

def run(parts,verdict='supported',text=TEXT,quote=QUOTE,citations=None):
    class Model:
        def chat_full(self,**kw):
            payload=json.loads(kw['user'].split('输入：',1)[1]);assert payload['claims'][0]['text']==text
            return dict(text=json.dumps(dict(items=[dict(id=1,verdict=verdict,reason='故意受控整句建议',
                evidence=[dict(n=1,quote=quote)],parts=parts)]),ensure_ascii=False))
    claim=dict(CLAIM,text=text,citations=citations or [1])
    return SourceClaimReviewer().review([claim],SOURCE,Model()).entries[0]

def test_model_supported_whole_cannot_override_insufficient_feasibility_part():
    entry=run([part('采用采样估计，'),part('因此目标不能采样 [1]。','insufficient',[])])
    assert entry['verdict']=='insufficient' and entry['model_verdict']=='supported' and entry['warnings']
    assert entry['parts'][1]['verdict']=='insufficient' and entry['parts'][1]['evidence']==[]
    assert entry['text']==TEXT and entry['evidence'][0]['quote']==QUOTE

@pytest.mark.parametrize('parts',[None,[part('采用采样估计，')],[part(TEXT.replace('不能','可以'))],
    [part('采用采样估计，'),part('因此目标不能采样 [1]。','non_claim',[])],
    [part(TEXT,refs=[True])],[part(TEXT,refs=[2])]])
def test_bad_parts_do_not_adopt_old_or_partially_supported_whole(parts):
    assert run(parts)['verdict']=='unknown'

def test_part_specific_number_cannot_borrow_other_quote():
    # 整句两份引句均真实有12/99；本项绑定错引句仍降级。
    class Model:
        def chat_full(self,**kw):
            return dict(text=json.dumps(dict(items=[dict(id=1,verdict='supported',reason='故意错误',
                evidence=[dict(n=1,quote='First trial accuracy was 12%.'),dict(n=1,quote='Second trial accuracy was 99%.')],
                parts=[part('第一组99% [1]。',refs=[1])])]),ensure_ascii=False))
    source={1:dict(n=1,snippet='First trial accuracy was 12%. Second trial accuracy was 99%.')}
    entry=SourceClaimReviewer().review([dict(CLAIM,text='第一组99% [1]。')],source,Model()).entries[0]
    assert entry['verdict']=='insufficient' and entry['parts'][0]['number_check']['missing']
    assert entry['number_check']['state']=='values_found'  # 整句同值存在，仍不能借给错绑定分项。

def test_relabelled_whole_support_still_requires_every_declared_source():
    entry=run([part(TEXT)],verdict='insufficient',citations=[1,2])
    assert entry['verdict']=='unknown' and '所有引用' in entry['reason']


def test_wrong_supported_summary_without_quote_cannot_hide_all_insufficient_parts():
    class Model:
        def chat_full(self,**kw):
            return dict(text=json.dumps(dict(items=[dict(id=1,verdict='supported',reason='错误的整句结论',
                evidence=[],parts=[part(TEXT,'insufficient',[])])]),ensure_ascii=False))
    entry=SourceClaimReviewer().review([CLAIM],SOURCE,Model()).entries[0]
    assert entry['verdict']=='insufficient' and entry['model_verdict']=='supported' and entry['parts'][0]['evidence']==[]
