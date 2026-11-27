"""方法与验证范围的有限同篇原文补充；对象/完成状态尚未语义核实。"""
from contextlib import closing
from pathlib import Path
import re
import sqlite3

MAX_ROWS = 512
MAX_TEXT_CHARS = 24000
MAX_SCAN_CHARS = 2_000_000
REQUEST = re.compile(r'区分[^。！？?]{0,45}(?:现实|实证|真实|经济|外部)[^。！？?]{0,16}验证|(?:现实|实证|真实|外部)[^。！？?]{0,16}验证|distinguish[^.!?]{0,120}(?:empirical|real.world)[^.!?]{0,30}validat', re.I)
STUDY = re.compile(r'results?|validation|evaluation|experiments?|experimentalprotocol|datasets?|scenarioconstruction|实验|结果|验证|评估', re.I)
CUES = {
 'completion_status': re.compile(r'\b(?:TBD|pending|placeholders?|previously recorded|measured values|not numerical claims)\b|占位|待完成|尚未完成', re.I),
 'validation_object': re.compile(r'\b(?:tested|verified|checked)\b.{0,100}\b(?:simulators?|interfaces?|models?|systems?|environments?)\b|\b(?:recorded|reported)\b.{0,50}\b(?:simulators?|interfaces?|models?|systems?)\b.{0,30}\bchecks?\b|(?:测试|检验|验证)(?:了)?[^。！？]{0,50}(?:模拟器|接口|模型|系统)', re.I | re.S),
 'external_evaluation': re.compile(r'\b(?:external (?:data|sources|events|evaluation|validation)|real[- ](?:event|world)|historical|clinical|field trials?)\b|外部|现实|临床|真实事件', re.I),
 'event_evidence': re.compile(r'\b(?:event windows|historical|meeting[- ]level|real[- ]event|clinical|field trials?)\b|真实事件|临床|现场试验', re.I),
 'planned_evaluation': re.compile(r'\b(?:planned|will|predeclared|future|remain locked)\b|计划|将会|后续|未来', re.I),
}
CAPTION = re.compile(r'(?im)^[ \t]*(?:Table|Figure|Algorithm|表|图)[ \t]*[1-9]\d*(?!\d)')


def _study_name(name):
 from indexer.method_evidence import _kind,_fold
 kind=_kind(name);folded=_fold(name)
 if kind=='protected' or re.search(r'accuracy|score|epochs?|iterations?|millions?|seconds?|mib|gib',folded):return False
 if kind=='blocked' and not re.fullmatch(r'(?:[0-9ivxlcdm]+)?(?:main|empirical|quantitative|qualitative|additional)?results?|实验结果',folded):return False
 return bool(STUDY.search(folded))


def scope_request(query):
 from indexer.question_coverage import method_question
 from indexer.search import _WANTS_MORE, _WANTS_REFERENCES
 return (isinstance(query,str) and len(query)<=6000 and method_question(query) and
         bool(REQUEST.search(query)) and not _WANTS_MORE.search(query) and
         not _WANTS_REFERENCES.search(query) and not re.search(r'提示词|system\s+prompt|prompt\s+template',query,re.I))


def _plain(text):
 from core.scientific_text import literal_ranges
 masked=list(text)
 for a,b in literal_ranges(text):masked[a:b]=' '*(b-a)
 return ''.join(masked)


def _cues(text):
 return [key for key,p in CUES.items() if p.search(_plain(text))]


