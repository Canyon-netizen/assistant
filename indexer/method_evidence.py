"""单篇明确方法问题的只读正文候选；结构/词语线索不是语义覆盖率。"""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import re
import sqlite3

MAX_ROWS = 512
MAX_TEXT_CHARS = 24000
MAX_SCAN_CHARS = 2_000_000
ROLES = ('procedure', 'input', 'training', 'conditions')
_METHOD = re.compile(r'method|approach|architecture|design|algorithm|procedure|protocol|planning|optimization|方法|架构|算法|流程|框架')
_AUX = re.compile(r'train|implementation|experimentalsetup|experiment|dataset|task|evaluation|metrics?|limitations?|robustness|applicability|assumption|实验|训练|数据集|任务|局限|条件')
_BLOCK = re.compile(r'^(?:\d+(?:\.\d+)*|[ivxlcdm]+|[a-z])?(?:abstract|introduction|relatedwork|background|bibliography|(?:main|additional|quantitative|qualitative)?results?|discussion|conclusions?|acknowledg|摘要|引言|背景|相关工作|参考文献|结果|讨论|结论)')
_SPLIT_HEAD = re.compile(r'(?m)^[ \t]*((?:[A-Z]\.)?\d+(?:\.\d+)*\.?)[ \t]*\n[ \t]*([A-Z][^\n]{2,90})[ \t]*$')
_ROMAN_HEAD = re.compile(r'(?m)(?<!\w)([IVXLC]+\.[ \t]+[A-Z][A-Za-z \t-]{2,100})[ \t]*(?=\n|$)')
_LETTER_HEAD = re.compile(r'(?m)^[ \t]*[A-Z]\.[ \t]+([^\n]{3,100})[ \t]*$')
_REF_START = re.compile(r'(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:\d+[. \t]+)?R[ \t]*EFERENCES[ \t]*$')
_EXAMPLE_PROMPT = re.compile(r'(?is)(?:full.{0,20}prompt|system[ \t]+prompt|evaluation[ \t]+prompt).{0,160}(?:you are|your output)')
_SELF = re.compile(r'\bwe (?:propose|present|introduce|develop)|\bour (?:method|approach|framework)|本文提出|我们提出',re.I)
_INPUT = re.compile(r'(?is)\b(?:inputs?|observations?|query(?:[ \t]+embedding)?|point[ \t]+cloud|lidar|sensor|texts?|tokens?|profiles?|screenshots?|images?|history|memories|data)\b.{0,150}\b(?:normaliz\w*|transform\w*|truncat\w*|extract\w*|ablat\w*|preprocess\w*|map\w*|encod\w*|textif\w*|convert\w*|receiv\w*)\b|\b(?:normaliz\w*|transform\w*|truncat\w*|extract\w*|ablat\w*|preprocess\w*|map\w*|encod\w*|textif\w*|convert\w*)\b.{0,150}\b(?:inputs?|observations?|query|cloud|lidar|sensor|texts?|tokens?|profiles?|screenshots?|images?|history|memories|data)\b|输入.{0,100}(?:转换|归一化|截断|编码)|(?:转换|归一化|截断|编码).{0,100}(?:输入|观测)')
_TRAIN = re.compile(r'\b(?:train\w*|fine[- \t]?tun\w*|frozen|held[ \t]+fixed|unchanged|gradient\w*|optimi[sz]\w*)\b|no[ \t]+(?:finetuning|gradient)|训练|冻结|不改动|不微调',re.I)
_CONDITIONS = re.compile(r'\b(?:assum\w*|require\w*|only[ \t]+when|if|unless|limit\w*|stop\w*|terminat\w*|without[ \t]+backtracking|no[ \t]+recovery)\b|假设|仅当|适用|局限|限制|停止|终止|不能回溯',re.I)
_NAMED_HEAD = re.compile(r'(?im)^[ \t]*(?:#{1,6}[ \t]*)?(?:Limitations?|Assumptions?|Applicability|Architecture|Methodology|Implementation Details|Training Configuration)[ \t]*$')
_PROMPT_HEAD = re.compile(r'(?im)^[ \t]*Table[ \t]+\d+[.:]?[ \t]+[^\n]{0,90}(?:Full[ \t]+(?:System|Evaluation)[ \t]+Prompt)[^\n]{0,60}$')
# 这些附录通常描述开发/文件/结果诊断，而非运行机制；显式请求仍沿用检索。
_DIAGNOSTIC = re.compile(r'^(?:\d+(?:\.\d+)*|[ivxlcdm]+|[a-z])?(?:artifactmap|artifactmanifest|implementationchecks|(?:perseed|worldmodel)?diagnostics|developmentevidence|rejectedvariants|statisticalanalysisdetails|文件清单|开发记录|逐种子诊断)')
_DIAGNOSTIC_Q = re.compile(r'artifacts?|diagnostics?|rejected[ \t]+variants?|implementation[ \t]+checks?|文件清单|开发记录|诊断|拒绝的变体',re.I)
_DETAIL_INPUT_Q = re.compile(r'维度|层级|查询(?:向量|嵌入)|\bquery.{0,15}embedding|\bdimensions?|\bprefix',re.I)
# 具名正文中的操作/推导线索；不要求该章节恰好含 Method/Algorithm。
# 它们只是定位候选，不能证明算法完整、公式无损或推导正确。
_OPERATION = re.compile(
    r'\b(?:we|our[ \t]+(?:method|model|algorithm|framework))[ \t]+'
    r'(?:defin\w*|deriv\w*|comput\w*|construct\w*|formulat\w*|estimat\w*|solv\w*|updat\w*|choos\w*)\b|'
    r'\b(?:backward[ \t]+recurs\w*|dynamic[ \t]+programming|recursions?)\b|'
    r'\b(?:state|value|parameter|policy|control)[ \t]+(?:updates?|evolution|transitions?)\b|'
    r'(?:我们|本文)(?:定义|推导|计算|构造|求解|估计|更新)|反向递推|动态规划|状态(?:更新|转移)', re.I)
