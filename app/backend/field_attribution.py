"""明确非引句PDF字段的编号归属线索；字段存在不认证论断。"""
import json
import re
from app.backend.citation_audit import _number

MAX_TEXT=64000
MAX_CLAUSE=800
MAX_ENTRIES=24
MAX_SOURCES=16
MAX_CATALOG_CHARS=24000
SCOPE='仅核对明确PDF坐标候选/PDF标题/PDF页码的同行或紧邻编号与本轮保存字段；未认证原PDF保真、语义支持、数值、其它非引句或科学正确性。'
_PAGE=re.compile(r'PDF\s*(?:(?:第\s*)?(?P<cn>[1-9]\d{0,2})\s*页|(?:page|p)[.]?\s*(?P<en>[1-9]\d{0,2})(?!\d))',re.I)
_FIELDS=[('pdf_coordinates',re.compile(r'(?:PDF\s*(?:的\s*)?)?坐标(?:组织)?候选(?:数据)?|\bPDF\s+coordinate(?:\s+(?:organized|organised|organization))?\s+candidates?\b',re.I)),
         ('pdf_caption',re.compile(r'PDF\s*(?:表\s*)?(?:标题|caption)',re.I)),('pdf_page',_PAGE)]
_TABLE=re.compile(r'(?:表\s*|\bTable\s+)([1-9]\d{0,2})(?!\d|[.]\d)',re.I)
_MARKER=re.compile(r'\[([0-9]{1,9})\]')
_BREAK=re.compile(r'[。!?！？;；\n]|(?<!\d)[.](?!\d)')
_JOIN=re.compile(r'[\s,，、&]*(?:(?:和|与|及|and)[\s,，、&]*)?',re.I)
_NONASSERT=re.compile(r"没有|不要|无需|不必|不能|不应|可能|也许|未必|不一定|未(?:提供|记录|保存|附|核实|确认)|不(?:存在|包含|具备)|缺少|若|如果|是否|能否|假设|\b(?:not|no|without|missing|if|whether|cannot|perhaps|might|may)\b|n't",re.I)


def unavailable():
    return dict(version=1,status='unavailable',coverage='unknown',scope=SCOPE,reason='PDF字段归属核对不可用，状态未知',entries=[],source_fields=[],attention=None)


def _identity(source):
    key='paper_id' if source.get('paper_id') else 'url'
    value=source.get(key)
    if isinstance(value,bool) or not isinstance(value,(str,int)) or not str(value).strip():raise ValueError('来源身份未知')
    return dict(key=key,value=value)


def source_fields(sources):
    from app.backend.table_answer_contract import _table
    grouped={}
    for source in sources:
        if isinstance(source,dict):
            n=_number(source.get('n'))
            if n is not None:grouped.setdefault(n,[]).append(source)
    catalog=[];used=0;limited=len(sources)>MAX_SOURCES
    for n,group in list(grouped.items())[:MAX_SOURCES]:
        record=dict(n=n,state='unknown',identity=None,tables=[])
        if len(group)==1:
            source=group[0]
            try:
                if n>999:raise ValueError('编号预算')
                record['identity']=_identity(source)
                tables=source.get('pdf_tables')
                if tables is None:tables=[]
                if not isinstance(tables,list) or len(tables)>2:raise ValueError('候选结构受限')
                for table in tables:
                    _table(table,n)
                    record['tables'].append(dict(page=table['page'],table=table['table'],caption=table['caption']))
                record['state']='recorded' if tables else 'not_recorded'
            except (ValueError,TypeError,KeyError,AttributeError):
                record.update(state='unknown',tables=[])
        size=len(json.dumps(record,ensure_ascii=False))
        if used+size>MAX_CATALOG_CHARS:limited=True;break
        catalog.append(record);used+=size
    return catalog,limited


def _labels(mask,start,end):
    before=list(_MARKER.finditer(mask[:start]))
    selected=[]
    if before and start-before[-1].end()<=180:
        selected=[before[-1]]
        for previous in reversed(before[:-1]):
            if _JOIN.fullmatch(mask[previous.end():selected[0].start()]):selected.insert(0,previous)
            else:break
    suffix=mask[end:]
    after=re.match(r'^[ \t:：,，]*(?:(?:来自|来源于|见|参见|来源为|from|in|see)\s*)?(\[[0-9]+\](?:[ \t,，、&]*(?:(?:和|与|及|and)[ \t]*)?\[[0-9]+\])*)',suffix,re.I)
    values=[int(m[1]) for m in selected]
    if after:values.extend(int(n) for n in _MARKER.findall(after[1]))
    return list(dict.fromkeys(values))


