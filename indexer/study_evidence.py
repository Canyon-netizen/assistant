"""指定表号与作者局限的原文候选；不重建表格或裁定列映射。"""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import re
import sqlite3

MAX_ROWS=512
MAX_TEXT_CHARS=24000
MAX_SCAN_CHARS=2_000_000
MAX_TABLES=8
_TABLE_QUERY=re.compile(r'(?<![A-Za-z])(?:tables?|表)[ \t]*([1-9]\d{0,2})(?!\d|[.]\d)',re.I)
_CAPTION=re.compile(r'(?im)^[ \t]*(?:Table|表)[ \t]*([1-9]\d{0,2})(?!\d|[.]\d)[ \t]*[:：.][ \t]*')
_LIMIT_QUERY=re.compile(r'局限|limitations?|drawbacks?',re.I)
# 联合节只认有限标题词；正文中的 limitation 不开启新证据区间。
_LIMIT_PART=r'(?:Limitations?|Conclusions?|Discussion|Safety|Reproducibility|Future[ \t]+Work)'
_LIMIT_JOIN=r'(?:,[ \t]*(?:and[ \t]+)?|;[ \t]*|&[ \t]*|and[ \t]+)'
_LIMIT_TITLE=rf'(?:{_LIMIT_PART}(?:[ \t]*{_LIMIT_JOIN}{_LIMIT_PART}){{0,4}}|局限性?|限制)'
_LIMIT_HEADER=re.compile(rf'(?im)^[ \t]*(?:#{{1,6}}[ \t]*)?(?:(?:\d+(?:\.\d+)*|[IVXLC]+)[. \t]+)?(?=[^\n]*\blimitations?\b|[^\n]*(?:局限|限制)){_LIMIT_TITLE}[ \t]*$')
MAX_LIMIT_CONTINUATION=3
_STOP_HEADER=re.compile(r'(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:(?:\d+(?:\.\d+)*|[IVXLC]+)[. \t]+)?(?:Acknowledg\w*|References?|Bibliography|Conclusion\w*|Future[ \t]+Work|致谢|参考文献|结论|未来工作)[ \t]*$')
_PROSE=re.compile(r'^(?:We|Our|Next|Afterward|The|These|This|In|However|Finally|Since|Although|To)[ \t]',re.I)
_VALUE=re.compile(r'^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[ \t]*[±%][ \t]*[.\d]+)?[%↑↓]?$')


def study_request(query):
    """只认标准数字表号或独立局限问；普通方法/概述/续读保持原路径。"""
    if not isinstance(query,str) or not query.strip() or len(query)>6000:return None
    if re.match(r'\s*(?:请)?(?:继续|接着|续读)|\s*(?:continue|keep reading|next)\b',query,re.I):return None
    from indexer.search import _WANTS_MORE,_WANTS_REFERENCES
    from indexer.question_coverage import method_question
    from indexer.overview_evidence import overview_request
    if _WANTS_MORE.search(query) or _WANTS_REFERENCES.search(query) or re.search(r'提示词|system[ \t]+prompt|prompt[ \t]+template',query,re.I):return None
    all_numbers=list(dict.fromkeys(int(m.group(1)) for m in _TABLE_QUERY.finditer(query)))
    numbers=all_numbers[:MAX_TABLES]
    limits=bool(_LIMIT_QUERY.search(query))
    if not numbers and (not limits or method_question(query) or overview_request(query)):return None
    if not numbers and re.search(r'(?:不|不要|无需)(?:讨论|解释|分析|展开).{0,8}局限|do not discuss limitations',query,re.I):return None
    return {'tables':numbers,'limitations':limits,'request_limited':len(all_numbers)>MAX_TABLES}


def study_snippet(text,excerpt,limit):
    if not isinstance(text,str) or not isinstance(excerpt,dict):return None
    a,b=excerpt.get('start'),excerpt.get('end')
    return text[a:b] if type(a) is int and type(b) is int and 0<=a<b<=len(text) and b-a<=limit else None


def _prefix_table_end(text):
    """仅返回相邻短行数字线索，不判定属于哪张表；遇正文/标题即停。"""
    end=values=labels=0
    for line in text.splitlines(keepends=True):
        s=line.strip()
        if _CAPTION.match(s) or _STOP_HEADER.match(s) or _PROSE.match(s) or len(s)>100 or (s and s[-1] in '.。!?？'):break
        if _VALUE.fullmatch(s):values+=1
        elif re.search(r'[A-Za-z\u4e00-\u9fff]',s):labels+=1
        end+=len(line)
    return end if values>=3 and labels>=2 else 0