_AXIS_HEAD = re.compile(r'\b(?:millions?|MiB|GiB|milliseconds?|seconds?|reference mean)\b',re.I)
_OPERATING_HEAD = re.compile(r'policy|environment|interface|transitions?|credit|construction|updates?|control|learning|geometry|alignment|transport|状态|动作|环境|接口|归因|构造|更新',re.I)
_STEPS = re.compile(r'\b(?:first|second|third|steps?|pipeline|procedure|mechanisms?|components?|loop|proceeds?|consists?|stages?)\b|首先|其次|步骤|流程|机制|模块|循环',re.I)


def _fold(name):
    return re.sub(r'[^a-z0-9\u4e00-\u9fff]','',str(name or '').lower())


def _kind(name):
    folded = _fold(name)
    if re.fullmatch(r'(?:\d+|[ivxlcdm]+|[a-z])?(?:references?|bibliography|参考文献)(?:\d{2,4})?',folded):return 'protected'
    if 'systemprompt' in folded or 'evaluationprompt' in folded or ('full' in folded and 'prompt' in folded):return 'protected'
    if _DIAGNOSTIC.search(folded): return 'protected'
    if _BLOCK.search(folded): return 'blocked'
    numbered=bool(re.match(r'^[ \t]*(?:#{1,6}[ \t]*)?(?:\d+(?:\.\d+)*|[IVXLC]+|[A-Z])(?:\.|[ \t])',str(name or '')))
    if _AUX.search(folded) and (numbered or re.match(r'^(?:train|implementation|experimentalsetup|experiment|dataset|task|evaluation|metric|limitation|robustness|applicability|assumption|实验|训练|数据集|任务|局限|条件)',folded)): return 'aux'
    if _METHOD.search(folded) and (numbered or re.match(r'^(?:method|approach|architecture|design|algorithm|procedure|interactionprotocol|protocol|planning|optimization|proposed|referencearchitecture|方法|架构|算法|流程|框架)',folded)): return 'method'
    return ''


