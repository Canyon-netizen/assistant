import copy
import pytest
from core.claim_units import build_units,resolve_unit_item


def item(units):return dict(id=9,unit_reviews=[dict(part_id=u['part_id'],verdict='insufficient',reason='仅受控缺口',evidence=[]) for u in units])


def test_original_codepoints_full_coverage_and_raw_reconstruction():
 text='😀**标题**：动作，若条件成立，任务梯度为零 [4]。';units=build_units(text);before=copy.deepcopy(units)
 assert ''.join(u['text'] for u in units)==text and len(units)<=8
 for u in units:assert text[slice(*u['span'])]==u['text']
 converted=resolve_unit_item(item(units),units,9);assert ''.join(p['text'] for p in converted['parts'])==text and converted['verdict']=='insufficient' and units==before


@pytest.mark.parametrize('text',['`a,b;c`，之后。','$f(a,b)$，之后。','$$x,y$$，之后。','[1,3]，之后。','```python\nx,y\n```\n，之后。'])
def test_code_math_or_group_not_split_internally(text):
 units=build_units(text);assert units[0]['text'].endswith('，') and ''.join(u['text'] for u in units)==text


def test_budget_keeps_all_tail_without_silent_cut():
 text='条件，'*20;units=build_units(text);assert len(units)==8 and ''.join(u['text'] for u in units)==text
 with pytest.raises(ValueError):build_units('x'*2001)
 with pytest.raises(ValueError):build_units('')


@pytest.mark.parametrize('change',[
 lambda i:i.update(id=True),lambda i:i.update(id=1),lambda i:i.update(parts=[]),
 lambda i:i['unit_reviews'].pop(),lambda i:i['unit_reviews'].reverse(),
 lambda i:i['unit_reviews'][1].update(part_id='p1'),lambda i:i['unit_reviews'][0].update(text='模型改字'),
 lambda i:i['unit_reviews'][0].update(reason=''),lambda i:i['unit_reviews'][0].update(verdict='verified'),
])
def test_missing_duplicate_extra_reordered_or_text_rewrite_cannot_be_adopted(change):
 units=build_units('原字，不能删。');i=item(units);change(i)
 with pytest.raises(ValueError):resolve_unit_item(i,units,9)


def test_unclosed_literal_keeps_entire_tail_protected():
 text='```python\nx,y\n```，之后。';assert len(build_units(text))==1
