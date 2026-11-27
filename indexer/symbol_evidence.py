"""明确符号解释的有界原文补取；句式候选不是已验证定义。"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import re
import sqlite3

MAX_ROWS = 512
MAX_TEXT_CHARS = 24000
MAX_SCAN_CHARS = 2_000_000
MAX_KEYS = 8
MAX_MATCHES = 128
MAX_WINDOWS = 256
_INTENT = re.compile(r'表示|含义|什么意思|定义|等同|当成|概率|校准|'
                     r'\b(?:meaning|means?|represents?|denotes?|stand for|defined|definition|probability|calibrated|equivalent)\b', re.I)
_NEGATED = re.compile(r'(?:不要|无需|不必).{0,12}(?:定义|含义|符号)|'
                      r"\b(?:do not|don't)\s+(?:explain|define|look up).*?(?:symbol|definition|meaning)", re.I)
_SYMBOL = re.compile(r'(?<![A-Za-z0-9_α-ωΑ-Ω])(?:[A-Z]|[α-ωΑ-Ω]|'
                     r'[A-Za-zα-ωΑ-Ω]_[A-Za-z0-9]+)(?![A-Za-z0-9_α-ωΑ-Ω])')


def symbol_keys(query):
    """逐问识别显式符号；常规概述、续读和检索代码不触发。"""
    if not isinstance(query, str) or not query.strip() or len(query) > 6000:
        return []
    from indexer.question_coverage import explicit_questions
    from indexer.overview_evidence import overview_request
    from indexer.search import _WANTS_MORE, _WANTS_REFERENCES
    if (re.match(r'\s*(?:请)?(?:继续|接着|续读)|\s*(?:continue|keep reading|next)\b', query, re.I)
            or _WANTS_MORE.search(query) or _WANTS_REFERENCES.search(query) or overview_request(query)
            or re.search(r'提示词|system\s+prompt|prompt\s+template|```', query, re.I)):
        return []
    keys = []
    questions = [part for q in explicit_questions(query) or [query]
                 for part in re.split(r'[。；;\n]|\.(?=\s|$)', q)]
    for question in questions:
        if not _INTENT.search(question) or _NEGATED.search(question):
            continue
        for match in _SYMBOL.finditer(question):
            key = match.group()
            if key not in keys:
                keys.append(key)
    return keys[:MAX_KEYS]


def definition_spans(text, keys):
    """仅定位定义句式；不根据符号出现或数值赋值判定含义正确。"""
    from core.scientific_text import literal_ranges
    literals = literal_ranges(text)
    found = []
    for key in keys:
        name = (r'(?:(?:\$|\\\()[ \t]*)?(?<![A-Za-z0-9_α-ωΑ-Ω])' + re.escape(key) +
                r'(?![A-Za-z0-9_α-ωΑ-Ω])(?:[ \t]*(?:\$|\\\)))?')
        pattern = re.compile(
            name + r'\s+(?:(?i:denotes|means|represents|measures|is\s+defined\s+as)\b|表示|定义为)|'
            r'(?<![A-Za-z])(?i:score|symbol|variable|parameter|quantity|probability|分数|符号|变量|参数)\s*' + name + r'|'
            r'\b(?i:let|define|denote)\s+' + name)
        for match in pattern.finditer(text):
            if not any(a < match.end() and match.start() < b for a, b in literals):
                found.append((match.start(), match.end(), key))
            if len(found) >= MAX_MATCHES:
                return sorted(found)
    return sorted(found)


def symbol_snippet(text, excerpt, limit):
    """返回原字符，不拼接定义或重写数学表达式。"""
    from indexer.study_evidence import study_snippet
    return study_snippet(text, excerpt, limit)


def _body_ranges(section, text):
    from indexer.study_evidence import _bounds
    from indexer.method_evidence import _markers, _kind
    lower, upper, boundary = _bounds(section, text)
    ranges = []; left = lower; allowed = True; protected_tail = False
    for a,b,name in _markers(text):
        if not lower <= a < upper: continue
        if allowed and left < a: ranges.append((left,a))
        excluded = re.search(r'references?|bibliograph|related[ \t]*work|prompt|checklist|参考文献|相关工作|提示词|检查表', name, re.I)
        if excluded:
            allowed = False
            protected_tail = protected_tail or bool(re.search(r'references?|bibliograph|prompt|checklist|参考文献|提示词|检查表', name, re.I))
        elif not protected_tail and _kind(name) in ('method','aux'):
            allowed = True
        left = a
    if allowed and left < upper: ranges.append((left,upper))
    return ranges, boundary


def _visible_keys(hit, cap, keys):
    text = hit.get('text') or ''
    left, right = 0, min(cap, len(text))
    for name in ('formula_excerpt', 'parameter_excerpt', 'method_excerpt', 'study_excerpt', 'symbol_excerpt'):
        if hit.get(name):
            if symbol_snippet(text, hit[name], cap) is None: return set()
            left, right = hit[name]['start'], hit[name]['end']; break
    ranges, _ = _body_ranges(hit.get('section') or '', text)
    return {key for a,b in ranges if max(a,left) < min(b,right)
            for _,_,key in definition_spans(text[max(a,left):min(b,right)],keys)}


def _protected(hit, cap):
    return any(hit.get(name) and symbol_snippet(hit.get('text'), hit[name], cap) is not None
               for name in ('formula_excerpt', 'parameter_excerpt', 'method_excerpt', 'study_excerpt'))


def update_symbol_status(status, hits, cap):
    """只统计最终可投递区间中的句式候选，不统计被预算淘汰的块。"""
    keys = status.get('requested_keys', [])
    delivered = {key for hit in hits for key in _visible_keys(hit, cap, keys)}
    status.update(candidate_keys=[k for k in keys if k in delivered],
                  missing_keys=[k for k in keys if k not in delivered])
    status['state'] = 'used' if delivered else 'not_located'


def select_symbol_evidence(retriever, query, hits, paper_scope, section='',
                           exclude_chunks=(), limit=4, text_limit=2400):
    """单篇、有界、只读；公式/参数/方法/指定实验原窗优先保留。"""
    from indexer.search import _scope_ids, _embedding_scope_clause
    keys = symbol_keys(query)
    if not keys or len(_scope_ids(paper_scope)) != 1 or limit < 1:
        return hits, {}
    status = dict(state='not_located', requested_keys=keys, candidate_keys=[], missing_keys=keys[:],
                  basis='literal_definition_phrase', scanned_chunks=0, stop='', meaning_verified=False)
    try:
        cap = max(1, int(text_limit))
        excluded = {int(x) for x in exclude_chunks or ()}
        scope = str(_scope_ids(paper_scope)[0])
        # 已有窗口优先；最终只保留同篇、未排除的引用。
        original = [h for h in hits if str(h.get('paper_id')) == scope and h.get('chunk_id') not in excluded][:limit]
        update_symbol_status(status, original, cap)
        if not status['missing_keys']:
            return original, status
        clause, args = _embedding_scope_clause(paper_scope, section, exclude_chunks)
        clause = clause.replace('chunk_id IN', 'id IN', 1)
        pool = []; chars = 0; window_count = 0
        from core.scientific_text import math_regions, safe_math_window
        with closing(sqlite3.connect(Path(retriever.db_path).resolve().as_uri() + '?mode=ro', uri=True, timeout=.5)) as con:
            con.create_function('prefix_text', 2, lambda text, n: (text or '')[:n])
            con.create_function('source_chars', 1, lambda text: len(text or ''))
            rows = con.execute('SELECT id,paper_id,section,prefix_text(text,?),source_chars(text) FROM chunks '
                               'WHERE 1=1' + clause + ' ORDER BY seq,id LIMIT ?',
                               (MAX_TEXT_CHARS, *args, MAX_ROWS + 1))
            for cid, pid, sec, raw, size in rows:
                if status['scanned_chunks'] >= MAX_ROWS or chars + len(raw) > MAX_SCAN_CHARS:
                    status['stop'] = 'scan_limit'; break
                chars += len(raw); status['scanned_chunks'] += 1
                if size > MAX_TEXT_CHARS: status['stop'] = 'scan_limit'
                ranges, boundary = _body_ranges(sec or '', raw)
                spans = [(a+start,b+start,key, start,end) for start,end in ranges
                         for a,b,key in definition_spans(raw[start:end], status['missing_keys'])]
                if len(spans) >= MAX_MATCHES: status['stop'] = status['stop'] or 'match_limit'
                regions = math_regions(raw)
                windows = set()
                for start, end, key, lower, upper in spans:
                    anchor = start
                    left = max(lower, min(anchor - 180, max(lower, upper - cap)))
                    a, b, diagnostic = safe_math_window(raw, left, min(upper, left + cap), cap,
                                                        lower, upper, regions=regions)
                    matched = list(dict.fromkeys(k for _, _, k in definition_spans(raw[a:b], keys)))
                    if a >= b or key not in matched or (a,b) in windows: continue
                    windows.add((a,b))
                    window_count += 1
                    pool.append(dict(cid=cid, prefix=raw, size=size, a=a, b=b, keys=matched,
                                     diagnostic=diagnostic, boundary=boundary))
                    if window_count >= MAX_WINDOWS:
                        status['stop'] = 'window_limit'; break
                if window_count >= MAX_WINDOWS: break
        if not pool:
            return original, status
        chosen = [dict(h) for h in original if _protected(h, cap)]
        # 已投递定义也受保护；不能为补一个符号丢掉另一个定义。
        for hit in original:
            if any(h.get('chunk_id') == hit.get('chunk_id') for h in chosen): continue
            if _visible_keys(hit,cap,keys): chosen.append(dict(hit))
        while len(chosen) < limit and pool:
            update_symbol_status(status, chosen, cap)
            missing = set(status['missing_keys'])
            best = max(pool, key=lambda c:(len(missing.intersection(c['keys'])), -c['cid'], -c['a']))
            pool.remove(best)
            if not missing.intersection(best['keys']): break
            if any(h.get('chunk_id') == best['cid'] for h in chosen): continue
            hydrated = retriever._hydrate([best['cid']], {})
            if not hydrated: continue
            hit = hydrated[0]; text = hit.get('text') or ''
            if str(hit.get('paper_id')) != scope or not text.startswith(best['prefix']) or len(text) != best['size']:
                status['stop'] = 'source_changed'; continue
            chosen.append(dict(hit, score=None, match='symbol', source='symbol', symbol_keys=best['keys'],
                               symbol_excerpt={'start':best['a'],'end':best['b']},
                               symbol_formula_window=best['diagnostic'], symbol_section_boundary=best['boundary']))
        for hit in original:
            if len(chosen) >= limit: break
            if not any(h.get('chunk_id') == hit.get('chunk_id') for h in chosen): chosen.append(hit)
        update_symbol_status(status, chosen, cap)
        if status['missing_keys'] and pool and len(chosen) >= limit:
            status['stop'] = status['stop'] or 'reference_budget'
        return chosen, status
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError):
        status.update(state='unavailable', stop='unavailable', candidate_keys=[], missing_keys=keys[:])
        return hits, status
