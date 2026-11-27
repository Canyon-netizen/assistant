"""原字完整覆盖与绑定，不拿受控模型建议认证科学。"""
import pytest
from core.claim_parts import validate_parts, aggregate_parts

TEXT='😀 采用采样估计，因此不能直接采样 [1]。'
PIECES=['😀 采用采样估计，','因此不能直接采样 [1]。']

def part(text,verdict='supported',refs=None):
    return dict(text=text,verdict=verdict,reason='受控建议',evidence=[1] if refs is None else refs)

def test_full_original_unicode_coverage_keeps_spans_and_unsupported_part():
    parts=validate_parts(TEXT,[part(PIECES[0]),part(PIECES[1],'insufficient',[])],1,TEXT)
    assert ''.join(p['text'] for p in parts)==TEXT
    for p in parts:
        a,b=p['span'];assert TEXT[a:b]==p['text']
    assert aggregate_parts(parts)=='insufficient'

@pytest.mark.parametrize('values',[None,[],[part(PIECES[0])],[part(PIECES[1]),part(PIECES[0])],
    [part(TEXT.replace('不能','可以'))],[part('')],[part(TEXT,refs=[True])],[part(TEXT,refs=[0])],
    [part(TEXT,refs=[2])],[part(TEXT,refs=[1,1])],[part(TEXT,refs=[])],[part(TEXT,'non_claim',[])],
    [part(TEXT,'passed')],[dict(part(TEXT),reason='')],[dict(part(TEXT),reason='x'*801)],
    [part('x')]*9])
def test_missing_reordered_rewritten_or_unbound_parts_never_cover_original(values):
    assert validate_parts(TEXT,values,1,TEXT) is None

@pytest.mark.parametrize('verdicts,expected',[
    (['supported','supported'],'supported'),(['supported','insufficient'],'insufficient'),
    (['insufficient','contradicted'],'contradicted'),(['non_claim'],'non_claim')])
def test_whole_verdict_is_derived_from_all_parts(verdicts,expected):
    assert aggregate_parts([dict(verdict=v) for v in verdicts])==expected


@pytest.mark.parametrize('fragment',['∞ ≠ ∞','∀','∑','≥','+','=','$','\x00','\u200b','😀'])
def test_symbol_or_invisible_fragment_cannot_be_relabelled_non_claim(fragment):
    text=fragment+' [1]。';masked=fragment+'    。'
    assert validate_parts(text,[part(text,'non_claim',[])],0,masked) is None


@pytest.mark.parametrize('fragment',['，','；','。','\n\t '])
def test_explicit_punctuation_and_bound_citation_remain_non_claim(fragment):
    text=fragment+' [1]。';masked=fragment+'    。'
    found=validate_parts(text,[part(text,'non_claim',[])],0,masked)
    assert found and found[0]['text']==text and found[0]['span']==[0,len(text)]