def _safe(sec,text):
    from indexer.method_evidence import _bad,_DIAGNOSTIC,_fold
    from indexer.overview_evidence import _CHECKLIST
    if not isinstance(text,str) or not text.strip():return False
    reason=_bad(sec,text)
    return reason in ('','title_or_short') and not _CHECKLIST.search(text) and not _DIAGNOSTIC.search(_fold(sec)) and not re.search(r'checklist|related[ \t]*work|bibliograph|reference|检查表|相关工作|参考文献',sec or '',re.I)



def _bounds(sec,text):
    """参考标签只恢复明确设置附录；不继承到没有边界的后续块。"""
    from indexer.parameter_evidence import excerpt_origin
    from indexer.named_parameters import appendix_bounds
    if excerpt_origin(sec,text)=='summary_or_note':return 0,0,{}
    left,right,boundary=appendix_bounds(sec,text)
    if left==right:
        marker=re.search(r'(?m)^[ \t]*(?:Appendix[ \t]+)?[A-Z](?:[.]\d+)+[.]?[ \t]+((?i:Training Setup|Training Details|Experimental Setup|Implementation Details|Hardware Setup))[ \t]*$',text)
        if not marker:return 0,0,{}
        left=marker.start()
        following=re.search(r'(?m)^[ \t]*[A-Z](?:[.]\d+)+[.]?[ \t]+[A-Z][^\n]{2,100}$',text[marker.end():])
        right=marker.end()+following.start() if following else len(text)
        boundary={'start':left,'end':right,'heading':marker.group(1),'reason':'explicit_appendix_after_reference_label'}
    if boundary:
        # 连续且明确的设置附录可以共享边界；遇到其它附录立即停止。
        while right<len(text):
            tail=text[right:]
            head=re.match(r'[ \t]*[A-Z](?:[.]\d+)+[.]?[ \t]+((?i:Training Setup|Training Details|Experimental Setup|Implementation Details|Hardware Setup))[ \t]*(?:\n|$)',tail)
            if not head:break
            following=re.search(r'(?m)^[ \t]*[A-Z](?:[.]\d+)+[.]?[ \t]+[A-Z][^\n]{2,100}$',tail[head.end():])
            new_right=right+head.end()+following.start() if following else len(text)
            if new_right<=right:break
            right=new_right
        boundary=dict(boundary,end=right)
    effective='' if boundary else sec
    return (left,right,boundary) if _safe(effective,text[left:right]) else (0,0,{})



_METRIC_TERM = re.compile(r'(?<![A-Za-z0-9_])(?:Recall@[1-9]\d?|Precision@[1-9]\d?|R@[1-9]\d?|P@[1-9]\d?|Accuracy|Recall|Precision|F1|EM|BEM)(?![A-Za-z0-9_])', re.I)
_METRIC_QUERY = re.compile(r'多少|差|提升|百分点|相对|数值|指标|metrics?|recall|accuracy|difference|improvement', re.I)
_METRIC_SECTION = re.compile(r'(?i)(?:^|[ .])(?:evaluation[ ]+)?metrics?(?:$|[ ])|评估指标|评价指标')
_METRIC_DEFINITION = re.compile(r'(?i)\b(?:measures?|defined|computed|divided|percentage|seconds|tokens)\b|定义|分母|平均|秒|单位')
_EVALUATION_SELF = re.compile(r'(?i)\bwe\s+(?:report|define|measure|compute|employ|employed|use|used|follow)\b[^.!?]{0,180}|我们.{0,8}(?:报告|定义|测量|采用)[^。！？]{0,180}')
_SPLIT_HEADING = re.compile(r'(?m)^[ \t]*[0-9]+(?:\.[0-9]+)*[ \t]*\n[ \t]*[A-Z][A-Za-z -]{2,80}[ \t]*$')


