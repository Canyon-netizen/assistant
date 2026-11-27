"""目录保留原码点与确定跨度，编号不是语义认证。"""
import pytest
from core.evidence_catalog import build_catalog, resolve_catalog_item

@pytest.mark.parametrize('text',['ﬁ ∞ ≠ ∞\x00 原文\n'*130,'a'*1609,'same paragraph.\n'*100,'短文本','ab\n'*400])
def test_catalog_covers_all_original_chars_without_normalization(text):
    rows=build_catalog({7:dict(snippet=text),9:dict(snippet='UNSENT')},[7])
    assert ''.join(r['text'] for r in rows)==text
    assert all(r['n']==7 and 0<len(r['text'])<=800 for r in rows)
    for row in rows:
        a,b=row['span'];assert text[a:b]==row['text']
    assert len({r['evidence_id'] for r in rows})==len(rows)

@pytest.mark.parametrize('refs',[[7],['7'],['e999'],[True],['e1','e1'],None])
def test_source_numbers_duplicate_or_unknown_catalog_ids_rejected(refs):
    rows=build_catalog({7:dict(snippet='Actual original text.')},[7])
    item=dict(id=3,parts=[dict(text='原句',evidence=refs)])
    with pytest.raises(ValueError):resolve_catalog_item(item,rows,3)

def test_selection_maps_to_original_quote_and_part_index_without_model_copy():
    rows=build_catalog({7:dict(snippet='Original ﬁ math ∞.\x00')},[7]);item=dict(id=3,parts=[dict(text='前项',evidence=['e1']),dict(text='后项',evidence=[])])
    found=resolve_catalog_item(item,rows,3)
    assert found['evidence']==[dict(n=7,quote=rows[0]['text'],catalog_id='e1')]
    assert found['parts'][0]['evidence']==[1] and found['parts'][1]['evidence']==[]
    assert item['parts'][0]['evidence']==['e1']

@pytest.mark.parametrize('mutation',[dict(id=True),dict(id=4),dict(evidence=[])])
def test_wrong_claim_or_old_quote_protocol_rejected(mutation):
    rows=build_catalog({7:dict(snippet='Original evidence.')},[7]);item=dict(id=3,parts=[dict(text='原句',evidence=['e1'])]);item.update(mutation)
    with pytest.raises(ValueError):resolve_catalog_item(item,rows,3)
