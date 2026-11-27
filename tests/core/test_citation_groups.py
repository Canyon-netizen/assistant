"""有界来源组、原字位置与仅绑定副本遮罩，不凭格式认证用途。"""
import pytest
from core.citation_groups import numeric_markers,mask_bound_groups

@pytest.mark.parametrize('raw,numbers',[('[1,3]',[1,3]),('[1，3]',[1,3]),('[1、3]',[1,3]),('[1 3]',[1,3]),('[ 1, 3 ]',[1,3]),('[1,1]',[1]),('[7]',[7])])
def test_valid_group_preserves_original_codepoint_span(raw,numbers):
 text='😀 '+raw+' tail';m=numeric_markers(text);assert len(m)==1
 assert m[0]['numbers']==numbers and m[0]['raw']==raw and m[0]['reason']==''
 a,b=m[0]['span'];assert a==2 and text[a:b]==raw

@pytest.mark.parametrize('raw',['[1,,3]','[1,]','[1-3]','[1–3]','[0,1]','[-1]','[1000000000]','[1,2,3,4,5,6,7,8,9]','['+'9'*129+']'])
def test_invalid_groups_are_unknown_never_partially_expanded(raw):
 markers=numeric_markers(raw)
 assert not markers or all(m['reason'] and m['numbers']==[] for m in markers)

def test_reference_labels_are_not_numeric_and_unknown_does_not_overwrite_valid_marker():
 markers=numeric_markers('[ref] [1,3] [1-3]')
 assert len(markers)==2 and markers[0]['numbers']==[1,3] and markers[1]['reason']

def test_number_copy_masks_only_bound_source_groups_without_moving_real_values():
 text='😀 99.9% [1,3]，数组[4,5]和区间[0,1]。'
 masked=mask_bound_groups(text,[1,3],[m['span'] for m in numeric_markers(text)]);assert len(masked)==len(text)
 assert '[1,3]' not in masked and '[4,5]' in masked and '[0,1]' in masked
 assert masked.index('99.9%')==text.index('99.9%')
 assert mask_bound_groups('[1,3]',[1],[[0,5]])=='[1,3]'
 assert mask_bound_groups('[1,1]',[1],[[0,5]])==' '*5


@pytest.mark.parametrize('text',['[1,3](https://example.org)','[结果 [1,3] 项](https://example.org)'])
def test_link_labels_are_not_grouped_citations(text):
 assert numeric_markers(text)==[]
 assert mask_bound_groups(text,[1,3],[m['span'] for m in numeric_markers(text)])==text


def test_missing_or_bad_binding_never_masks_groups():
 assert mask_bound_groups('[1,3]',[1,3],[])=='[1,3]'
 assert mask_bound_groups('[1,3]',[1,3],[[0,4]])=='[1,3]'
 assert mask_bound_groups('[1,3]',[1,3],[[False,5]])=='[1,3]'
