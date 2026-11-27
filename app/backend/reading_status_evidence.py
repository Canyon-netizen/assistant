"""从已投递状态源保留完整原句；字面候选及引用定位不判科学完成状态。"""
import re
from core.scientific_text import literal_ranges
from app.backend.method_focus import _sentences

LEGACY_SCOPE = "只展示本轮状态原句候选及独立数字角标定位；未核实验证对象、完成状态或回答语义覆盖，不据此判断整篇没有验证。"
SCOPE = "只展示本轮状态原句候选及数字引用组编号定位；未核实验证对象、完成状态或回答语义覆盖，不据此判断整篇没有验证。"
LABELS = {'measured_wording':'测量措辞原句', 'pending_wording':'占位或待完成措辞原句', 'planned_wording':'计划措辞原句', 'locked_wording':'外部数据锁定措辞原句'}
PATTERNS = {
 'measured_wording': re.compile(r'previously\s+recorded|measured\s+values|已测量|已记录',re.I),
 'pending_wording': re.compile(r'\bTBD\b|\bpending\b|\bplaceholders?\b|待完成|占位',re.I),
 'planned_wording': re.compile(r'\bplanned\b|\bfuture\b|计划|未来',re.I),
 'locked_wording': re.compile(r'\bremain\s+locked\b|仍(?:然)?锁定',re.I),
}


def _build(text,sources, *, version=2):
    from app.backend.citation_audit import _prose
    if (not isinstance(text,str) or len(text)>64000 or not isinstance(sources,list)
            or not 1<=len(sources)<=16 or any(not isinstance(s,dict) for s in sources)):
        raise ValueError('输入超出处理范围')
    ids={s.get('paper_id') for s in sources if isinstance(s.get('paper_id'),str) and s['paper_id']}
    numbers=[s.get('n') for s in sources]
    if (len(ids)!=1 or any(s.get('paper_id') not in ids for s in sources)
            or any(type(n) is not int or not 1<=n<=16 for n in numbers) or len(set(numbers))!=len(numbers)):
        raise ValueError('论文或编号身份不唯一')
    from app.backend.reading_citations import markers as reading_markers, spans_for
    markers=reading_markers(text,version=version)
    if len(markers)>256:raise ValueError('引用定位超出预算')
    entries=[];partial=False
    for source in sources:
        role=source.get('study_role')
        if role not in ('validation_scope','external_validation_scope'):continue
        raw=source.get('snippet')
        if source.get('evidence_origin')=='summary_or_note' or re.search(r'references|bibliography|参考文献',str(source.get('section','')),re.I):continue
        if not isinstance(raw,str) or len(raw)>4000 or type(source.get('chunk_id')) is not int or source['chunk_id']<=0:
            partial=True;continue
        protected=literal_ranges(raw)
        wanted=('measured_wording','pending_wording') if role=='validation_scope' else ('planned_wording','locked_wording')
        for kind in wanted:
            for a,b in _sentences(raw):
                if not 8<=b-a<=900 or any(x<b and y>a for x,y in protected):continue
                quote=raw[a:b]
                if not PATTERNS[kind].search(quote):continue
                spans=spans_for(markers,source['n'])
                entries.append(dict(kind=kind,n=source['n'],raw=quote,source_span=[a,b],
                                    source_identity={k:source[k] for k in ('paper_id','chunk_id','study_role')},
                                    citation_spans=spans,source_cited=bool(spans),meaning_verified=False))
                break
        if len(entries)>8:partial=True;entries=entries[:8];break
    unused=sorted({e['n'] for e in entries if not e['source_cited']})
    return dict(version=version,status='candidates' if entries else 'not_located',coverage='partial' if partial else 'bounded',
                reply_chars=len(text),entries=entries,uncited_sources=unused,meaning_verified=False,scope=LEGACY_SCOPE if version==1 else SCOPE)


def review_for_reply(text,sources,question,scoped):
    from indexer.validation_scope_evidence import scope_request
    if scoped is not True or not scope_request(question):return None
    try:return _build(text,sources)
    except Exception:return dict(version=2,status='unavailable',coverage='unknown',entries=[],meaning_verified=False,scope=SCOPE)


def bound_report(report,text,sources):
    try:
        version=report.get('version')
        if type(version) is not int or version not in (1,2):return None
        expected=_build(text,sources,version=version)
        return report if report==expected else None
    except (ValueError,TypeError,KeyError,AttributeError):return None
