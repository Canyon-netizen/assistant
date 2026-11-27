"""回答与同句所引原文的有限限定词差异；只提示原字回看，不判科学错误。"""
import re

from core.scientific_text import literal_ranges
from core.citation_groups import numeric_markers
from app.backend.citation_audit import _prose, _number, is_title_only
from app.backend.method_focus import _sentences

MAX_TEXT, MAX_SOURCES, MAX_SOURCE, MAX_TOTAL, MAX_ENTRIES = 64000,16,6000,48000,16
SCOPE = '仅回看梯度/价值函数表述与同句引用中的task/learned字面限定；可能未保留限定不证明语义错误，同义表述和适用范围仍需核对，未触发不代表回答正确。'
_RULES = {
 # 否定式只作为零梯度字面候选；无梯度优化/算法等复合术语不按此解释。
 'task_gradient': (
  re.compile(
   '不(?:再)?(?:提供|产生|贡献)(?:任何)?梯度(?![ \\t]*(?:信号)?(?:下降|法|算法|方法|优化|估计))(?:信号)?'
   '|梯度(?:为|是|等于)?(?:零|0)|(?:零|0)梯度|(?:无|没有)(?:任何)?梯度(?![ \\t]*(?:信号)?(?:下降|法|算法|方法|优化|估计))(?:信号)?|(?i:\\b(?:gradient\\w*\\s+(?:is\\s+|are\\s+|equals?\\s+)?(?:zero|0)|zero\\s+gradient\\w*)\\b)'
   '|(?i:(?<![A-Za-z0-9_])(?:(?:does|do)\\s+not\\s+(?:provide|produce|supply|contribute)\\s+(?:any\\s+)?|(?:provides?|produces?|suppl(?:y|ies)|contributes?)\\s+no\\s+)gradients?(?![ \\t-]*(?:descent|based|estimat\\w*|optim\\w*|methods?|algorithms?))\\b)'
  ),
  re.compile(r'(?i:\bno\s+task\s+gradients?\b|\btask\s+gradients?\s+(?:(?:is|are)\s+)?zero\b)|(?:无|没有)任务梯度|任务梯度(?:为|是)?零'),
  re.compile(r'任务.{0,8}梯度|\btask\s+gradient',re.I)),
 'learned_value': (
  re.compile(r'(?:无|没有|不使用)(?:(?:独立|单独|额外)(?:的)?\s*)?价值函数|(?i:\b(?:no|without|does\s+not\s+(?:use|have))\s+(?:an?\s+)?(?:(?:independent|separate|additional)\s+)?value\s+function\b)'),
  re.compile(r'(?i:\b(?:without|no)\s+(?:a\s+)?learned\s+value\s+function\b)|(?:无|没有|不使用)(?:学习|学得|训练的)价值函数'),
  re.compile(r'(?:学习|学得|训练).{0,8}价值函数|\blearned\s+value\s+function',re.I)),
}
_QUALIFIED=re.compile(r'(?:没有|无)证据(?:能)?(?:说明|证明|确认|表明)|不能.{0,12}(?:断言|证明|确认|确定|推断)|(?:未|不|尚未|无法)(?:说明|交代|证实|确认|确定)|(?:证据|片段|原文).{0,12}(?:不足|未说明|未交代)|(?i:not enough|insufficient|not established|cannot conclude|cannot confirm|unclear|not stated)')


def unavailable():
 return dict(version=1,status='unavailable',coverage='unknown',scope=SCOPE,entries=[],attention=None,reply_chars=None,meaning_verified=False)


def _candidates(raw,pattern):
 masked=_prose(raw);protected=literal_ranges(raw);out=[]
 for start,end in _sentences(raw):
  if not 8<=end-start<=900 or any(a<end and b>start for a,b in protected):continue
  if pattern.search(masked[start:end]):
   out.append(dict(source_span=[start,end],raw=raw[start:end]))
   if len(out)==2:break
 return out


