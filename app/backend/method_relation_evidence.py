"""所问方法关系的完整原字候选；定位和引用存在不认证语义。"""
import re
import unicodedata
from core.scientific_text import literal_ranges
from app.backend.method_focus import _sentences

LEGACY_SCOPE='仅展示本轮所问方法关系的原字候选与独立数字角标定位；未核实对象对应、否定范围或回答完整性。'
SCOPE='仅展示本轮所问方法关系的原字候选与数字引用组编号定位；未核实对象对应、否定范围或回答完整性。'
LABELS={'target_definition':'目标定义与密度范围','target_properties':'目标性质','fixed_scope':'单次更新固定范围','gradient_operand':'梯度阻断操作数','next_use':'更新后量的用途'}
PATTERNS={
 'target_definition':re.compile(r'(?is)\b(?:target|arg\s*min\w*)\b.{0,320}\bconditional\s+action\s+densit\w*\b|目标.{0,120}条件动作密度'),
 'target_properties':re.compile(r'(?is)\btarget\b.{0,120}\bhigh[- ]value\b.{0,100}\bproximity\b|目标.{0,100}高价值.{0,80}(?:接近|邻近)'),
 'fixed_scope':re.compile(r'(?is)\b(?:critic|rollout|weights?)\b.{0,180}\b(?:stay|held|remain)\s+fixed\b.{0,100}\b(?:within|during)\b.{0,60}\b(?:actor\s+)?update\b|(?:critic|rollout|权重).{0,80}固定.{0,50}更新'),
 'gradient_operand':re.compile(r'(?is)\b(?:weights?|entropy|gaps?)\b.{0,180}\bdetached\b|(?:权重|熵|差距).{0,80}(?:梯度阻断|停止梯度|stopgrad)'),
 'next_use':re.compile(r'(?is)\bupdated\b.{0,120}\b(?:used|construct)\b.{0,100}\bnext\b.{0,50}\b(?:weights?|targets?)\b|(?:更新后|新).{0,60}(?:用于|构建).{0,60}(?:下次|下一).{0,60}(?:权重|目标)'),
}


def topics(question):
    if not isinstance(question,str) or len(question)>6000:return []
    wanted=[]
    if re.search(r'目标(?:分布|密度)|target\s+(?:distribution|density)|q\*',question,re.I):wanted+=['target_definition','target_properties']
    if re.search(r'固定|actor\s+update|fixed',question,re.I):wanted+=['fixed_scope']
    if re.search(r'梯度|导数|乘子|stopgrad|detach|gradient|derivative|multiplier',question,re.I):wanted+=['gradient_operand']
    if re.search(r'乘子|更新后|下一|multiplier|next\s+(?:update|weight)',question,re.I):wanted+=['next_use']
    return wanted


def _build(text,sources,wanted, *, version=2):
    from app.backend.citation_audit import _prose,is_title_only
    if (not isinstance(text,str) or len(text)>64000 or not isinstance(sources,list)
            or not 1<=len(sources)<=16 or any(not isinstance(s,dict) for s in sources)):
        raise ValueError('处理范围不可用')
    ids=[s.get('paper_id') for s in sources];ns=[s.get('n') for s in sources]
    if (any(not isinstance(p,str) or not p.strip() for p in ids) or len(set(ids))!=1
            or any(type(n) is not int or not 1<=n<=16 for n in ns) or len(set(ns))!=len(ns)):
        raise ValueError('来源身份或编号不唯一')
    from app.backend.reading_citations import markers as reading_markers, spans_for
    markers=reading_markers(text,version=version)
    if len(markers)>256:raise ValueError('引用定位超出预算')
    candidates=[];partial=False;used=0
    for s in sources:
        raw=s.get('snippet')
        if (s.get('evidence_origin')=='summary_or_note' or is_title_only(s)
                or re.search(r'references|bibliography|参考文献',str(s.get('section','')),re.I)
                or not isinstance(s.get('method_roles'),list) or 'procedure' not in s['method_roles']):continue
        if (not isinstance(raw,str) or not raw or len(raw)>6000 or used+len(raw)>48000
                or type(s.get('chunk_id')) is not int or s['chunk_id']<=0):partial=True;continue
        used+=len(raw);protected=literal_ranges(raw)
        headings=list(re.finditer(r'(?:^|\n)\d+(?:\.\d+)*[ \t]*\n[A-Z][A-Z –-]{3,}\n',raw))
        segments=[];cursor=0
        for h in headings:
            if cursor<h.start():segments.append((cursor,h.start()))
            cursor=h.end()
        segments.append((cursor,len(raw)))
        sentences=[(start+a,start+b) for start,end in segments for a,b in _sentences(raw[start:end])]
        for a,b in sentences:
            if not 8<=b-a<=900 or any(x<b and y>a for x,y in protected):continue
            # 仅去完整编号/大写标题前缀，不切事实句或否定/条件前缀。
            heading=re.match(r'(?:\d+(?:\.\d+)*[ \t]*\n[A-Z][A-Z –-]{3,}\n)+',raw[a:b])
            if heading:a+=heading.end()
            quote=raw[a:b];matched=unicodedata.normalize('NFKC',quote)
            for kind in wanted:
                if PATTERNS[kind].search(matched):
                    spans=spans_for(markers,s['n'])
                    candidates.append(dict(kind=kind,n=s['n'],raw=quote,source_span=[a,b],source_identity={k:s[k] for k in ('paper_id','chunk_id')},citation_spans=spans,source_cited=bool(spans),meaning_verified=False))
    rows=[]
    for kind in wanted:
        choices=[c for c in candidates if c['kind']==kind]
        if not choices:continue
        best=min(choices,key=lambda c:(len(c['raw']),c['n'],c['source_span'][0]));key=(best['n'],best['source_span'])
        existing=next((r for r in rows if (r['n'],r['source_span'])==key),None)
        if existing:existing['kinds'].append(kind)
        else:rows.append({**{k:v for k,v in best.items() if k!='kind'},'kinds':[kind]})
    return dict(version=version,status='candidates' if rows else 'not_located',coverage='partial' if partial else 'bounded',wanted=wanted,
                reply_chars=len(text),entries=rows,meaning_verified=False,scope=LEGACY_SCOPE if version==1 else SCOPE)


def review_for_reply(text,sources,question,scoped):
    wanted=topics(question)
    if scoped is not True or not wanted:return None
    try:return _build(text,sources,wanted)
    except Exception:return dict(version=2,status='unavailable',coverage='unknown',wanted=wanted,entries=[],meaning_verified=False,scope=SCOPE)


def bound_report(report,text,sources):
    try:
        wanted=report.get('wanted')
        if (not isinstance(wanted,list) or not 1<=len(wanted)<=len(LABELS) or len(set(wanted))!=len(wanted)
                or any(k not in LABELS for k in wanted)):return None
        version=report.get('version')
        if type(version) is not int or version not in (1,2):return None
        expected=_build(text,sources,wanted,version=version)
        return report if report==expected else None
    except (ValueError,TypeError,KeyError,AttributeError):return None