def _body_kind(name,previous='',literal=False):
    from core.sections import is_plausible_section_name
    named=_kind(name)
    if named:return named
    # 示例提示词/文献/开发附录的未知续页不能仅因新标题重新成为正文。
    if previous=='protected':return previous
    # 实验里的未知分行/图表标签继续按辅助材料处理；明确的新Roman大节
    # 仍可开始具名正文。索引中的独立编号小节由下方边界判据处理。
    if literal and previous=='aux' and not re.match(r'^[IVXLCDM]+\.[ \t]+',str(name)):
        return previous
    # 元数据中的任意短字符串也可能是论文标题，只接受编号/Markdown形状；
    # 从正文解析出的明确标题边界由 literal 标记，不能只凭词频继承方法身份。
    if not is_plausible_section_name(name):return previous
    explicit=bool(re.match(r'^[ \t]*(?:#{1,6}[ \t]*|(?:\d+(?:\.\d+)*|[IVXLCDM]+|[A-Z])(?:\.|[ \t]))',str(name)))
    return 'body' if literal or explicit else ''


def _markers(text):
    from core.sections import heading_spans,is_plausible_section_name
    def neutral_heading(name):
        # 分行的数字 + Score/Base 等单词常来自图表；不凭这些标签开启正文。
        return bool(_kind(name) or len(re.findall(r'[A-Za-z]{2,}',name))>=2 or
                    len(re.findall(r'[\u4e00-\u9fff]',name))>=2)
    out = [(a,b,name) for a,b,name in heading_spans(text) if is_plausible_section_name(name) and neutral_heading(name)]
    for pattern in (_SPLIT_HEAD,_ROMAN_HEAD,_LETTER_HEAD,_REF_START,_NAMED_HEAD,_PROMPT_HEAD):
        for m in pattern.finditer(text):
            name = m.group(2) if pattern is _SPLIT_HEAD else m.group()
            if is_plausible_section_name(name) and (pattern is _ROMAN_HEAD or neutral_heading(name)): out.append((m.start(),m.end(),name))
    from core.scientific_text import literal_ranges
    literals=literal_ranges(text)
    return sorted({(a,b,name) for a,b,name in out if not any(x<b and y>a for x,y in literals)})


def _bad(section,text):
    from core.sections import is_reference_section
    from indexer.parameter_evidence import excerpt_origin
    if excerpt_origin(section,text) == 'summary_or_note': return 'summary_or_note'
    if is_reference_section(section) or _REF_START.match(text): return 'references'
    if 'relatedwork' in _fold(section): return 'related_work'
    if _DIAGNOSTIC.search(_fold(section)): return 'diagnostic_appendix'
    # 无小节标签的文献条目：多个条目、年份和出版信息同时存在才拒绝。
    if (len(re.findall(r'\[\d{1,4}\]',text)) >= 3 and
        len(re.findall(r'\b(?:19|20)\d{2}\b',text)) >= 3 and
        len(re.findall(r'arXiv|proceedings|preprint|\bvol\.|\bpp\.|doi\.org|journal',text,re.I)) >= 2 and
        not re.search(r'\b(?:we|our|this paper|the proposed)\b',text,re.I)):
        return 'reference_list'
    if _EXAMPLE_PROMPT.search(text): return 'example_prompt'
    if len(text.strip()) < 120: return 'title_or_short'
    return ''


def _features(text,kind):
    scores = {role:0 for role in ROLES}
    if kind == 'method': scores['procedure'] = 1 + min(4,len(_STEPS.findall(text)))
    elif kind == 'body': scores['procedure'] = min(4,len(_STEPS.findall(text))+len(_OPERATION.findall(text)))
    scores['input'] = min(4,len(_INPUT.findall(text)))
    scores['training'] = min(4,len(_TRAIN.findall(text)))
    scores['conditions'] = min(4,len(_CONDITIONS.findall(text)))
    return scores


