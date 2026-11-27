"""本轮保存字符的引句出处定位；不判定语义支持，不改写回复。"""
import re
from app.backend.citation_audit import _number, _prose

MAX_TEXT = 64000
MAX_QUOTES = 24
MAX_QUOTE = 1000
MIN_QUOTE = 20
MAX_SOURCES = 32
MAX_SOURCE = 12000
MAX_TOTAL = 96000
SCOPE = '仅核对明确引号/单行引用中的文字与本轮保存片段、PDF标题及机器转写；只折叠空白。同行或紧邻角标是归属线索，未确认语义支持、PDF保真、数值或科学正确性；短引句、代码、其它引法和跨段归属未核查。'

def normalized(value):
    out, positions = [], []
    for word in re.finditer(r'\S+', value):
        if out:
            out.append(' '); positions.append(word.start()-1)
        out.extend(word[0]); positions.extend(range(word.start(),word.end()))
    return ''.join(out), positions

def candidates(text):
    masked = _prose(text, keep_inline_quotes=True)
    found = []
    for pattern in (r'"([^"\n]+)"', r'“([^”\n]+)”', r'「([^」\n]+)」'):
        for m in re.finditer(pattern, masked):
            # 转义引号是字面文本，不将其当原文引句。
            slashes=0;cursor=m.start()-1
            while cursor>=0 and text[cursor]=='\\':slashes+=1;cursor-=1
            if slashes%2:continue
            found.append((m.start(1),m.end(1),text[m.start(1):m.end(1)],'quotation'))
    for m in re.finditer(r'(?m)^ {0,3}>[ \t]?([^\n]+)', masked):
        a,b=m.span(1)
        trailing=re.search(r'[ \t]*(?:\[[0-9]+\][ \t]*)+$',masked[a:b])
        if trailing:b=a+trailing.start()
        if not any(a<=x[0] and x[1]<=b for x in found):
            found.append((a,b,text[a:b],'single_line_blockquote'))
    found.sort()
    markers_mask=list(masked)
    for a,b,_,_ in found: markers_mask[a:b]=[' ']*(b-a)
    return found, ''.join(markers_mask)

def labels(masked, start, end, kind):
    line_start=masked.rfind('\n',0,start)+1
    prefix=masked[max(line_start,start-300):start]
    matches=list(re.finditer(r'\[([0-9]+)\]',prefix))
    if not matches and kind=='single_line_blockquote':
        previous_start=masked.rfind('\n',0,max(0,line_start-1))+1
        previous=masked[previous_start:line_start].strip()
        if len(previous)<=200 and re.search(r'依据|原文|片段|来源|source|quote',previous,re.I):
            prefix=previous;matches=list(re.finditer(r'\[([0-9]+)\]',prefix))
    selected=[]
    if matches:
        selected=[matches[-1]]
        for marker in reversed(matches[:-1]):
            gap=prefix[marker.end():selected[0].start()]
            if re.fullmatch(r'[\s,，、&]*(?:(?:和|与|及|and)[\s,，、&]*)?',gap): selected.insert(0,marker)
            else: break
    suffix=masked[end:masked.find('\n',end) if '\n' in masked[end:] else len(masked)]
    # 引号结束字符已遮掉，允许紧跟的独立角标；不跨下一句寻找。
    after=re.match(r'^["”」`]*[\s。.,，:：;；]*(\[[0-9]+\](?:[\s,，、&]*(?:和|与|及|and)?[\s,，、&]*\[[0-9]+\])*)',suffix)
    values=[m[1] for m in selected]
    if after: values.extend(re.findall(r'\[([0-9]+)\]',after[1]))
    return list(dict.fromkeys(_number(v) for v in values))

def unavailable(reason):
    return dict(version=1,status='unavailable',scope=SCOPE,coverage='unknown',reason=reason,entries=[],attention=None,pdf_pages=[])

