"""方法可行性断言的有限字面回看；不判语义支持，不改原答。"""
import re
from app.backend.citation_audit import _prose, _number

MAX_TEXT=64000
MAX_ENTRIES=16
MAX_SOURCES=16
MAX_SOURCE=6000
MAX_TOTAL=48000
SCOPE='仅定位明确不可行操作的回复字词、同句编号和对应保存片段中的同类字面线索；不认证对象对应、否定范围、条件或语义支持。未触发不代表回答正确，片段未定位不代表论文没有。'
# 仅识别显式采样对象，不解析公式或推断其可行性。
_SAMPLING_TARGET = r'(?:\$(?![ \t]*\$)[^$\n。!?！？;；]{1,128}\$|\\\((?![ \t]*\\\))[^\n。!?！？;；]{1,128}?\\\)|[A-Za-z][A-Za-z0-9_]{0,30}(?:\^?\*)?)'
_PATTERNS={
 'sampling':re.compile(r'(?:无法|不能|不可)(?:被)?(?:直接)?采样|(?i:cannot|can not|can[’\']t)(?:\s+be)?(?:\s+directly)?\s+sample[d]?\b|(?i:impossible)\s+to\s+sample\b'
  + r'|(?:无法|不能|不可)(?:直接)?[ \t]*从[ \t]*' + _SAMPLING_TARGET + r'[ \t]*(?:直接)?采样'),
 'solving':re.compile(r'(?:无法|不能|不可)(?:被)?(?:直接)?求解|(?i:cannot|can not|can[’\']t)(?:\s+be)?(?:\s+directly)?\s+solv(?:e|ed)\b|(?i:impossible)\s+to\s+solve\b'),
 'computing':re.compile(r'(?:无法|不能|不可)(?:被)?(?:直接)?计算|(?i:cannot|can not|can[’\']t)(?:\s+be)?(?:\s+directly)?\s+comput(?:e|ed)\b|(?i:impossible)\s+to\s+compute\b'),
}
_QUALIFIED=re.compile(r'不能.{0,12}(?:断言|证明|确认|确定|推断)|(?:未|不|尚未|无法)(?:说明|交代|证实|确认|确定)|(?:证据|片段|原文).{0,12}(?:不足|未说明|未交代)|(?i:not enough|insufficient|not established|cannot conclude|cannot confirm|unclear|not stated)')


def unavailable():
 return dict(version=1,status='unavailable',coverage='unknown',scope=SCOPE,entries=[],attention=None,length=None,reason='方法断言回看不可用，状态未知')


def review(text,sources,question,scoped):
 from indexer.question_coverage import method_question
 if scoped is not True or not isinstance(question,str) or len(question)>2000 or not method_question(question):return None
 if not isinstance(sources,list) or not any(isinstance(s,dict) and isinstance(s.get('method_roles'),list) and 'procedure' in s['method_roles'] for s in sources):return None
 if not isinstance(text,str) or len(sources)>MAX_SOURCES:return unavailable()
 ids=[s.get('paper_id') if isinstance(s,dict) else None for s in sources]
 if any(not isinstance(pid,str) or not pid.strip() for pid in ids) or len(set(ids))!=1:return unavailable()
 from app.backend.paper_answer_policy import _limit
 limit=_limit(question);length=dict(saved_characters=len(text),requested_max=limit,count_unit='unicode_codepoints_in_saved_reply',generation_completeness_verified=False)
 length['state']='not_requested' if limit is None else 'over_limit' if len(text)>limit else 'within_saved_limit'
 limited=len(text)>MAX_TEXT;masked=_prose(text[:MAX_TEXT]);groups={}
 for source in sources:
  n=_number(source.get('n'))
  if n is not None:groups.setdefault(n,[]).append(source)
 corpus={};used=0
 for n,rows in groups.items():
  if len(rows)!=1:continue
  raw=rows[0].get('snippet')
  if not isinstance(raw,str) or not raw.strip() or rows[0].get('evidence_origin')=='summary_or_note':continue
  cap=min(MAX_SOURCE,max(0,MAX_TOTAL-used));used+=min(len(raw),cap)
  corpus[n]=(raw[:cap],cap<len(raw))
  limited |= cap<len(raw)
 entries=[];omitted=0
 for sentence in re.finditer(r'[^。!?！？;；\n]+[。!?！？;；]?',masked):
  body=sentence[0]
  if body.rstrip().endswith(('?','？')) or _QUALIFIED.search(body):continue
  cited=[]
  for marker in re.finditer(r'\[([0-9]{1,9}(?:[ ,，、]+[0-9]{1,9}){0,7})\]',body):
   cited.extend(_number(v) for v in re.findall(r'[0-9]+',marker[1]))
  cited=list(dict.fromkeys(n for n in cited if n is not None))[:8]
  for topic,pattern in _PATTERNS.items():
   for found in pattern.finditer(body):
    start=sentence.start()+found.start();end=sentence.start()+found.end();checks=[]
    if masked[start:end]!=text[start:end]:continue  # 不能跨被遮掉的代码/链接拼接操作断言。
    if re.search(r'(?:不|并非)(?:意味着|代表|等于)[ *_\t]*$',body[max(0,found.start()-64):found.start()]):continue
    if len(entries)>=MAX_ENTRIES:omitted+=1;limited=True;continue
    for n in cited:
     item=corpus.get(n);row=groups.get(n,[])
     if len(row)!=1 or item is None:checks.append(dict(n=n,state='unknown',candidates=[],reason='编号重复、缺失或可读原文不足，状态未知'));continue
     raw,clipped=item;matches=[]
     masked_raw=_prose(raw)
     for match in pattern.finditer(masked_raw):
      if masked_raw[match.start():match.end()]!=raw[match.start():match.end()]:continue
      matches.append(dict(source_span=list(match.span()),raw=raw[match.start():match.end()]))
      if len(matches)>=2:break
     state='literal_candidate' if matches else 'unknown' if clipped else 'not_located'
     reason='找到同类字面线索，具体对象与条件仍需核对' if matches else '片段受限，未定位状态未知' if clipped else '该编号保存片段未定位同类字面线索，不代表论文没有或论断已判错'
     checks.append(dict(n=n,state=state,candidates=matches,reason=reason))
    entries.append(dict(span=[start,end],claim=text[start:end],topic=topic,cited_numbers=cited,source_checks=checks,state='needs_review',association='仅同句编号线索，不代填引用或认证支持'))
 return dict(version=1,status='needs_review' if entries or length['state']=='over_limit' else 'not_checked',coverage='partial' if limited else 'bounded',scope=SCOPE,entries=entries,attention=len(entries),length=length,omitted=omitted,reason='未触发本规则，其它方法论断未核对' if not entries else '')


