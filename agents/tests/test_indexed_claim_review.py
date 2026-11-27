import json
import pytest
from agents import SourceClaimReviewer
TEXT='😀**归因**：无价值函数，梯度为零 [4]。'
CLAIM=dict(id=9,text=TEXT,span=[0,len(TEXT)],citations=[4],citation_spans=[[len(TEXT)-4,len(TEXT)-1]],reason='')
SOURCES={4:dict(paper_id='p',snippet='Without a learned value function. There is no task gradient.'),5:dict(snippet='UNSENT')}


def run(change=lambda i:None):
 calls=[]
 class Model:
  def chat_full(self,**kw):
   calls.append(kw);p=json.loads(kw['user'].split('输入：',1)[1]);assert {e['n'] for e in p['evidence_catalog']}=={4} and 'UNSENT' not in kw['user']
   i=dict(id=9,unit_reviews=[dict(part_id=u['part_id'],verdict='insufficient',reason='范围词仍需人工核对',evidence=['e1']) for u in p['claim_units']]);change(i)
   return dict(text=json.dumps(dict(items=[i]),ensure_ascii=False))
 return SourceClaimReviewer().review_single_indexed(CLAIM,SOURCES,Model()),calls


def test_full_original_rebuilt_only_from_unit_ids_and_old_guards_still_validate():
 result,calls=run();assert result.prompt_id=='claim_review.single_indexed' and result.model_reviewed==1
 e=result.entries[0];assert e['verdict']=='insufficient' and ''.join(p['text'] for p in e['parts'])==TEXT
 for p in e['parts']:assert TEXT[slice(*p['span'])]==p['text']
 assert len(calls)==1 and calls[0]['temperature']==0 and calls[0]['thinking'] is False


@pytest.mark.parametrize('change',[
 lambda i:i['unit_reviews'].pop(),lambda i:i['unit_reviews'].reverse(),
 lambda i:i['unit_reviews'][0].update(evidence=['e99']),lambda i:i['unit_reviews'][0].update(evidence=[4]),
 lambda i:i['unit_reviews'][0].update(verdict='non_claim'),
 lambda i:i['unit_reviews'][0].update(verdict='supported',evidence=[]),
])
def test_omission_bad_refs_and_skipping_word_title_keep_unknown(change):
 result,calls=run(change);assert len(calls)==1 and result.model_reviewed==0 and result.entries[0]['verdict']=='unknown'


def test_unavailable_or_overlong_never_calls_model():
 assert SourceClaimReviewer().review_single_indexed(CLAIM,SOURCES).model_reviewed==0
 class Never:
  def chat_full(self,**kw):raise AssertionError('must not call')
 assert SourceClaimReviewer().review_single_indexed(dict(CLAIM,text='x'*2001),SOURCES,Never()).model_reviewed==0