def supplement_validation_scope(retriever,query,hits,paper_scope,section='',exclude_chunks=(),limit=4,text_limit=2400):
 """显式单篇方法+现实验证问，默认阅读预算外最多补两个原字窗，分别核对完成对象与外部范围。"""
 from indexer.search import _scope_ids
 from indexer.method_evidence import _bad,_markers,_kind,_fold
 if (not isinstance(hits,list) or any(not isinstance(h,dict) or not isinstance(h.get('text') or '',str) for h in hits) or
     type(limit) is not int or type(text_limit) is not int or len(hits)>limit):
  return hits,{}
 try:scopes=_scope_ids(paper_scope)
 except (ValueError,TypeError):return hits,{}
 if (len(scopes)!=1 or section or limit<4 or limit>=16 or text_limit<2400 or
     not scope_request(query) or not hits or
     any(str(h.get('paper_id'))!=str(scopes[0]) for h in hits)):
  return hits,{}
 status=dict(state='not_located',basis='bounded_study_heading_and_scope_wording',
             requested_cues=['completion_status','validation_object','external_evaluation'],candidate_cues=[],
             missing_cues=['completion_status','validation_object','external_evaluation'],supplemental_chunks=[],
             scanned_chunks=0,stop='',meaning_verified=False)
 def actual(h):
  raw=h.get('text') or '';ex=h.get('formula_excerpt') or h.get('parameter_excerpt') or h.get('method_excerpt') or h.get('study_excerpt')
  if ex:
   a,b=ex.get('start'),ex.get('end')
   return raw[a:b] if type(a) is int and type(b) is int and 0<=a<b<=len(raw) else ''
  return raw[:text_limit]
 already={cue for h in hits for cue in _cues(actual(h))}
 def finish(chosen,state):
  found={cue for h in chosen for cue in _cues(actual(h))}
  status.update(state=state,candidate_cues=[k for k in CUES if k in found],
                missing_cues=[k for k in status['requested_cues'] if k not in found])
  return chosen,status
 if set(status['requested_cues'])<=already:return finish(hits,'already_present')
 try:
  excluded={int(x) for x in exclude_chunks or ()};seen={h.get('chunk_id') for h in hits}
  with closing(sqlite3.connect(Path(retriever.db_path).resolve().as_uri()+'?mode=ro',uri=True,timeout=.5)) as con:
   con.create_function('prefix_text',2,lambda value,cap:(value or '')[:cap])
   con.create_function('source_chars',1,lambda value:len(value or ''))
   rows=con.execute('SELECT c.id,c.paper_id,c.seq,c.section,prefix_text(c.text,?),source_chars(c.text),p.title FROM chunks c LEFT JOIN papers p ON p.id=c.paper_id WHERE c.paper_id=? ORDER BY c.seq,c.id LIMIT ?',
                    (MAX_TEXT_CHARS,scopes[0],MAX_ROWS+1)).fetchall()
  if len(rows)>MAX_ROWS:status['stop']='row_limit'
  counts={}
  for row in rows:counts[row[2]]=counts.get(row[2],0)+1
  active=None;root='';prev=None;last_sec=None;chars=0;candidates=[]
  from core.scientific_text import safe_math_window,math_regions,literal_ranges
  for cid,pid,seq,sec,raw,length,title in rows[:MAX_ROWS]:
   if type(seq) is not int or prev is None or seq!=prev+1 or counts.get(seq)!=1 or counts.get(prev)!=1:
    active=None;root=''
   prev=seq
   raw=raw or '';chars+=len(raw)
   if chars>MAX_SCAN_CHARS:status['stop']='text_limit';break
   status['scanned_chunks']+=1
   if length>MAX_TEXT_CHARS:status['stop']=status['stop'] or 'chunk_limit'
   if sec!=last_sec:
    active=None;root='';last_sec=sec
    if _fold(sec)!=_fold(title) and _study_name(sec):
     active={'basis':'index_section_label','section':sec}
   reason=_bad(sec,raw)
   if cid in excluded or reason not in ('','related_work','title_or_short'):
    active=None;root='';continue
   spans=[];left=0
   for a,b,name in _markers(raw):
    if _fold(name)==_fold(title):continue
    if a>left:spans.append((left,a,active))
    literal=raw[a:b];number=re.match(r'\s*(\d+(?:\.\d+)*)',literal)
    top=bool(number and '.' not in number[1])
    if _kind(name) in ('blocked','protected') and not _study_name(name):
     active=None;root=''
    elif _study_name(name):
     active={'chunk_id':cid,'start':a,'end':b,'heading':literal,'basis':'literal_study_heading'}
     root=number[1].split('.')[0] if number else ''
    elif top or (number and root and number[1].split('.')[0]!=root):
     active=None;root=''
    left=a
   spans.append((left,len(raw),active))
   # 作者原句信号可沿唯一连续正文继承；不是实体/出处关系已认证。
   for a,b,anchor in spans:
    if anchor and re.search(r'\b(?:we|our)\b|我们|本文',_plain(raw[a:b]),re.I):anchor['_self_wording']=True
   joined=[]
   for a,b,anchor in spans:
    if not anchor:continue
    if joined and joined[-1][1]==a:
     old_a,_,old_anchor=joined.pop()
     if anchor.get('_self_wording'):old_anchor['_self_wording']=True
     joined.append((old_a,b,old_anchor))
    else:joined.append((a,b,anchor))
   for lower,upper,anchor in joined+[span for span in spans if span[2]]:
    # 图表字段不自动当作原文段落或已完成策略实验；在标题前保留对象说明。
    literals=literal_ranges(raw)
    captions=[m.start() for m in CAPTION.finditer(raw,lower,upper) if not any(a<=m.start()<b for a,b in literals)]
    upper=min([upper]+captions)
    if upper<=lower or len(raw[lower:upper].strip())<120:continue
    if reason=='related_work' and not anchor.get('_self_wording'):continue
    anchors=[lower]
    if upper-lower>text_limit:
     for cue in CUES.values():
      for match in list(cue.finditer(raw,lower,upper))[:4]:anchors.append(max(lower,match.start()-180))
    for a in anchors:
     a,b,diagnostic=safe_math_window(raw,a,min(upper,a+text_limit),text_limit,lower=lower,upper=upper,regions=math_regions(raw))
     cues=_cues(raw[a:b])
     if not cues:continue
     rank=('validation_object' in cues,'completion_status' in cues,
           bool(re.search(r'results?|结果',anchor.get('heading') or anchor.get('section') or '',re.I)),
           len(set(cues)-already),len(cues),-seq,-a)
     h=dict(chunk_id=cid,paper_id=pid,title=title or '',section=sec or '',text=raw,score=None,
            score_basis='validation_scope',match='structure',source='chunks',study_role='validation_scope',
            study_excerpt={'start':a,'end':b,'original_chars':length},study_formula_window=diagnostic,
            study_basis='literal_study_after_stale_related_label' if reason=='related_work' else 'study_scope_wording',
            study_heading={k:v for k,v in anchor.items() if not k.startswith('_')},study_section_boundary={'reason':'literal_study_after_stale_related_label'} if reason=='related_work' else {})
     if cid not in seen and set(cues)-already:
      candidates.append((rank,h,cues))
      # 外部事件的候选从其所在原句开始，避免把跨块的“planned”限定留在前块。
      if 'event_evidence' in cues:
       m=CUES['event_evidence'].search(raw,a,b)
       if m:
        edges=[x.end() for x in re.finditer(r'[.。!?！？][ \t\r\n]+(?=[A-Z\u4e00-\u9fff])',raw[a:m.start()])]
        start=a+(max(edges) if edges else 0)
        if start>a:
         start,end,dg=safe_math_window(raw,start,b,text_limit,lower=start,upper=upper,regions=math_regions(raw))
         excerpt=dict(start=start,end=end,original_chars=length)
         narrowed=dict(h,study_excerpt=excerpt,study_formula_window=dg)
         narrow_cues=_cues(raw[start:end])
         candidates.append((rank,narrowed,narrow_cues))
  if not candidates:return finish(hits,'not_located')
  chosen=list(hits)
  for slot in range(min(2,16-limit)):
   found={cue for h in chosen for cue in _cues(actual(h))}
   missing=set(status['requested_cues'])-found
   if not missing:break
   pool=[item for item in candidates if item[1]['chunk_id'] not in seen and set(item[2])&missing]
   if not pool:break
   if 'validation_object' in missing or 'completion_status' in missing:
    best=max(pool,key=lambda item:item[0])[1]
   else:
    best=max(pool,key=lambda item:('event_evidence' in item[2],'planned_evaluation' in item[2],
                 -len(actual(item[1])),len(list(CUES['external_evaluation'].finditer(actual(item[1])))),item[0]))[1]
    best=dict(best,study_role='external_validation_scope')
   chosen.append(best);seen.add(best['chunk_id']);status['supplemental_chunks'].append(best['chunk_id'])
  return finish(chosen,'used' if status['supplemental_chunks'] else 'not_located')
 except (sqlite3.Error,OSError,ValueError,TypeError,AttributeError):
  status.update(state='unavailable',stop='unavailable');return hits,status
