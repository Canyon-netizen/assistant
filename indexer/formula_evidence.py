"""单篇数学表达式候选查找；不验证原式完整性、推导或模型理解。"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import math
from pathlib import Path
import re
import sqlite3

from core.scientific_text import math_regions, literal_ranges, safe_math_window

MAX_ROWS = 512
MAX_TEXT_CHARS = 24000
MAX_SCAN_CHARS = 2_000_000
MAX_SPANS = 64
MAX_WINDOWS = 256
MAX_TERMS = 12
_INTENT = re.compile(r'公式|原式|方程|等式|数学表达|表达式|推导|\b(?:formula|equations?|derive|derivation)\b',re.I)
_NEGATED = re.compile(r'(?:不要|无需|不必)(?:查找|检索|搜索|解释)?(?:这些|这个)?(?:公式|原式)|'
                      r"\b(?:do not|don't)\s+(?:search|find|look up|explain)\s+(?:the\s+)?(?:formula|equations?|eqs?\.?)",re.I)
_DEFINE = re.compile(r'定义|原式|由.{0,16}(?:输入|得到|组成)|\b(?:define|defined|inputs?|computed?)\b',re.I)
_WORD = re.compile(r'(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]{1,31}(?![A-Za-z0-9_])')
_STOP = set(('the a an of to in for on at by with from and or what which how why does do is are '
             'was were be been being please explain describe define according paper article text '
             'original equation equations formula formulas derivation derive meaning term terms '
             'this that these those its it as not no can could should would may will has have '
             'had use uses using get all any key new old into between relation input inputs').split())
_GREEK = dict(zip('αβγδζηθικλμνξπρστφχψω',
                 ('alpha','beta','gamma','delta','zeta','eta','theta','iota','kappa','lambda',
                  'mu','nu','xi','pi','rho','sigma','tau','phi','chi','psi','omega')))
_CUE = re.compile(r'[∑∏∈≤≥≠⊙]|[α-ωΑ-Ω]|\\(?:frac|sum|prod|arg|math\w*|mathrm|tanh|exp|log|alpha|beta|gamma|delta|lambda|mu|sigma|tau|theta|phi|pi|rho)(?![A-Za-z])|'
                  r'[A-Za-z][A-Za-z0-9_]*\s*\([^\n)]{0,120}\)')
_PARAM = re.compile(r'默认|参数|batch|learning rate|设置|数值',re.I)


@dataclass(frozen=True)
class FormulaHint:
    start: int
    end: int
    kind: str


def formula_requests(questions: list[str],title: str = '') -> list[dict]:
    """明确公式意图及原词；引号/函数名/希腊符号要求实际出现在候选窗中。"""
    global_intent = any(isinstance(q,str) and len(q)<=6000 and _INTENT.search(q) and not _NEGATED.search(q) for q in questions[:3])
    title_words = {m.group().casefold() for m in _WORD.finditer(title)}
    requests = []
    for index,q in enumerate(questions[:3],1):
        if not isinstance(q,str) or len(q)>6000 or _NEGATED.search(q):
            continue
        from indexer._numbered_formula import _numbers
        numbers,limited=_numbers(q)
        if not _INTENT.search(q) and not numbers and not (global_intent and not _PARAM.search(q) and
                                         re.search(r'[α-ωΑ-Ω]|[A-Za-z]\w*\s*\(',q)):
            continue
        terms = list(dict.fromkeys(m.group() for m in _WORD.finditer(q)
                    if m.group().casefold() not in _STOP | title_words))[:MAX_TERMS]
        required = list(dict.fromkeys(re.findall(r'`([A-Za-z][A-Za-z0-9_]{0,31})`',q)+
                    re.findall(r'(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_]*)\s*\(',q)+
                    re.findall(r'[α-ωΑ-Ω](?:_?[A-Za-z0-9]+)?',q)))[:MAX_TERMS]
        required += [t for t in terms if t.islower() and len(t)<=3 and t not in required]
        terms = list(dict.fromkeys(required+terms))[:MAX_TERMS]
        requests.append({'question':index,'terms':terms,'required_terms':required[:MAX_TERMS],
                         **({'equation_numbers':numbers,'equation_request_limited':limited} if numbers else {}),
                         'role':'definition' if _DEFINE.search(q) or re.search(r'[A-Za-z]\w*\s*\(',q) else 'expression'})
    return requests


def _present(text: str,term: str) -> bool:
    if term and term[0] in _GREEK:
        suffix=term[1:].lstrip('_')
        tail=(r'\s*_?\s*\{?'+re.escape(suffix)+r'\}?') if suffix else ''
        pattern='(?:'+re.escape(term[0])+r'|\\'+_GREEK[term[0]]+')'+tail+r'(?![A-Za-z0-9_])'
        return bool(re.search(pattern,text))
    return bool(re.search(r'(?<![A-Za-z0-9_])'+re.escape(term)+r'(?![A-Za-z0-9_])',text,re.I))


def formula_hints(text: str) -> tuple[list[FormulaHint],bool]:
    """明确区域或带关系符的表达式线索；未标记的行不能当作完整公式。"""
    ranges = math_regions(text)
    literals = literal_ranges(text)
    hints = [FormulaHint(r.start,r.end,'marked_math') for r in ranges
             if re.search(r'[=≤≥≠]|\\(?:frac|sum|prod)\b',text[r.start:r.end])]
    position = 0
    for line in text.splitlines(keepends=True):
        end = position+len(line)
        if ('=' in line or any(c in line for c in '≤≥≠')) and _CUE.search(line):
            if not any(a<=position<b or position<=a<end for a,b in literals) and not any(
                    r.start<end and r.end>position for r in ranges):
                hints.append(FormulaHint(position,end,'unmarked_expression_hint'))
        position = end
    hints = sorted(set(hints),key=lambda h:(h.start,h.end))
    return hints[:MAX_SPANS],len(hints)>MAX_SPANS


def window_description(text: str,left: int,right: int,request: dict) -> dict | None:
    if request.get('equation_numbers'):
        from indexer._numbered_formula import _number_description
        return _number_description(text,left,right,request)
    body=text[left:right]
    if not body or any(not _present(body,t) for t in request['required_terms']):
        return None
    hints,_=formula_hints(body)
    if not hints:
        return None
    expression_terms=[t for t in request['terms'] if any(_present(body[h.start:h.end],t) for h in hints)]
    if any(t not in expression_terms for t in request['required_terms']):
        return None
    definitions=[t for t in expression_terms if re.search(
        r'(?<![A-Za-z0-9_])'+re.escape(t)+r'(?:\s*\([^\n)]{0,120}\))?\s*=',body)]
    matched=[t for t in request['terms'] if _present(body,t)]
    return {'question':request['question'],'matched_terms':matched,'expression_terms':expression_terms,'definition_terms':definitions,
            'hint_kinds':sorted({h.kind for h in hints})}


def find_formula_evidence(retriever,questions,paper_scope,section='',exclude_chunks=(),
                          text_limit=2400,qvecs=None):
    """只读有限单篇扫描，复用已取得向量，离线只给有原词的数学候选。"""
    from indexer.search import _scope_ids,_embedding_scope_clause,is_reference_section,_cosine,_unpack,_embed_codec
    from indexer.parameter_evidence import excerpt_origin
    if len(_scope_ids(paper_scope))!=1 or is_reference_section(section):
        return [],{}
    requests=formula_requests(questions)
    if not requests:
        return [],{}
    qvecs=qvecs or {}
    status={'state':'complete','requested':requests,'candidate_questions':[],
            'missing_questions':[r['question'] for r in requests],'scanned_chunks':0,
            'math_hint_chunks':0,'scanned_chars':0,'semantic_comparisons':0,'semantic_reranked':False,'stop':''}
    candidates=[];number_candidates=[];windows=0
    from indexer._numbered_formula import _number_windows,_unique_candidates
    try:
        clause,args=_embedding_scope_clause(paper_scope,section,exclude_chunks)
        clause=clause.replace('chunk_id IN','c.id IN',1)
        with closing(sqlite3.connect(Path(retriever.db_path).resolve().as_uri()+'?mode=ro',uri=True,timeout=.2)) as conn:
            conn.create_function('prefix_text',2,lambda value,cap:(value or '')[:cap])
            conn.create_function('source_chars',1,lambda value:len(value or ''))
            title=conn.execute('SELECT title FROM papers WHERE id=?',(_scope_ids(paper_scope)[0],)).fetchone()
            requests=formula_requests(questions,title[0] or '' if title else '')
            status['requested']=requests
            rows=conn.execute('SELECT c.id,c.section,prefix_text(c.text,?),source_chars(c.text),'
                              'e.dim,substr(e.vector,1,65537) FROM chunks c '
                              'LEFT JOIN embeddings e ON e.chunk_id=c.id AND e.model=? '
                              'WHERE 1=1'+clause+' ORDER BY c.seq,c.id LIMIT ?',
                              (MAX_TEXT_CHARS,retriever.embed_model,*args,MAX_ROWS+1))
            for cid,sec,text,length,dim,blob in rows:
                if status['scanned_chunks']>=MAX_ROWS or status['scanned_chars']+len(text or '')>MAX_SCAN_CHARS:
                    status.update(state='partial',stop='scan_limit');break
                status['scanned_chunks']+=1;status['scanned_chars']+=len(text or '')
                if not isinstance(text,str):
                    status.update(state='partial',stop='invalid_text');continue
                if length>MAX_TEXT_CHARS:
                    status.update(state='partial',stop='scan_limit')
                if is_reference_section(sec) or excerpt_origin(sec,text)=='summary_or_note':
                    continue
                for numbered in _number_windows(text,{n for req in requests for n in req.get('equation_numbers',[])},max(1,int(text_limit))):
                    if windows>=MAX_WINDOWS:status.update(state='partial',stop='window_limit');break
                    windows+=1
                    for request in requests:
                        if numbered['number'] not in request.get('equation_numbers',[]):continue
                        description=window_description(text,numbered['left'],numbered['right'],request)
                        if description:number_candidates.append(dict(cid=cid,left=numbered['left'],right=numbered['right'],
                            description=description,basis='literal_numbered_expression',cosine=0.,window=numbered['window'],prefix=text,
                            equation_number=numbered['number'],expression_key=numbered['expression_key']))
                hints,limited=formula_hints(text)
                if limited:status.update(state='partial',stop='hint_limit')
                if not hints:continue
                status['math_hint_chunks']+=1
                regions=math_regions(text)
                for request in requests:
                    if request.get('equation_numbers'):continue
                    qvec=qvecs.get(request['question']);cosine=None
                    if qvec and dim==len(qvec) and len(qvec)<=8192 and isinstance(blob,bytes) and len(blob)<=65536 and _embed_codec.blob_matches_dim(blob,dim):
                        value=_cosine(qvec,_unpack(blob,dim))
                        if math.isfinite(value):status['semantic_comparisons']+=1
                        if math.isfinite(value) and value>0:
                            cosine=value;status['semantic_reranked']=True
                    for hint in hints:
                        if windows>=MAX_WINDOWS:
                            status.update(state='partial',stop='window_limit');break
                        windows+=1
                        cap=max(1,int(text_limit))
                        margin=min(400,max(0,cap-(hint.end-hint.start)))
                        left=max(0,min(hint.start-margin,max(0,len(text)-cap)))
                        right=min(len(text),left+cap)
                        left,right,window=safe_math_window(text,left,right,cap,regions=regions,prefer_math=True)
                        description=window_description(text,left,right,request)
                        if not description:continue
                        lexical=bool(description['matched_terms'])
                        if not lexical and cosine is None:continue
                        candidates.append({'cid':cid,'left':left,'right':right,'description':description,
                            'basis':'literal_math_window' if lexical else 'semantic_math_chunk',
                            'cosine':cosine or 0.,'window':window,'prefix':text})
                    if windows>=MAX_WINDOWS:break
                if windows>=MAX_WINDOWS:break
        number_candidates,ambiguous=_unique_candidates(number_candidates)
        if ambiguous:
            status['equation_ambiguities']=[{'question':q,'number':n} for q,n in sorted(ambiguous)]
            status.update(state='partial',stop=status.get('stop') or 'number_ambiguous')
        candidates=number_candidates+candidates
        remaining={r['question'] for r in requests};remaining_pairs={(r['question'],n) for r in requests for n in r.get('equation_numbers',[]) if (r['question'],n) not in ambiguous};chosen=[]
        while candidates and remaining and len(chosen)<2:
            def rank(c):
                return (2 if c.get('equation_number') else 1,c['description']['question'] in remaining,
                        len(c['description']['definition_terms']) if next(r for r in requests if r['question']==c['description']['question'])['role']=='definition' else 0,
                        len(c['description']['expression_terms']),len(c['description']['matched_terms']),
                        c['cosine'],-c['cid'],-c['left'])
            best=max(candidates,key=rank);candidates.remove(best)
            if best['description']['question'] not in remaining:break
            hydrated=retriever._hydrate([best['cid']],{})
            if not hydrated:continue
            raw=hydrated[0].get('text') or ''
            if not raw.startswith(best['prefix']):
                status.update(state='partial',stop='source_changed');continue
            associated = {best['description']['question']} | {c['description']['question'] for c in candidates
                if c['cid']==best['cid'] and c['left']==best['left'] and c['right']==best['right']}
            descriptions=[]
            for request in requests:
                d=window_description(raw,best['left'],best['right'],request)
                if d and request['question'] in associated:
                    if d.get('equation_numbers'):
                        d['equation_numbers']=[n for n in d['equation_numbers'] if (request['question'],n) not in ambiguous]
                        if not d['equation_numbers']:continue
                    descriptions.append(d)
            hit=dict(hydrated[0],score=None,match='formula',source='formula',
                     formula_excerpt={'start':best['left'],'end':best['right']},
                     formula_window=best['window'],formula_candidates=descriptions,
                     formula_basis=best['basis'],question_indices=[d['question'] for d in descriptions])
            chosen.append(hit)
            for d in descriptions:
                for n in d.get('equation_numbers',[]):remaining_pairs.discard((d['question'],n))
                if not any(q==d['question'] for q,n in remaining_pairs):remaining.discard(d['question'])
            candidates=[c for c in candidates if c['cid']!=best['cid'] and (not c.get('equation_number') or (c['description']['question'],c['equation_number']) in remaining_pairs)]
        if not status['semantic_comparisons'] and any(r['question'] in remaining and not r.get('equation_numbers') for r in requests) and not status['stop']:
            status.update(state='partial',stop='semantic_unavailable')
        update_formula_status(status,chosen)
        return chosen,status
    except Exception:
        status.update(state='unavailable',stop='unavailable')
        return [],status


def update_formula_status(status,hits):
    requested={r['question'] for r in status.get('requested',[])}
    delivered={d['question'] for h in hits for d in h.get('formula_candidates',[]) if d.get('question') in requested}
    status.update(candidate_questions=sorted(delivered),missing_questions=sorted(requested-delivered))
    numbered=[r for r in status.get('requested',[]) if r.get('equation_numbers')]
    if numbered:
        actual={r['question']:{n for h in hits for d in h.get('formula_candidates',[]) if d.get('question')==r['question'] for n in d.get('equation_numbers',[]) if n in r['equation_numbers']} for r in numbered}
        missing=[{'question':r['question'],'numbers':[n for n in r['equation_numbers'] if n not in actual[r['question']]]} for r in numbered]
        status['equation_lookup']={'requested':[{'question':r['question'],'numbers':r['equation_numbers']} for r in numbered],
            'candidate':[{'question':q,'numbers':sorted(ns)} for q,ns in actual.items()],
            'missing':missing,'ambiguous':status.get('equation_ambiguities',[]),'meaning_verified':False}
        if any(row['numbers'] for row in missing) or any(r.get('equation_request_limited') for r in numbered):
            status['state']='partial'
            status['stop']=status.get('stop') or ('request_limit' if any(r.get('equation_request_limited') for r in numbered) else 'number_not_located_or_budget')


def formula_snippet(text,excerpt,text_limit):
    a,b=excerpt.get('start'),excerpt.get('end')
    if type(a) is not int or type(b) is not int or not 0<=a<b<=len(text) or b-a>text_limit:
        return None
    body=text[a:b]
    if a or b<len(text):
        body+='\n\n…（公式附近候选，块内字符 %d–%d / %d；前省略 %d 字，后省略 %d 字；原式完整性及适用条件仍需核对）'%(a+1,b,len(text),a,len(text)-b)
    return body
