"""显式子问题选段：候选关联不是答案覆盖率，也不是正确概率。"""
from __future__ import annotations

import time
import re
import sqlite3
from contextlib import closing
from typing import Any, Dict, Iterable, List, Tuple

MAX_EXTRA_REQUESTS = 3
EXTRA_SECONDS = 5.0
MAX_QUERY_CHARS = 6000
CANDIDATE_BAND = 3
RELATIVE_BAND = 0.9

_METHOD_QUESTION = re.compile(
    r'如何(?:工作|运作|运行|实现)|(?:工作|操作|检索|算法|方法)(?:的)?(?:流程|机制)|'
    r'(?:方法|算法|机制|流程|遍历).{0,16}(?:如何|怎么)|'
    r'(?:流程|步骤|模块|组件|拟合|采样|目标分布).{0,100}(?:如何|怎样|怎么)(?:衔接|交互|连接|配合)|'
    r'\bhow\b.{0,100}\b(?:works?|operat\w*|functions?|implement\w*)|'
    r'\b(?:explain|describe)\b.{0,80}\b(?:method|procedure|mechanism|workflow|algorithm)', re.I)


def method_question(query: str) -> bool:
    """明确问方法如何工作才用专问首段；不把候选视为机制已解释或完整。"""
    return isinstance(query, str) and len(query) <= MAX_QUERY_CHARS and bool(_METHOD_QUESTION.search(query))


def _near_top_candidates(retriever: Any, qvec: List[float], ids: List[int]) -> List[int]:
    """前三名中只保留与首名接近的正余弦候选，避免零分也被名次选中。

    相对带宽是选择启发式；余弦不是正确概率，不对外宣称校准阈值。
    """
    from indexer.search import _cosine, _unpack, _embed_codec
    ids = ids[:CANDIDATE_BAND]
    if not ids:
        return []
    with closing(sqlite3.connect(retriever.db_path)) as conn:
        rows = conn.execute(
            'SELECT chunk_id,dim,vector FROM embeddings WHERE model=? AND chunk_id IN (%s)'
            % ','.join('?' for _ in ids), (retriever.embed_model, *ids)).fetchall()
    scores = {cid: _cosine(qvec, _unpack(blob, dim)) for cid, dim, blob in rows
              if dim == len(qvec) and _embed_codec.blob_matches_dim(blob, dim)}
    best = max(scores.values(), default=0.)
    return [cid for cid in ids if best > 0 and scores.get(cid, 0.) >= best * RELATIVE_BAND]


MAX_SAVED_PARTS = 16
_TAIL_REQUEST = re.compile(
    r'^(?:[0-9]{1,3}[.)、．]\s*)?'
    r'(?:(?:并|同时|另外|最后|此外|然后|还|也)\s*[，,：:]?\s*)?(?:请|please\s+)?'
    r'(?:(?:进一步|分别|详细|简要|逐项|同时|只|按原文|根据原文|结合原文)\s*)?'
    r'(?:区分|解释|说明|比较|分析|计算|给出|列出|指出|评估|讨论|阐明|描述|推导|核对|梳理|总结|'
    r'(?:explain|describe|distinguish|compare|analy[sz]e|compute|calculate|list|identify|assess|discuss|derive|clarify|provide|summari[sz]e)\b)', re.I)


def explicit_request_parts(query: str) -> List[Dict[str, Any]]:
    """定位明确问句及其末尾请求，不改写原词，不推断语义或答案覆盖。"""
    if not isinstance(query, str) or not query or len(query) > MAX_QUERY_CHARS:
        return []
    from core.scientific_text import literal_ranges, math_regions
    masked = list(query)
    for left, right in literal_ranges(query):
        masked[left:right] = [' '] * (right - left)
    urls = [m.span() for m in re.finditer(r"https?://[^\s<>\"'“”‘’「」『』？]+", ''.join(masked))]
    for left, right in urls:
        masked[left:right] = [' '] * (right - left)
    pairs = {'“': '”', '‘': '’', '"': '"', '「': '」', '『': '』'}
    def escaped(index):
        cursor = index
        while cursor and query[cursor-1] == chr(92): cursor -= 1
        return (index-cursor) % 2 == 1
    closing = ''
    quote_start = 0
    for i, char in enumerate(masked):
        if closing:
            if char == closing and not escaped(i):
                masked[quote_start:i+1] = [' '] * (i+1-quote_start)
                closing = ''
        elif char in pairs and not escaped(i):
            closing,quote_start = pairs[char],i
    if closing: masked[quote_start:] = [' '] * (len(query)-quote_start)
    # 先排除URL/字面引语，防止其中的美元/未闭合公式吞掉真正的问题。
    for region in math_regions(''.join(masked)):
        masked[region.start:region.end] = [' '] * (region.end - region.start)
    clean = ''.join(masked)
    start = 0
    parts = []
    def add(left, right, kind):
        while left < right and query[left].isspace(): left += 1
        while right > left and query[right-1].isspace(): right -= 1
        if left < right:
            parts.append(dict(id=len(parts)+1, text=query[left:right], span=[left,right], kind=kind))
    for i, char in enumerate(clean):
        if char in '?？' and not escaped(i):
            if clean[start:i].strip(' ?？!！.。\t\n\r'):
                add(start,i+1,'question')
            start = i+1
    # 不把“请简洁回答/逐项引用/谢谢”等格式与礼貌尾语另算内容请求。
    # 有限动词启发式只处理问句之后的尾段，不宣称识别所有自然语言事项。
    tail = query[start:].strip()
    if parts and _TAIL_REQUEST.match(tail): add(start,len(query),'trailing_request')
    return parts