def audit_quotes(text,sources):
    if not isinstance(text,str) or not isinstance(sources,list): return unavailable('回复或来源无法判读')
    text_limited=len(text)>MAX_TEXT
    limited=text_limited
    text=text[:MAX_TEXT]
    all_quotes,masked=candidates(text)
    short=sum(len(q[2].strip())<MIN_QUOTE for q in all_quotes)
    quotes=[q for q in all_quotes if len(q[2].strip())>=MIN_QUOTE]
    limited |= len(quotes)>MAX_QUOTES
    grouped={}
    for source in sources:
        if isinstance(source,dict) and _number(source.get('n')) is not None:
            grouped.setdefault(_number(source['n']),[]).append(source)
    corpus=[];pages=[];used=0;source_limited=False
    for n,rows in list(grouped.items())[:MAX_SOURCES]:
        if len(rows)!=1: continue
        source=rows[0];identity=source.get('paper_id') or source.get('url')
        if isinstance(identity,bool) or not isinstance(identity,(str,int)) or not str(identity).strip(): continue
        values=[('snippet',source.get('snippet'),None)]
        tables=source.get('pdf_tables')
        if isinstance(tables,list):
            for table in tables[:2]:
                if not isinstance(table,dict):continue
                page=table.get('page')
                if type(page) is not int or not 1<=page<=80:continue
                number=_number(table.get('table'))
                pages.append(dict(n=n,page=page,table=number if number and number<=999 else None))
                values.extend([('pdf_caption',table.get('caption'),page),('machine_transcription',table.get('text'),page)])
        for origin,value,page in values:
            if not isinstance(value,str) or not value.strip():continue
            remaining=max(0,MAX_TOTAL-used);take=min(len(value),MAX_SOURCE,remaining)
            clipped=take<len(value);source_limited |= clipped
            if not take:continue
            raw=value[:take];norm,mapping=normalized(raw);used+=take
            corpus.append(dict(n=n,origin=origin,page=page,raw=raw,norm=norm,map=mapping,clipped=clipped))
    source_limited |= len(grouped)>MAX_SOURCES
    entries=[]
    for a,b,value,kind in quotes[:MAX_QUOTES]:
        cited=labels(masked,a,b,kind);entry=dict(span=[a,b],quote=value[:MAX_QUOTE],quote_truncated=len(value)>MAX_QUOTE,cited_numbers=cited,association='同行或紧邻来源线索，非语义归属认证',matches=[],checks=[])
        if len(value)>MAX_QUOTE or re.search(r'\.\.\.|…',value):
            entry.update(state='not_assessed',reason='超长或非连续省略引句，未核对逐字出处');limited=True;entries.append(entry);continue
        target,_=normalized(value)
        for item in corpus:
            pos=item['norm'].find(target)
            if pos<0:continue
            start=item['map'][pos];end=item['map'][pos+len(target)-1]+1
            raw=item['raw'][start:end]
            entry['matches'].append(dict(n=item['n'],origin=item['origin'],page=item['page'],source_span=[start,end],raw_excerpt=raw[:1000],raw_excerpt_truncated=len(raw)>1000))
        for n in cited:
            originals=[m for m in entry['matches'] if m['n']==n and m['origin']!='machine_transcription']
            machine=[m for m in entry['matches'] if m['n']==n and m['origin']=='machine_transcription']
            if n is None or len(grouped.get(n,[]))!=1: state='unknown';reason='来源编号无效、缺失或重复'
            elif originals:state='located';reason='本轮保存原文字段有对应字符，仅证明文字出处'
            elif machine:state='machine_only';reason='仅在机器转写中定位，未在原文字段找到同字'
            elif source_limited or not any(c['n']==n for c in corpus):state='unknown';reason='可读片段或处理预算不足，出处未知'
            else:state='not_located';reason='未在该编号本轮保存原文字段找到同字，不代表论文中不存在'
            entry['checks'].append(dict(n=n,state=state,reason=reason))
        if not cited:entry.update(state='uncited',reason='引句未标注同行或紧邻的独立数字来源，未代填编号')
        elif any(c['state']!='located' for c in entry['checks']):entry.update(state='needs_review',reason='部分引句来源线索尚不能定位到原文字段')
        else:entry.update(state='located',reason='文字出处可定位，论断支持未核查')
        matches=entry['matches']
        matches.sort(key=lambda m:(m['n'] not in cited,m['origin']=='machine_transcription'))
        entry['matches_omitted']=max(0,len(matches)-8)
        entry['matches']=matches[:8]
        entries.append(entry)
    attention=sum(e['state']!='located' for e in entries)
    return dict(version=1,status='needs_review' if attention else 'located' if entries else 'not_checked',coverage='partial' if limited or source_limited else 'bounded',scope=SCOPE,entries=entries,attention=attention,short_quotes_omitted=short,quotes_omitted=max(0,len(quotes)-MAX_QUOTES),source_fields_limited=source_limited,pdf_pages=pages,text_limited=text_limited,pdf_page_reference_missing=None if text_limited else bool(pages) and not bool(re.search(r'PDF\s*(?:第\s*)?\d+\s*页|PDF\s*[pP]\.?\s*\d+',text)),reason='没有符合处理范围的明确引句' if not entries else '')

def audit_for_reply(text,sources):
    try:return audit_quotes(text,sources)
    except Exception as exc:return unavailable('引句核对不可用：'+type(exc).__name__)
