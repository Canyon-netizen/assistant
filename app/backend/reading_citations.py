"""阅读报告共用数字编号组定位；字面编号存在不证明语义支持。"""
import re

from core.citation_groups import numeric_markers
from core.scientific_text import literal_ranges, math_regions


def markers(text, *, version=2):
    from app.backend.citation_audit import _prose
    if type(version) is not int or version not in (1, 2):
        raise ValueError('未知引用定位版本')
    masked = _prose(text, keep_numeric_groups=version == 2)
    if version == 1:
        # 历史记录保留原独立角标规则，不静默重算为新记录。
        return [dict(span=list(m.span()), raw=m[0], numbers=[int(m[1])], reason='')
                for m in re.finditer(r'\[([0-9]+)\]', masked)]
    chars = list(masked)
    for a, b in literal_ranges(text):
        chars[a:b] = [' '] * (b - a)
    for link in re.finditer(r'(?=(\[[^\[\]\n]*\]\[([^\[\]\n]*)\]))', masked):
        tail = numeric_markers('[' + link[2] + ']')
        if len(tail) != 1 or tail[0]['reason']:
            a, b = link.start(), link.start() + len(link[1])
            chars[a:b] = [' '] * (b - a)
    for region in math_regions(text):
        chars[region.start:region.end] = [' '] * (region.end - region.start)
    items = numeric_markers(''.join(chars))
    for item in items:
        a, b = item['span']
        original = text[a:b]
        if original != item['raw']:
            item.update(numbers=[], reason='数字来源组含受保护区域，未展开或代填')
        item['raw'] = original
        if len(item['raw']) > 130:
            item.update(numbers=[], reason='数字来源组超过字符预算，未展开或代填')
    return items


def spans_for(items, number):
    return [m['span'] for m in items if not m['reason'] and number in m['numbers']]
