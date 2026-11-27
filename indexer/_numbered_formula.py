"""字面公式号及原字符邻窗；不认证号段含义、变量关系或公式完整性。"""
from __future__ import annotations
import re
from core.scientific_text import literal_ranges,safe_math_window,math_regions

_TOKEN=r'(?:\([1-9]\d{0,2}\)|[1-9]\d{0,2}(?![\d.\-–]))'
_QUERY=re.compile(r'(?:公式|方程|原式|\beq(?:uation)?s?\.?)[ \t]*'+_TOKEN+r'(?:[ \t]*(?:、|,|，|及|和|&|and)[ \t]*'+_TOKEN+r')*',re.I)
_LABEL=re.compile(r'(?m)^[ \t]*(?:\(([1-9]\d{0,2})\)|\\tag\{([1-9]\d{0,2})\})[ \t\r]*$')
_REL=re.compile(r'(?m)^([^\n]{0,160}?)([A-Za-zΑ-Ωα-ωϕℓ][A-Za-z0-9_Α-Ωα-ωϕℓ∗*]*[ \t]*(?:\([^\n)]{0,100}\))?[ \t]*(?::=|=|≤|≥|≠))')

def _numbers(query):
    literals=literal_ranges(query);numbers=[]
    for m in _QUERY.finditer(query):
        if any(a<m.end() and b>m.start() for a,b in literals):continue
        for value in re.findall(r'[1-9]\d{0,2}',m.group()):
            n=int(value)
            if n not in numbers:numbers.append(n)
    return numbers[:8],len(numbers)>8

def _number_windows(text,numbers,cap):
    """只取完整独立号标记前的赋值/关系线索；原字符和显式数学边界保持。"""
    literals=literal_ranges(text);labels=list(_LABEL.finditer(text));regions=math_regions(text);out=[]
    for i,label in enumerate(labels):
        number=int(label.group(1) or label.group(2))
        if number not in numbers or any(a<=label.start()<b for a,b in literals):continue
        lower=max(0,label.start()-1200,labels[i-1].end() if i else 0)
        relations=[m for m in _REL.finditer(text,lower,label.start()) if not any(a<=m.start()<b for a,b in literals)]
        if not relations:continue
        relation=relations[-1]
        if label.end()-relation.start()>cap:continue
        left=max(0,relation.start()-350);right=min(len(text),left+cap)
        if right<label.end():left=label.end()-cap;right=label.end()
        left,right,window=safe_math_window(text,left,right,cap,regions=regions,prefer_math=True)
        if not (left<=relation.start() and label.end()<=right):continue
        out.append(dict(number=number,left=left,right=right,window=window,
            expression_key=text[relation.start():label.end()].strip(),label={'start':label.start(),'end':label.end()}))
    return out

def _number_description(text,left,right,request):
    from indexer.formula_evidence import _present
    numbers=request.get('equation_numbers',[])
    body=text[left:right];labels=[]
    for w in _number_windows(body,set(numbers),max(1,right-left)):
        labels.append({'number':w['number'],'start':left+w['label']['start'],'end':left+w['label']['end']})
    if not labels:return None
    return dict(question=request['question'],equation_numbers=sorted({d['number'] for d in labels}),
        number_markers=labels,matched_terms=[t for t in request['terms'] if _present(body,t)],
        literal_terms_not_matched=[t for t in request['required_terms'] if not _present(body,t)],
        expression_terms=[],definition_terms=[],hint_kinds=['numbered_expression_candidate'],meaning_verified=False)

def _unique_candidates(candidates):
    groups={}
    for c in candidates:
        key=(c['description']['question'],c['equation_number'])
        groups.setdefault(key,set()).add(c['expression_key'])
    ambiguous={key for key,expressions in groups.items() if len(expressions)>1}
    return [c for c in candidates if (c['description']['question'],c['equation_number']) not in ambiguous],ambiguous