def review_for_reply(text,sources,question='',scoped=False):
 try:
  report=review(text,sources,question,scoped)
  if isinstance(report,dict) and report.get('status') in ('needs_review','not_checked'):
   try:report['binding']=_binding(report,text,sources)
   except (TypeError,ValueError,OverflowError,RecursionError):report['binding']=None
  return report
 except Exception:return unavailable()


# 指纹只检测保存内容漂移，不是签名、来源真实性或科学支持认证。
_BIND_FIELDS=('n','paper_id','chunk_id','url','evidence_origin','method_roles','snippet')
_MAX_BIND_CHARS=1_000_000


def _digest(value):
 import hashlib,json
 raw=json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
 if len(raw)>_MAX_BIND_CHARS:raise ValueError('binding budget')
 return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _binding(report,text,sources):
 if not isinstance(text,str) or len(text)>_MAX_BIND_CHARS or not isinstance(sources,list) or not 1<=len(sources)<=MAX_SOURCES or any(not isinstance(s,dict) for s in sources):return None
 projection=[{k:s.get(k) for k in _BIND_FIELDS} for s in sources]
 # 新字段只供严格历史导出；不改旧报告，也不额外保存整段原文。
 payload={k:v for k,v in report.items() if k!='binding'}
 return dict(version=1,algorithm='sha256_json_utf8',reply=_digest(text),sources=_digest(projection),report=_digest(payload))


def bound_report(report,text,sources):
 """只重绑保存记录，不再次运行字面规则、当前提示或模型。"""
 try:return _bound_report(report,text,sources)
 except (TypeError,ValueError,KeyError,OverflowError,RecursionError):return None


def _bound_report(report,text,sources):
 if not isinstance(report,dict) or type(report.get('version')) is not int or report['version']!=1 or report.get('status') not in ('needs_review','not_checked') or report.get('coverage') not in ('bounded','partial') or report.get('scope')!=SCOPE:return None
 binding=report.get('binding')
 if not isinstance(binding,dict) or type(binding.get('version')) is not int or binding['version']!=1 or binding!=_binding(report,text,sources):return None
 entries=report.get('entries');length=report.get('length')
 if not isinstance(entries,list) or len(entries)>MAX_ENTRIES or type(report.get('attention')) is not int or report['attention']!=len(entries):return None
 if type(report.get('omitted')) is not int or report['omitted']<0 or (report['omitted'] and report['coverage']!='partial'):return None
 if not isinstance(length,dict) or type(length.get('saved_characters')) is not int or length['saved_characters']!=len(text) or length.get('count_unit')!='unicode_codepoints_in_saved_reply' or length.get('generation_completeness_verified') is not False:return None
 limit=length.get('requested_max')
 if limit is None:
  if length.get('state')!='not_requested':return None
 elif type(limit) is not int or not 50<=limit<=4000 or length.get('state')!=('over_limit' if len(text)>limit else 'within_saved_limit'):return None
 if (report['status']=='needs_review')!=bool(entries or length['state']=='over_limit'):return None
 def span(raw,pair,value):
  return isinstance(raw,str) and isinstance(pair,list) and len(pair)==2 and all(type(n) is int for n in pair) and 0<=pair[0]<pair[1]<=len(raw) and raw[slice(*pair)]==value
 groups={}
 for source in sources:
  n=_number(source.get('n'))
  if n is not None:groups.setdefault(n,[]).append(source)
 for entry in entries:
  if not isinstance(entry,dict) or entry.get('topic') not in _PATTERNS or entry.get('state')!='needs_review' or not span(text,entry.get('span'),entry.get('claim')):return None
  cited=entry.get('cited_numbers');checks=entry.get('source_checks')
  if not isinstance(cited,list) or len(cited)>8 or any(type(n) is not int or not 0<n<1e9 for n in cited) or len(cited)!=len(set(cited)) or not isinstance(checks,list) or len(checks)!=len(cited) or [c.get('n') if isinstance(c,dict) else None for c in checks]!=cited:return None
  for check in checks:
   state=check.get('state');candidates=check.get('candidates')
   if type(check.get('n')) is not int or state not in ('literal_candidate','not_located','unknown') or not isinstance(candidates,list) or len(candidates)>2:return None
   if state=='literal_candidate':
    rows=groups.get(check['n'],[])
    if len(rows)!=1 or rows[0].get('evidence_origin')=='summary_or_note' or not candidates:return None
    if any(not isinstance(c,dict) or not span(rows[0].get('snippet'),c.get('source_span'),c.get('raw')) for c in candidates):return None
   elif candidates:return None
 return report