def review(text,sources):
 if not isinstance(text,str) or not isinstance(sources,list) or not 1<=len(sources)<=MAX_SOURCES or any(not isinstance(s,dict) for s in sources):return unavailable()
 ids=[s.get('paper_id') for s in sources]
 if any(not isinstance(pid,str) or not pid.strip() for pid in ids) or len(set(ids))!=1:return unavailable()
 limited=len(text)>MAX_TEXT;masked=_prose(text[:MAX_TEXT]);groups={};corpus={};used=0
 for source in sources:
  n=_number(source.get('n'))
  if n is not None:groups.setdefault(n,[]).append(source)
 for n,rows in groups.items():
  if len(rows)!=1:continue
  source=rows[0];raw=source.get('snippet')
  if not isinstance(raw,str) or not raw.strip() or source.get('evidence_origin')=='summary_or_note' or is_title_only(source) or re.search(r'references|bibliography|参考文献',str(source.get('section','')),re.I):continue
  cap=min(MAX_SOURCE,max(0,MAX_TOTAL-used));used+=min(len(raw),cap);limited|=len(raw)>cap
  corpus[n]=(raw[:cap],len(raw)>cap)
 entries=[];omitted=0
 # 分号保留在同句内，引用可能位于后一个分句；不能跨换行借用编号。
 for sentence in re.finditer(r'[^。!?！？\n]+[。!?！？]?',masked):
  body=sentence[0];a,b=sentence.span()
  if len(body)>1000:
   limited=True;continue
  if body.rstrip().endswith(('?','？')) or _QUALIFIED.search(body):continue
  markers=numeric_markers(body)
  if any(m['reason'] for m in markers):continue
  cited=sorted({n for m in markers for n in m['numbers']})[:8]
  for kind,(reply_pattern,source_pattern,kept) in _RULES.items():
   for found in reply_pattern.finditer(body):
    if any(k.start()<found.end() and k.end()>found.start() for k in kept.finditer(body)):continue
    if re.search(r'(?:并非|不是|不意味着|不代表|不等于|不能说)[^。;；]{0,16}$|(?i:does not mean|not)[^.;]{0,16}$',body[max(0,found.start()-32):found.start()]):continue
    checks=[]
    for n in cited:
     item=corpus.get(n)
     if item is None:checks.append(dict(n=n,state='unknown',candidates=[]));continue
     raw,clipped=item;candidates=_candidates(raw,source_pattern)
     check=dict(n=n,state='literal_candidate' if candidates else 'unknown' if clipped else 'not_located',candidates=candidates)
     if candidates:check['source_identity']={k:groups[n][0].get(k) for k in ('paper_id','chunk_id')}
     checks.append(check)
    # 只在所引片段确有这种限定原句时提示差异，不用其它来源代填。
    if not any(c['state']=='literal_candidate' for c in checks):continue
    if len(entries)>=MAX_ENTRIES:limited=True;omitted+=1;continue
    start,end=a+found.start(),a+found.end()
    entries.append(dict(kind=kind,span=[start,end],claim=text[start:end],context_span=[a,b],context=text[a:b],cited_numbers=cited,source_checks=checks,meaning_verified=False))
 return dict(version=1,status='needs_review' if entries else 'not_checked',coverage='partial' if limited else 'bounded',scope=SCOPE,reply_chars=len(text),entries=entries,attention=len(entries),meaning_verified=False,omitted=omitted)


def review_for_reply(text,sources):
 try:return review(text,sources)
 except Exception:return unavailable()


def bound_entries(report,text,sources):
 """历史/导出仅使用能再次绑定该回复和原片段的条目；不重算老回复。"""
 if not isinstance(report,dict) or type(report.get('version')) is not int or report.get('version')!=1 or report.get('status') not in ('needs_review','not_checked') or report.get('coverage') not in ('bounded','partial') or report.get('meaning_verified') is not False or not isinstance(text,str) or report.get('reply_chars')!=len(text):return None
 entries=report.get('entries')
 if not isinstance(entries,list) or len(entries)>MAX_ENTRIES or type(report.get('attention')) is not int or report['attention']!=len(entries):return None
 if not isinstance(sources,list) or not 1<=len(sources)<=MAX_SOURCES or any(not isinstance(s,dict) for s in sources):return None
 ids=[s.get('paper_id') for s in sources]
 if any(not isinstance(pid,str) or not pid.strip() for pid in ids) or len(set(ids))!=1:return None
 groups={}
 for s in sources:
  if isinstance(s,dict) and type(s.get('n')) is int:groups.setdefault(s['n'],[]).append(s)
 def span(raw,pair,value,cap):
  return isinstance(raw,str) and isinstance(pair,list) and len(pair)==2 and all(type(n) is int for n in pair) and 0<=pair[0]<pair[1]<=len(raw) and pair[1]-pair[0]<=cap and raw[pair[0]:pair[1]]==value
 for e in entries:
  if not isinstance(e,dict) or e.get('kind') not in _RULES or e.get('meaning_verified') is not False or not span(text,e.get('span'),e.get('claim'),1000) or not span(text,e.get('context_span'),e.get('context'),1000):return None
  if not (e['context_span'][0]<=e['span'][0]<e['span'][1]<=e['context_span'][1]):return None
  cited=e.get('cited_numbers');checks=e.get('source_checks')
  if not isinstance(cited,list) or not 1<=len(cited)<=8 or any(type(n) is not int or not 0<n<1e9 for n in cited) or len(set(cited))!=len(cited) or not isinstance(checks,list) or len(checks)!=len(cited) or [c.get('n') if isinstance(c,dict) else None for c in checks]!=cited:return None
  actual=sorted({n for m in numeric_markers(_prose(e['context'])) if not m['reason'] for n in m['numbers']})[:8]
  if cited!=actual:return None
  found=False
  for check in checks:
   if check.get('state') not in ('literal_candidate','not_located','unknown') or not isinstance(check.get('candidates'),list) or len(check['candidates'])>2:return None
   if check['state']=='literal_candidate':
    rows=groups.get(check['n'],[])
    if len(rows)!=1 or rows[0].get('evidence_origin')=='summary_or_note' or not check['candidates']:return None
    if check.get('source_identity')!={k:rows[0].get(k) for k in ('paper_id','chunk_id')}:return None
    raw=rows[0].get('snippet')
    if any(not isinstance(c,dict) or not span(raw,c.get('source_span'),c.get('raw'),900) for c in check['candidates']):return None
    found=True
   elif check['candidates']:return None
  if not found:return None
 if (report['status']=='needs_review')!=bool(entries):return None
 return entries