def audit_fields(text,sources):
    if not isinstance(text,str) or not isinstance(sources,list):return unavailable()
    original=text;limited=len(text)>MAX_TEXT;text=text[:MAX_TEXT]
    from app.backend.quote_attribution import candidates
    quotes,mask=candidates(text)
    chars=list(mask)
    for a,b,_,_ in quotes:chars[a:b]=[' ']*(b-a)
    mask=''.join(chars)
    catalog,catalog_limited=source_fields(sources);limited|=catalog_limited
    by_n={r['n']:r for r in catalog};entries=[];omitted=0
    boundaries=[(m.start(),m.end()) for m in _BREAK.finditer(mask)]+[(len(mask),len(mask))]
    left=0
    for right,next_left in boundaries:
        clause=mask[left:right];raw=text[left:right]
        for kind,pattern in _FIELDS:
            for match in pattern.finditer(clause):
                if len(entries)>=MAX_ENTRIES:omitted+=1;limited=True;continue
                a=left+len(raw)-len(raw.lstrip());b=left+len(raw.rstrip())
                entry=dict(field=kind,span=[a,b],claim=text[a:b],field_span=[left+match.start(),left+match.end()],cited_numbers=[],checks=[],state='not_assessed')
                if len(original)>MAX_TEXT and right==len(mask):
                    entry.update(claim=text[left+match.start():left+match.end()],span=entry['field_span'],reason='末尾可能被截断，未核对该条归属');entries.append(entry);continue
                if len(raw)>MAX_CLAUSE:
                    entry.update(claim=text[left+match.start():left+match.end()],span=entry['field_span'],reason='同句超过处理预算，未确定归属');limited=True;entries.append(entry);continue
                if _NONASSERT.search(clause):
                    entry['reason']='同句含否定/疑问/假设，未判断其断言归属';entries.append(entry);continue
                cited=_labels(clause,match.start(),match.end())
                if len(cited)>MAX_SOURCES:
                    entry['reason']='同句编号组超过预算，未核对该组归属';limited=True;entries.append(entry);continue
                entry['cited_numbers']=cited
                table_numbers=set(int(n) for n in _TABLE.findall(clause))
                if len(table_numbers)>1:
                    entry['reason']='同句含多表号，字段对应未知';entries.append(entry);continue
                page=int(match['cn'] or match['en']) if kind=='pdf_page' else None
                entry.update(requested_page=page,requested_table=next(iter(table_numbers)) if table_numbers else None)
                for n in cited:
                    record=by_n.get(n)
                    state='unknown';reason='来源缺失、重复、身份/候选或处理预算受限'
                    if record and record['state']=='not_recorded':
                        state='not_recorded';reason='该编号本轮没有保存PDF字段；不证明原论文中不存在'
                    elif record and record['state']=='recorded':
                        matches=[t for t in record['tables'] if (page is None or t['page']==page) and (not table_numbers or t['table'] in table_numbers)]
                        if matches:state='recorded';reason='该编号有对应保存字段，仅证明字段存在'
                        else:state='different_recorded_location';reason='该编号保存的PDF页/表号与这条线索不对应'
                    entry['checks'].append(dict(n=n,state=state,reason=reason))
                entry['state']='needs_review' if any(c['state']!='recorded' for c in entry['checks']) else 'recorded_fields_only' if cited else 'uncited'
                entry['reason']='未标注同行/紧邻编号，未代填归属' if not cited else '编号归属是有限字面线索，不认证论断'
                entries.append(entry)
        left=next_left
    entries.sort(key=lambda e:e['field_span'][0])
    attention=sum(e['state'] in ('needs_review','uncited') for e in entries)
    return dict(version=1,status='needs_review' if attention else 'recorded_fields_only' if entries and all(e['state']=='recorded_fields_only' for e in entries) else 'not_checked',
        coverage='partial' if limited else 'bounded',scope=SCOPE,entries=entries,source_fields=catalog,attention=attention,entries_omitted=omitted,reply_chars=len(original),reason='字段存在不证明论断支持；其它非引句未核查')


def audit_for_reply(text,sources):
    try:return audit_fields(text,sources)
    except Exception:return unavailable()