def _metric_terms(query, chosen, request):
    # 仅从已投递的所问标题或问题取字面词，不根据模型知识补定义。
    if len(request['tables']) != 1 or not _METRIC_QUERY.search(query):
        return []
    caption_text = []
    for hit in chosen:
        if hit.get('study_role') != 'table_caption':
            continue
        actual = study_snippet(hit.get('text'), hit.get('study_excerpt'), MAX_TEXT_CHARS) or ''
        for match in _CAPTION.finditer(actual):
            if int(match[1]) in request['tables']:
                caption_text.append(actual[match.end():].split('\n\n', 1)[0][:1600])
    if not caption_text:
        return []
    terms = {}
    for match in _METRIC_TERM.finditer(query+'\n'+'\n'.join(caption_text)):
        terms.setdefault(match[0].casefold(), match[0])
    return list(terms.values())[:12]


def _metric_windows(scanned, terms, excluded, cap):
    """有界字面定义候选；不识别表格显示标度，不拼跨块原文。"""
    if not terms:
        return []
    from core.sections import heading_spans
    found = []
    for row in scanned:
        cid, pid, seq, sec, raw, length, title = row
        lower, upper, _ = _bounds(sec, raw)
        if cid in excluded or lower >= upper or _CAPTION.search(raw, lower, upper):
            continue
        actual = raw[lower:upper]
        matched = [term for term in terms if re.search(r'(?<![A-Za-z0-9_])'+re.escape(term)+r'(?![A-Za-z0-9_])', actual, re.I)]
        if not matched:
            continue
        named = bool(_METRIC_SECTION.search(sec or '') or _METRIC_SECTION.search(actual.split('\n',1)[0]))
        protocol = any(any(re.search(r'(?<![A-Za-z0-9_])'+re.escape(term)+r'(?![A-Za-z0-9_])', statement[0], re.I) for term in matched)
                       for statement in _EVALUATION_SELF.finditer(actual))
        if not ((named and _METRIC_DEFINITION.search(actual)) or protocol):
            continue
        anchors = [m.start() for term in matched for m in re.finditer(r'(?<![A-Za-z0-9_])'+re.escape(term)+r'(?![A-Za-z0-9_])', raw[lower:upper], re.I)]
        first = lower+min(anchors)
        headings = sorted({a for a,b,name in heading_spans(raw)} | {m.start() for m in _SPLIT_HEADING.finditer(raw)})
        start = max([lower]+[a for a in headings if lower <= a <= first])
        end = min([upper]+[a for a in headings if first < a < upper])
        # 若定义超过单窗，保持原字符窗口并将实际投递的词重新计数。
        start = max(start, first-350) if end-start > cap else start
        found.append((not named, -len(matched), seq, cid, row, start, end))
    found.sort(key=lambda item:item[:4])
    return [(item[4],item[5],item[6]) for item in found[:2]]


