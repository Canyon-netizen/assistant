"""可信原字分段只减轻复制负担；字面边界不保证语义独立或科学正确。"""
import re
from core.scientific_text import literal_ranges,math_regions
from core.citation_groups import numeric_markers
from core.claim_parts import aggregate_parts


def build_units(text):
    """最多8段/2000码点，数学、代码及引用组内不切；末段保留剩余全部原字。"""
    if not isinstance(text,str) or not 1<=len(text)<=2000:raise ValueError('原句超出分段预算')
    protected=literal_ranges(text)+[(r.start,r.end) for r in math_regions(text)]+[m['span'] for m in numeric_markers(text)]
    ends=[m.end() for m in re.finditer(r'[,，;；。!?！？\n]',text) if not any(a<=m.start()<b for a,b in protected)][:7]
    ends=sorted(set(ends+[len(text)]));units=[];start=0
    for end in ends:
        if end<=start:continue
        units.append(dict(part_id=f'p{len(units)+1}',span=[start,end],text=text[start:end]));start=end
    return units


def resolve_unit_item(item,units,claim_id):
    """每个分段必须恰好一次、按序返回，原字来自已投递清单，不猜补缺项。"""
    if not isinstance(item,dict) or set(item)!={'id','unit_reviews'} or type(item.get('id')) is not int or item['id']!=claim_id:raise ValueError('原句编号或分段协议无效')
    reviews=item['unit_reviews']
    if not isinstance(reviews,list) or len(reviews)!=len(units) or not 1<=len(units)<=8:raise ValueError('分段遗漏或超预算')
    parts=[]
    for unit,review in zip(units,reviews):
        if not isinstance(review,dict) or set(review)!={'part_id','verdict','reason','evidence'} or review.get('part_id')!=unit['part_id']:raise ValueError('分段编号重复或顺序不对应')
        if review['verdict'] not in {'supported','contradicted','insufficient','non_claim'} or not isinstance(review['reason'],str) or not 1<=len(review['reason'].strip())<=800:raise ValueError('分段建议无效')
        parts.append(dict(text=unit['text'],verdict=review['verdict'],reason=review['reason'],evidence=review['evidence']))
    return dict(id=claim_id,parts=parts,verdict=aggregate_parts(parts),reason='按全部原字分段的模型建议聚合；字面覆盖不认证语义独立或科学正确性')