def explicit_questions(query: str) -> List[str]:
    """兼容选段调用方；多项时包含末尾明确请求，保持每项原字。"""
    parts = explicit_request_parts(query)
    return [part['text'] for part in parts] if len(parts) > 1 else []


def _request_details(query):
    parts = explicit_request_parts(query)
    if len(parts) < 2:
        parts = [dict(id=1,text=query,span=[0,len(query)],kind='whole_request')]
    return dict(request_parts_version=1, request_text=query,
                request_parts=parts[:MAX_SAVED_PARTS],
                request_parts_omitted=max(0,len(parts)-MAX_SAVED_PARTS),
                answer_coverage_verified=False)


def select_question_evidence(retriever: Any, query: str,
                             hits: List[Dict[str, Any]], paper_scope: str,
                             section: str = '', exclude_chunks: Iterable[int] = (),
                             limit: int = 4, text_limit: int = 2400) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """从每个子问题的前三个语义候选中选段，优先保留整句已选证据。

    限单篇正文问答。多篇、文献清单及续读沿用原流程。
    语义不可用时只做明确符号/名称的本地查找；途中失败仍保留原检索结果。
    """
    from indexer.search import _WANTS_REFERENCES, _WANTS_MORE, is_reference_section, _scope_ids

    from indexer.parameter_evidence import (find_parameter_evidence, parameter_keys,
                                            definition_keys, definition_matches, excerpt_origin, update_parameter_status)

    from indexer.formula_evidence import formula_requests, find_formula_evidence, update_formula_status, window_description

    questions = explicit_questions(query)
    if not questions and (method_question(query) or parameter_keys(query) or formula_requests([query])):
        questions = [query]
    if (len(_scope_ids(paper_scope)) != 1 or limit < 2 or not questions
            or _WANTS_REFERENCES.search(query) or _WANTS_MORE.search(query)
            or re.match(r'^\s*(?:继续|接着|续读)|\s*(?:continue|keep reading|next)\b',query,re.I)
            or is_reference_section(section)):
        return hits, {}
    semantic_used = getattr(retriever, 'semantic_status', {}).get('state') == 'used'
    parameter_hits, parameter_status = find_parameter_evidence(
        retriever, questions, paper_scope, section, exclude_chunks, text_limit)
    wants_formula = bool(formula_requests(questions))
    if not semantic_used and not parameter_status and not wants_formula:
        if len(questions)<2:return hits, {}
        return hits, dict(state='partial', questions=len(questions), attempted=0, searched=0,
                          candidate_questions=[], stop='semantic_unavailable',
                          **_request_details(query))
    original = hits[:limit]
    deadline = time.monotonic() + EXTRA_SECONDS
    reference_ids = set(retriever._reference_chunk_ids()) if semantic_used else set()
    selected: Dict[int, Dict[str, Any]] = {}
    attempted = searched = 0
    stop = ''
    qvecs = {}
    for i, question in enumerate(questions[:MAX_EXTRA_REQUESTS] if semantic_used else []):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            stop = 'budget'
            break
        attempted += 1
        try:
            qvec = retriever._embed_query(question, timeout=remaining)
            if not qvec:
                stop = 'unavailable'
                break
            qvecs[i + 1] = qvec
            ids = retriever._vector_search(qvec, paper_scope=paper_scope,
                                           section=section, exclude_chunks=exclude_chunks)
            searched += 1
            ids = _near_top_candidates(retriever, qvec,
                                       [cid for cid in ids if cid not in reference_ids])
            # 保留整句中已在子问题候选前列的片段，避免一律换成语义首段。
            # 机制专问不能为了沿用整句概述而放弃自己的首段：真实层级方法
            # 曾保留第三名的泛述，漏掉首名原文的输入变换。其它问法保持原选择。
            hit = None if method_question(question) else next(
                (h for h in original if h.get('chunk_id') in ids), None)
            if hit is None and ids:
                hydrated = retriever._hydrate([ids[0]], {})
                if hydrated:
                    hit = dict(hydrated[0], score=None, match='semantic', source='vector')
            if hit is not None:
                cid = hit['chunk_id']
                chosen = selected.setdefault(cid, dict(hit, question_indices=[]))
                chosen['question_indices'].append(i + 1)
        except Exception:
            # 后端错误可能含凭证 URL；对外只报告通用原因，不复制异常文本。
            stop = 'unavailable'
            break
    if searched < len(questions) and not stop:
        stop = 'request_limit' if semantic_used else 'semantic_unavailable'
    # 新增参数段会占引用位：明确的符号定义题优先保留已有候选中的定义句，
    # 不额外扫描或推断定义，也不将概述中出现符号视为已回答含义。
    if parameter_hits:
        for i, question in enumerate(questions[:MAX_EXTRA_REQUESTS], 1):
            keys = definition_keys(question)
            if not keys:
                continue
            pool = list(selected.values()) + original
            ranked = [(definition_matches((h.get('text') or '')[:text_limit], keys), h)
                      for h in pool if excerpt_origin(h.get('section') or '', h.get('text') or '') != 'summary_or_note']
            best = max(ranked, key=lambda pair: len(pair[0]), default=([], None))
            if not best[0]:
                continue
            for h in selected.values():
                h['question_indices'] = [j for j in h['question_indices'] if j != i]
            hit = best[1]
            chosen = selected.setdefault(hit['chunk_id'], dict(hit, question_indices=[]))
            chosen['question_indices'] = sorted(set(chosen['question_indices']) | {i})
            chosen['definition_keys'] = best[0]
        selected = {cid: h for cid, h in selected.items() if h['question_indices']}
    formula_hits, formula_status = find_formula_evidence(
        retriever, questions, paper_scope, section, exclude_chunks, text_limit, qvecs)
    # 同块参数窗不能被另一公式窗覆盖；只给实际参数窗中的数学候选加关联。
    parameter_map = {h['chunk_id']: h for h in parameter_hits}
    distinct_formula = []
    for hit in formula_hits:
        if hit['chunk_id'] not in parameter_map:
            distinct_formula.append(hit)
            continue
        kept = parameter_map[hit['chunk_id']]
        excerpt = kept.get('parameter_excerpt') or {}
        descriptions = [window_description(kept['text'],excerpt['start'],excerpt['end'],r)
                        for r in formula_status.get('requested',[])]
        descriptions = [d for d in descriptions if d and d['matched_terms']]
        if descriptions:
            kept['formula_candidates'] = descriptions
            kept['formula_basis'] = 'literal_math_window'
            kept['question_indices'] = sorted(set(kept['question_indices']) | {d['question'] for d in descriptions})
    # 参数与公式候选先占位，其余子问题保留候选，总数沿用现有预算。
    primary_hits = parameter_hits + distinct_formula
    parameter_indices = {i for h in primary_hits for i in h['question_indices']}
    parameter_ids = {h['chunk_id'] for h in primary_hits}
    semantic_hits = [h for h in selected.values() if h['chunk_id'] not in parameter_ids]
    uncovered = [h for h in semantic_hits if set(h['question_indices']) - parameter_indices]
    covered = [h for h in semantic_hits if h not in uncovered]
    chosen = (primary_hits + uncovered + covered)[:limit]
    seen = {h['chunk_id'] for h in chosen}
    for h in hits:
        if len(chosen) >= limit:
            break
        if h.get('chunk_id') not in seen:
            chosen.append(dict(h))
            seen.add(h.get('chunk_id'))
    indices = sorted({i for h in chosen for i in h.get('question_indices', [])})
    if indices:
        # 排序已经由选段改变；不把不同问句的候选顺序冒充整句 RRF 分数。
        chosen = [dict(h, score_basis='question_coverage') for h in chosen]
    if parameter_status:
        update_parameter_status(parameter_status, chosen)
    status = {'state': 'partial' if stop else 'complete',
                    'questions': len(questions), 'attempted': attempted,
                    'searched': searched, 'candidate_questions': indices,
                    'stop': stop, **_request_details(query)}
    if parameter_status:
        status['parameter_lookup'] = parameter_status
    if formula_status:
        update_formula_status(formula_status,chosen)
        status['formula_lookup'] = formula_status
    return chosen, status
