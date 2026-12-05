"""有限数字引用组定位；只解析字面编号，不认证引用用途或支持关系。"""
import re

MAX_GROUP=8
MAX_BODY=128
def _link_spans(text):
    """括号配对只走一遍；仅接受原规则允许的一层内嵌标签。"""
    offset = 0
    for line in text.split("\n"):
        stack, pairs = [], {}
        for i, char in enumerate(line):
            if char == "[":
                stack.append([i, 1])
            elif char == "]" and stack:
                start, depth = stack.pop()
                pairs[start] = (i, depth)
                if stack:
                    stack[-1][1] = max(stack[-1][1], depth + 1)
        cursor = 0
        last_close = line.rfind(")")
        for start in range(len(line)):
            if start not in pairs:
                continue
            end, depth = pairs[start]
            if start < cursor or depth > 2 or line[end + 1:end + 2] != "(" or end + 2 > last_close:
                continue
            close = line.find(")", end + 2)
            begin = start - 1 if start and line[start - 1] == "!" else start
            yield offset + begin, offset + close + 1
            cursor = close + 1
        offset += len(line) + 1

_BRACKET=re.compile(r'\[([^\[\]\n]*)\]')
_VALID=re.compile(r'[0-9]{1,9}(?:(?:[ \t]*[,，、][ \t]*|[ \t]+)[0-9]{1,9}){0,7}')


def numeric_markers(text):
    """调用方先遮代码/链接并限制文本；保留每组原字及码点偏移。"""
    markers=[]
    links=list(_link_spans(text))
    link_index=0
    for found in _BRACKET.finditer(text):
        while link_index < len(links) and links[link_index][1] <= found.start():
            link_index += 1
        if link_index < len(links) and links[link_index][0] <= found.start() and found.end() <= links[link_index][1]:
            continue
        raw=found[1].strip()
        if not re.match(r'[+\-−]?[0-9]',raw):continue
        valid=len(raw)<=MAX_BODY and bool(_VALID.fullmatch(raw))
        numbers=[int(n) for n in re.findall(r'[0-9]+',raw)] if valid else []
        valid=valid and all(0<n<10**9 for n in numbers)
        markers.append(dict(span=list(found.span()),raw=found[0],numbers=list(dict.fromkeys(numbers)) if valid else [],reason='' if valid else '数字来源组无效或超过编号预算，未展开或代填'))
    return markers


def mask_bound_groups(text,numbers,spans):
    """只遮调用方从已遮代码/链接的同句得到、与原字绑定的编号组。"""
    if not isinstance(spans,list) or len(spans)>256:return text
    chars=list(text);allowed=set(numbers)
    for span in spans:
        if not isinstance(span,list) or len(span)!=2 or any(type(v) is not int for v in span):continue
        a,b=span
        if not 0<=a<b<=len(text):continue
        markers=numeric_markers(text[a:b])
        if len(markers)!=1:continue
        marker=markers[0];ns=marker['numbers']
        if marker['span']==[0,b-a] and not marker['reason'] and ns and set(ns).issubset(allowed):
            chars[a:b]=[' ']*(b-a)
    return ''.join(chars)