def select_study_evidence(retriever,query,hits,paper_scope,section='',exclude_chunks=(),limit=4,text_limit=2400):
    """有界只读定位，返回原块各自的区间；失败保留现有检索及未核实状态。"""
    from indexer.search import _scope_ids
    request=study_request(query);scopes=_scope_ids(paper_scope)
    if not request or len(scopes)!=1 or section or limit<2:return hits,{}
    status={'state':'not_located','requested_tables':request['tables'],'caption_tables':[],
        'missing_tables':list(request['tables']),'limitations_requested':request['limitations'],
        'limitations_candidate':False,'layout_verified':False,'adjacent_membership':'unverified',
        'basis':'literal_heading_or_self_statement','scanned_chunks':0,'stop':'request_limit' if request['request_limited'] else ''}
    try:
        cap=max(1,int(text_limit));excluded={int(x) for x in exclude_chunks or ()}
        with closing(sqlite3.connect(Path(retriever.db_path).resolve().as_uri()+'?mode=ro',uri=True,timeout=.5)) as con:
            con.create_function('prefix_text',2,lambda value,cap:(value or '')[:cap])
            con.create_function('source_chars',1,lambda value:len(value or ''))
            rows=con.execute('SELECT c.id,c.paper_id,c.seq,c.section,prefix_text(c.text,?),source_chars(c.text),p.title FROM chunks c LEFT JOIN papers p ON p.id=c.paper_id WHERE c.paper_id=? ORDER BY c.seq,c.id LIMIT ?',
                             (MAX_TEXT_CHARS,scopes[0],MAX_ROWS+1)).fetchall()
        if len(rows)>MAX_ROWS:status['stop']='row_limit'
        scanned=[];chars=0
        for row in rows[:MAX_ROWS]:
            if not isinstance(row[4],str):status['stop']='invalid_text';continue
            chars+=len(row[4])
            if chars>MAX_SCAN_CHARS:status['stop']='text_limit';break
            scanned.append(row);status['scanned_chunks']+=1
            if row[5]>MAX_TEXT_CHARS:status['stop']=status['stop'] or 'chunk_limit'
        by_seq={r[2]:r for r in scanned};candidates=[]
        seq_counts={}
        for row in scanned:seq_counts[row[2]]=seq_counts.get(row[2],0)+1
        from core.scientific_text import safe_math_window,math_regions
        from indexer.overview_evidence import _SELF_LIMIT,_section
        def take(row,a,b,role,numbers=(),basis='literal_heading',heading=None):
            lower,upper,boundary=_bounds(row[3],row[4])
            a=max(a,lower);b=min(b,upper)
            if row[0] in excluded or a>=b:return
            if role=='author_limitations' and b-a>cap:status['stop']=status['stop'] or 'window_limit'
            a,b,diagnostic=safe_math_window(row[4],a,min(b,a+cap),cap,lower=a,upper=b,regions=math_regions(row[4]))
            if not row[4][a:b].strip():return
            if role=='table_caption' and not any(int(m.group(1)) in numbers for m in _CAPTION.finditer(row[4][a:b])):
                status['stop']=status['stop'] or 'window_limit';return
            candidates.append({'chunk_id':row[0],'paper_id':row[1],'section':row[3] or '',
                'text':row[4],'title':row[6] or '', 'score':None,'match':'structure','source':'chunks',
                'score_basis':'study_allocation','study_role':role,'study_tables':list(numbers),
                'study_basis':basis,'study_section_boundary':boundary,'study_excerpt':{'start':a,'end':b,'original_chars':row[5]},
                'study_formula_window':diagnostic,**({'study_heading':dict(heading)} if heading else {})})
        for row in scanned:
            cid,pid,seq,sec,raw,length,title=row
            lower,upper,boundary=_bounds(sec,raw)
            if cid in excluded or lower>=upper:continue
            for m in _CAPTION.finditer(raw,lower,upper):
                number=int(m.group(1))
                if number not in request['tables']:continue
                # 标题在表格末尾时保留前部原行；标题在开头时保留后部。
                start=max(0,min(m.start()-800,max(0,len(raw)-cap)))
                following=_CAPTION.search(raw,m.end());end=following.start() if following else len(raw)
                take(row,start,end,'table_caption',[number])
                tail=raw.splitlines()[-1].strip() if raw.splitlines() else ''
                after=bool(re.search(r'[A-Za-z\u4e00-\u9fff]',tail) and len(tail)<=60 and not tail.endswith(('.',':','：')))
                # 只认直接相邻 seq，邻块仍有自己的引用，不组装或保证归属。
                for direction in ((1,) if after else ((-1,) if m.start()<180 else ())):
                    neighbor=by_seq.get(seq+direction)
                    if neighbor and neighbor[0] not in excluded:
                        end=_prefix_table_end(neighbor[4])
                        if end:take(neighbor,0,end,'adjacent_table_text',[number],'adjacent_short_numeric_lines')
            if request['limitations']:
                header=_LIMIT_HEADER.search(raw,lower,upper);self_limit=_SELF_LIMIT.search(raw,lower,upper)
                named=bool(re.fullmatch(r'limitations?|局限性?|限制',_section(sec)))
                own=self_limit if re.search(r'discuss|conclu|讨论|结论',sec or '',re.I) else None
                anchor=header or own
                if not anchor and not named:continue
                start=anchor.start() if anchor else lower
                lower=anchor.end() if anchor else start
                from core.sections import heading_spans
                boundaries=[a for a,b,name in heading_spans(raw) if a>=lower]
                stop=_STOP_HEADER.search(raw,lower)
                if stop:boundaries.append(stop.start())
                end=min([upper]+boundaries)
                if len(raw[(anchor.end() if anchor else start):end].strip())<80:continue
                heading={'chunk_id':cid,'start':header.start(),'end':header.end()} if header else None
                take(row,start,end,'author_limitations',basis='literal_heading' if header or named else 'self_limit_statement',heading=heading)
                # 仅明确原文标题可延续；不拼块、不恢复缺序号或跨过下一标题。
                if not header or end<upper or upper<len(raw) or seq_counts.get(seq)!=1:continue
                for distance in range(1,MAX_LIMIT_CONTINUATION+1):
                    following=by_seq.get(seq+distance)
                    if not following or seq_counts.get(seq+distance)!=1 or following[0] in excluded:break
                    lo,hi,_=_bounds(following[3],following[4])
                    if lo!=0 or hi<=lo:break
                    text=following[4]
                    boundaries=[a for a,b,name in heading_spans(text)]
                    boundaries.extend(m.start() for m in _SPLIT_HEADING.finditer(text))
                    stop=_STOP_HEADER.search(text)
                    if stop:boundaries.append(stop.start())
                    own_heading=_LIMIT_HEADER.search(text)
                    if own_heading:boundaries.append(own_heading.start())
                    edge=min([hi]+boundaries)
                    if not text[:edge].strip():break
                    take(following,0,edge,'author_limitations',basis='continuation_of_literal_heading',heading=heading)
                    if edge<hi or hi<len(text):break
                else:
                    if by_seq.get(seq+MAX_LIMIT_CONTINUATION+1):status['stop']=status['stop'] or 'continuation_limit'
        # 参数/公式的合法原窗先保留，不能被表格或局限窗覆盖。
        chosen=[];seen=set()
        for h in hits:
            ex=h.get('formula_excerpt') or h.get('parameter_excerpt')
            if str(h.get('paper_id'))==str(scopes[0]) and h.get('chunk_id') not in excluded and ex and study_snippet(h.get('text'),ex,cap) is not None:
                chosen.append(dict(h));seen.add(h['chunk_id'])
                if len(chosen)>=limit:break
        # 各表标题与局限先于相邻数字块；预算删掉的候选不记为已投递。
        caption_best={};other=[]
        for h in candidates:
            if h['study_role']=='table_caption':
                n=h['study_tables'][0];old=caption_best.get(n)
                if old is None or (h['study_excerpt']['end']-h['study_excerpt']['start'])>(old['study_excerpt']['end']-old['study_excerpt']['start']):caption_best[n]=h
            else:other.append(h)
        pool=sorted(list(caption_best.values())+other,key=lambda h:(h['study_role']=='adjacent_table_text',h['chunk_id']))
        for h in pool:
            if len(chosen)>=limit:status['stop']=status['stop'] or 'reference_budget';break
            if h['chunk_id'] not in seen:chosen.append(h);seen.add(h['chunk_id'])
        metric_terms = _metric_terms(query, chosen, request)
        if metric_terms:
            metric_hits = []
            for row, start, end in _metric_windows(scanned, metric_terms, excluded | seen, cap):
                before = len(candidates)
                take(row, start, end, 'metric_definition', request['tables'], 'literal_metric_definition_or_evaluation_protocol')
                if len(candidates) > before:
                    metric_hits.append(candidates[-1])
            delivered_terms = set()
            delivered_chunks = []
            for hit in metric_hits:
                actual = study_snippet(hit['text'],hit['study_excerpt'],cap) or ''
                hit_terms = {term for term in metric_terms if re.search(r'(?<![A-Za-z0-9_])'+re.escape(term)+r'(?![A-Za-z0-9_])',actual,re.I)}
                if not hit_terms - delivered_terms:
                    continue
                if len(chosen) >= limit:
                    status['stop'] = status['stop'] or 'reference_budget'
                    break
                chosen.append(hit); seen.add(hit['chunk_id']); delivered_chunks.append(hit['chunk_id'])
                delivered_terms.update(hit_terms)
            status['metric_definitions'] = dict(state='candidate' if delivered_chunks else 'not_located',
                requested_terms=metric_terms, delivered_terms=sorted(delivered_terms),
                missing_terms=[term for term in metric_terms if term not in delivered_terms],
                candidate_chunks=delivered_chunks, semantic_verified=False,
                basis='literal_metric_definition_or_evaluation_protocol')
        delivered=set()
        for h in chosen:
            ex=h.get('formula_excerpt') or h.get('parameter_excerpt') or h.get('study_excerpt')
            actual=study_snippet(h.get('text'),ex,cap) or ''
            delivered.update(int(m.group(1)) for m in _CAPTION.finditer(actual) if int(m.group(1)) in request['tables'])
        status.update(caption_tables=sorted(delivered),missing_tables=[n for n in request['tables'] if n not in delivered],
            limitations_candidate=any(h.get('study_role')=='author_limitations' for h in chosen),state='used' if chosen else 'not_located')
        return chosen,status
    except (sqlite3.Error,OSError,ValueError,TypeError,AttributeError):
        status.update(state='unavailable',stop='unavailable');return hits,status