def select_method_evidence(retriever,query,hits,paper_scope,section='',exclude_chunks=(),limit=4,text_limit=2400):
    """有限单篇结构扫描；不重新切库、不调用模型或网络、不宣称全篇覆盖。"""
    from indexer.question_coverage import method_question,explicit_questions
    from indexer.search import _scope_ids,_WANTS_MORE,_WANTS_REFERENCES
    from indexer.training_evidence import training_topics,training_cues,training_anchors,training_status
    topics=training_topics(query)
    # 明确符号/自然语言参数和公式已有自己的原文边界；不把它们
    # 重新交给训练词语扫描（包括参考文献后已识别的训练附录）。
    if topics:
        from indexer.parameter_evidence import parameter_keys
        from indexer.formula_evidence import formula_requests
        if parameter_keys(query) or formula_requests([query]):topics=[]
    is_method=method_question(query)
    from indexer._method_process import _process_request,_process_cues,_process_terms,_process_anchors,_process_status
    process_topics,process_terms=_process_request(query) if is_method else ([],[])
    scopes = _scope_ids(paper_scope)
    if len(scopes)!=1 or section or limit<2 or not (is_method or topics) or _WANTS_MORE.search(query) or _WANTS_REFERENCES.search(query) or _DIAGNOSTIC_Q.search(query) or re.search(r'提示词|system[ \t]+prompt|prompt[ \t]+template',query,re.I):
        return hits,{}
    requested = ['procedure'] if is_method else []
    if re.search(r'输入|处理|表示|维度|\binput|observ|represent|dimension',query,re.I): requested.append('input')
    if topics or re.search(r'训练|固定|冻结|复用|\btrain|fixed|frozen|reuse',query,re.I): requested.append('training')
    if re.search(r'条件|限制|局限|回溯|\bcondition|assum|limit|backtrack',query,re.I): requested.append('conditions')
    status = {'state':'unavailable','requested_roles':requested,'candidate_roles':[],
              'missing_roles':list(requested),'scanned_chunks':0,'stop':'','skipped':{}}
    if topics:
        status.update(mode='training_details',training_lookup=training_status(topics,[]))
    try:
        excluded = {int(x) for x in exclude_chunks or ()}
        uri = Path(retriever.db_path).resolve().as_uri()+'?mode=ro'
        with closing(sqlite3.connect(uri,uri=True,timeout=.5)) as con:
            con.create_function('prefix_text',2,lambda value,cap:(value or '')[:cap])
            con.create_function('source_chars',1,lambda value:len(value or ''))
            rows = con.execute('SELECT c.id,c.paper_id,c.seq,c.section,prefix_text(c.text,?),source_chars(c.text),p.title FROM chunks c LEFT JOIN papers p ON p.id=c.paper_id WHERE c.paper_id=? ORDER BY c.seq,c.id LIMIT ?',
                               (MAX_TEXT_CHARS,scopes[0],MAX_ROWS+1)).fetchall()
        if len(rows)>MAX_ROWS: status['stop']='row_limit'
        candidates=[];safe={};kind='';last_section=None;scanned=0;recovery=None;previous_seq=None;content_heading=None
        seq_counts={}
        for row in rows[:MAX_ROWS]:seq_counts[row[2]]=seq_counts.get(row[2],0)+1
        from core.scientific_text import math_regions,safe_math_window
        for cid,pid,seq,sec,raw,original_chars,title in rows[:MAX_ROWS]:
            if previous_seq is None or seq!=previous_seq+1 or seq_counts.get(seq)!=1 or seq_counts.get(previous_seq)!=1:
                recovery=None;kind='';content_heading=None
            previous_seq=seq
            raw=raw or '';scanned+=len(raw)
            if scanned>MAX_SCAN_CHARS: status['stop']='text_limit';break
            status['scanned_chunks']+=1
            if original_chars>MAX_TEXT_CHARS:status['stop']=status['stop'] or 'chunk_limit'
            if sec and sec!=last_section and _fold(sec)!=_fold(title):
                kind=_body_kind(sec,kind);recovery=None;content_heading=None
                last_section=sec
            marks=[m for m in _markers(raw) if _fold(m[2])!=_fold(title)]
            spans=[];left=0;start_kind=kind
            for a,b,name in marks:
                if a>left:spans.append((left,a,kind,recovery,content_heading))
                kind=_body_kind(name,kind,literal=True);left=a
                top=bool(re.match(r'^[ \t]*(?:[1-9]\d?(?![.\d])[ \t]*(?:\n|[ \t])|[IVXLC]+\.[ \t]+|#[ \t]+)',raw[a:b]))
                if kind in ('blocked','protected','aux'):
                    recovery=None;content_heading=None
                elif top:
                    content_heading=({'chunk_id':cid,'start':a,'end':b,'heading':raw[a:b]}
                                     if kind in ('method','body') and not _AXIS_HEAD.search(name) and (_kind(name)=='method' or _OPERATING_HEAD.search(name)) else None)
                    recovery=dict(content_heading) if content_heading and 'relatedwork' in _fold(sec) else None
            spans.append((left,len(raw),kind,recovery,content_heading))
            # 相邻、可读正文小节可共享一个原字符窗，避免同块的输入/训练
            # 因新增标题被择一丢弃。相关工作/提示/参考等边界始终断开。
            joined=[]
            for a,b,family,anchor,main_head in spans:
                if joined and joined[-1][1]==a and family in ('method','body','aux') and joined[-1][2] in ('method','body','aux') and joined[-1][3]==anchor:
                    start,_,old_family,_,old_head=joined.pop()
                    merged='method' if 'method' in (old_family,family) else ('body' if 'body' in (old_family,family) else 'aux')
                    joined.append((start,b,merged,anchor,old_head or main_head))
                else:joined.append((a,b,family,anchor,main_head))
            spans=joined
            reason=_bad(sec or '',raw)
            if reason and not (reason=='related_work' and any(anchor for a,b,family,anchor,main_head in spans)):
                status['skipped'][reason]=status['skipped'].get(reason,0)+1
                recovery=None;content_heading=None
                if reason in ('references','reference_list','summary_or_note','example_prompt'):kind='protected'
                continue
            if cid in excluded:
                recovery=None;kind='';content_heading=None;continue
            # 原始候选可留作辅助，但不能只因是语义首段就占方法引用位。
            if start_kind not in ('blocked','protected'):safe[cid]=(raw,sec or '')
            for a,b,family,anchor,main_head in spans:
                body=raw[a:b]
                if reason=='related_work' and (not anchor or _bad('',body)):continue
                if len(body.strip())<120:continue
                own_intro = family=='blocked' and _SELF.search(body) and _INPUT.search(body) and 'introduction' in _fold(sec)
                if family not in ('method','aux','body') and not own_intro:continue
                scores=_features(body,'method' if own_intro else family)
                if topics and set(topics)&set(training_cues(body)):scores['training']=max(1,scores['training'])
                if _process_cues(body,process_topics) or _process_terms(body,process_terms):scores['procedure']=max(1,scores['procedure'])
                if not any(scores.values()):continue
                # 选窗后重新核算线索，半截公式不作为完整方法表达式。
                anchors=[a]
                for pattern in (_INPUT,_TRAIN,_CONDITIONS,_STEPS,_OPERATION):
                    m=pattern.search(body)
                    if m:anchors.append(a+max(0,m.start()-180))
                if topics:anchors.extend(a+pos for pos in training_anchors(body,topics))
                if process_topics:anchors.extend(a+pos for pos in _process_anchors(body,process_topics))
                regions=math_regions(raw)
                windows=[]
                for start in anchors:
                    end=min(b,start+max(1,int(text_limit)))
                    start,end,diagnostic=safe_math_window(raw,start,end,max(1,int(text_limit)),lower=a,upper=b,regions=regions)
                    actual=_features(raw[start:end],'method' if own_intro else family)
                    if topics and set(topics)&set(training_cues(raw[start:end])):actual['training']=max(1,actual['training'])
                    if _process_cues(raw[start:end],process_topics) or _process_terms(raw[start:end],process_terms):actual['procedure']=max(1,actual['procedure'])
                    windows.append((sum(actual.values()),-start,start,end,actual,diagnostic))
                _,_,start,end,actual,diagnostic=max(windows,key=lambda w:(len(set(topics)&set(training_cues(raw[w[2]:w[3]]))) if topics else 0,len(_process_cues(raw[w[2]:w[3]],process_topics))+len(_process_terms(raw[w[2]:w[3]],process_terms)),w[0],w[1]))
                if not raw[start:end].strip():continue
                first_line=raw[start:end].strip().split('\n',1)[0]
                explicit=bool(family in ('method','body') and actual['procedure'] and
                    ((_fold(first_line)==_fold(sec) and bool(sec)) or
                     any(start<=a<end and _body_kind(name,literal=True) in ('method','body') for a,_,name in marks)))
                candidates.append({'chunk_id':cid,'paper_id':pid,'section':sec or '',
                    'title':title or '', 'text':raw,'score':None,'match':'structure','source':'chunks',
                    'score_basis':'method_allocation','method_roles':[r for r in ROLES if actual[r]],
                    'method_excerpt':{'start':start,'end':end,'original_chars':original_chars},
                    'method_formula_window':diagnostic,'method_section_basis':('literal_body_after_stale_related_label' if reason=='related_work' else 'literal_body_boundary' if family=='body' else 'literal_heading_or_index_label'),
                    **({'method_heading':dict(anchor or main_head)} if anchor or main_head else {}),
                    '_main_literal':bool(main_head and family in ('method','body')),'_process_cues':_process_cues(raw[start:end],process_topics),'_process_terms':_process_terms(raw[start:end],process_terms),'_scores':actual,'_family':family,'_seq':seq,'_explicit':explicit,
                    **({'training_cues':training_cues(raw[start:end])} if topics else {})})
        candidate_ids={c['chunk_id'] for c in candidates}
        by_chunk={}
        for c in candidates:
            old=by_chunk.get(c['chunk_id'])
            rank=lambda h:(len(set(topics)&set(h.get('training_cues',[]))) if topics else 0,len(h['_process_cues'])+len(h['_process_terms']),h['_family']=='method',h['_explicit'],sum(h['_scores'].values()),-h['method_excerpt']['start'])
            if old is None or rank(c)>rank(old):by_chunk[c['chunk_id']]=c

        chosen=[];seen=set()
        for h in hits:
            cid=h.get('chunk_id');raw=(h.get('text') or '')[:MAX_TEXT_CHARS]
            reason=_bad(h.get('section') or '',raw)
            primary=h.get('parameter_excerpt') or h.get('formula_excerpt') or {}
            a,b=primary.get('start'),primary.get('end')
            valid_primary=type(a) is int and type(b) is int and 0<=a<b<=len(h.get('text') or '')
            if str(h.get('paper_id'))!=str(scopes[0]) or cid in excluded or (reason and not ((reason in ('title_or_short','diagnostic_appendix') and valid_primary) or (reason=='related_work' and cid in by_chunk and not primary))):continue
            # 保留明确参数/公式，及真正承载输入/训练/条件的已关联子问题。
            featured=_features(raw[:text_limit],'')
            specific=bool(h.get('question_indices') and
                          (cid in candidate_ids or
                           (len(explicit_questions(query))>1 and any(featured[r] for r in requested if r!='procedure'))))
            name=_fold(h.get('section'))
            detail = bool((_DETAIL_INPUT_Q.search(query) and 'introduction' in name and _INPUT.search(raw)) or
                          (re.search(r'discussion|limitations|讨论|局限',name) and featured['conditions']))
            if topics and specific and not set(topics)&set(by_chunk.get(cid,{}).get('training_cues',[])):specific=False
            if h.get('parameter_excerpt') or h.get('formula_excerpt') or (specific and (cid in candidate_ids or detail)):
                kept=dict(h)
                # 恢复的方法边界可剔除同块前部的相关工作；保留专问关联。
                # 参数/公式与已有多问辅助段仍使用原窗口，不因重排改写它们。
                if not primary and specific and cid in by_chunk and (not explicit_questions(query) or 1 in h.get('question_indices',[])):
                    kept.update({k:v for k,v in by_chunk[cid].items() if not k.startswith('_')})
                chosen.append(kept);seen.add(cid)
                if len(chosen)>=limit:break
        def choose(c):
            chosen.append({k:v for k,v in c.items() if not k.startswith('_')});seen.add(c['chunk_id'])
        def actual_text(h):
            raw=h.get('text') or ''
            ex=h.get('formula_excerpt') or h.get('parameter_excerpt') or h.get('method_excerpt')
            return raw[ex['start']:ex['end']] if ex else raw[:text_limit]
        # 明确操作问先找当前缺少的字面过程线索/问题原词；只作候选分配。
        if process_topics or len(process_terms)>=2:
            while len(chosen)<limit:
                current=_process_status(process_topics,process_terms,[actual_text(h) for h in chosen])
                missing=set(current['missing_topics']);words=set(current['missing_terms'])
                pool=[c for c in candidates if c['chunk_id'] not in seen and (set(c['_process_cues'])&missing or set(c['_process_terms'])&words)]
                if not pool:break
                choose(max(pool,key=lambda c:(c['_main_literal'],c['_family'] in ('method','body'),len(set(c['_process_cues'])&missing)+len(set(c['_process_terms'])&words),-c['_seq'])))
        # 明确细节问题按尚未投递的主题分配；“出现 train”不能替代梯度/阶段。
        if topics:
            while len(chosen)<limit:
                found=set(t for h in chosen for t in training_cues(actual_text(h)))
                missing=set(topics)-found
                pool=[c for c in candidates if c['chunk_id'] not in seen and
                      set(c.get('training_cues',[]))&missing]
                if not pool:break
                choose(max(pool,key=lambda c:(len(set(c['training_cues'])&missing),
                           c['_family']!='blocked',c['_family']=='method',-c['_seq'])))
        for role in requested:
            if len(chosen)>=limit:break
            if any(role in h.get('method_roles',[]) or _features((h.get('text') or '')[:text_limit],'')[role] for h in chosen):continue
            pool=[c for c in candidates if c['chunk_id'] not in seen and c['_scores'][role]]
            if pool:
                choose(max(pool,key=lambda c:(c['_family']!='blocked',c['_main_literal'] if process_topics else False,c['_explicit'] if role=='procedure' else False,c['_scores'][role],c['_family']=='method',len(c['method_roles']),-c['_seq'])))
        def closes_method_gap(c):
            if not process_topics or not c['_main_literal'] or not c.get('method_heading'):return False
            seqs=[by_chunk[h['chunk_id']]['_seq'] for h in chosen
                  if h.get('method_excerpt') and h.get('method_heading')==c['method_heading'] and h.get('chunk_id') in by_chunk]
            return len(seqs)>=2 and min(seqs)<c['_seq']<max(seqs)
        # 已选同一原正文标题的两端，优先补预算内的中间原块；不跨标题/缺序。
        # 剩余预算优先不同方法小节，而不让同一段的重叠块吃完位置。
        while len(chosen)<limit:
            pool=[c for c in candidates if c['chunk_id'] not in seen]
            if not pool:break
            sections={_fold(h.get('section')) for h in chosen}
            if topics and not is_method:
                # 已有算法概述也可能提及全部主题；余下位置继续优先具体
                # 训练原文，不能再按步骤词频填入输入接口或普通方法段。
                choose(max(pool,key=lambda c:(len(set(topics)&set(c.get('training_cues',[]))),
                         c['_family']!='blocked',c['_family']=='method',-c['_seq'])))
            else:
                choose(max(pool,key=lambda c:(c['_family']!='blocked',c['_main_literal'] if process_topics else False,closes_method_gap(c),bool(c['_scores']['procedure']),_fold(c['section']) not in sections,sum(c['_scores'].values()),c['_family']=='method',-c['_seq'])))
        if not chosen:
            # 无可识别结构时仍保留可读检索段，明确尚未定位方法候选。
            chosen=[dict(h) for h in hits if h.get('chunk_id') in safe and h.get('chunk_id') not in excluded][ :limit]
        delivered=set()
        for h in chosen:
            text=actual_text(h)
            family='body' if h.get('method_section_basis') in ('literal_body_boundary','literal_body_after_stale_related_label') else ('method' if 'procedure' in h.get('method_roles',[]) else '')
            delivered.update(r for r,v in _features(text,family).items() if v)
            if topics and training_cues(text):delivered.add('training')
            if _process_cues(text,process_topics) or _process_terms(text,process_terms):delivered.add('procedure')
        status.update(state='used' if any(h.get('method_roles') for h in chosen) else 'no_structure',
                      candidate_roles=[r for r in ROLES if r in delivered],missing_roles=[r for r in requested if r not in delivered])
        if process_topics or len(process_terms)>=2:status['process_lookup']=_process_status(process_topics,process_terms,[actual_text(h) for h in chosen])
        if topics:
            for h in chosen:h['training_cues']=training_cues(actual_text(h))
            status['training_lookup']=training_status(topics,[actual_text(h) for h in chosen])
        return chosen,status
    except (sqlite3.Error,OSError,ValueError,TypeError,AttributeError):
        status['stop']='unavailable'
        return hits,status


def method_snippet(text,excerpt,limit):
    """只返回原字符窗口；候选说明留在元数据，不能混进论文引文。"""
    if not isinstance(excerpt,dict):return None
    a,b=excerpt.get('start'),excerpt.get('end')
    if type(a) is not int or type(b) is not int or not 0<=a<b<=len(text) or b-a>limit:return None
    return text[a:b]
