"""只在实际提供原片段中定位模型引句；空白候选保留原字，不判支持。"""
import re


def _fold_ascii(value):
    out=[];positions=[]
    for word in re.finditer(r'[^ \t\r\n]+',value):
        if out:out.append(' ');positions.append(word.start()-1)
        out.extend(word[0]);positions.extend(range(word.start(),word.end()))
    return ''.join(out),positions


def _occurrences(text,target):
    found=[];start=0
    while len(found)<2:
        pos=text.find(target,start)
        if pos<0:break
        found.append(pos);start=pos+1
    return found


def locate_quote(snippet,quote):
    """至多4000原字符/800模型字符；不折大小写、数字、标点、控制或连字。"""
    if not isinstance(snippet,str) or not isinstance(quote,str) or len(snippet)>4000 or not 8<=len(quote.strip())<=800 or len(quote)>800:return None
    exact=_occurrences(snippet,quote)
    if len(exact)>1:return None
    if exact:
        start=exact[0];return dict(quote=quote,quote_span=[start,start+len(quote)],quote_match='exact')
    text,mapping=_fold_ascii(snippet);target,_=_fold_ascii(quote)
    if len(target)<8:return None
    matches=_occurrences(text,target)
    if len(matches)!=1:return None
    start=mapping[matches[0]];end=mapping[matches[0]+len(target)-1]+1;raw=snippet[start:end]
    if len(raw)>800 or _fold_ascii(raw)[0]!=target:return None
    return dict(quote=raw,quote_span=[start,end],quote_match='whitespace_candidate',model_quote=quote)
