"""按明确参数符号/名称补候选；原文数值不等于默认值或正确答案。"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

MAX_ROWS = 512
MAX_TEXT_CHARS = 24000
MAX_SCAN_CHARS = 2_000_000
MAX_KEYS = 8
MAX_MATCHES_PER_CHUNK = 128
_INTENT = re.compile(r"默认|参数|设置|候选数|证据池|轮数|维度|预算|数值|多少|多大|多长|"
                     r"\b(default|parameter|setting|value|budget|dimension|how many|how large|how long)\b", re.I)
_NEGATED = re.compile(r"(?:不要|无需|不必).{0,16}(?:参数|默认|设置|学习率|批量|batch_size|learning_rate|智能体数量|场地|最大速度|追踪概率|回合步数|v_?max|p_?track)|"
                      r"\b(?:do not|don't)\s+(?:look up|search|find|report).*?(?:parameter|default|learning rate|batch size|agent count|arena|episode|maximum speed|tracking probability|vmax|ptrack)", re.I)
_SYMBOL = re.compile(r"(?<![A-Za-z0-9_])(?:[A-Z](?:max|min|[a-z])?|"
                     r"[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9]+|[α-ωΑ-Ω]|lambda)(?![A-Za-z0-9_])")
_QUOTED = re.compile(r"[`$]([A-Za-zα-ωΑ-Ω][A-Za-z0-9_α-ωΑ-Ω]{0,24})[`$]")
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?(?![A-Za-z0-9_.])"
_SUMMARY = re.compile(r"(?:^|\n)\s*(?:#{1,6}\s*)?(?:TL[; ]?DR|"
                      r"AI[- ]generated summary|自动生成摘要|导入摘要|阅读笔记|research notes)\b", re.I)
_SETUP = re.compile(r"implementation|(?:experimental|training) (?:setup|settings)|"
                    r"\bdefault\b|\bwe (?:use|set|adopt)\b|默认|实验设置", re.I)
_ABLATION = re.compile(r"ablation|hyperparameter analysis|sensitivity|消融|敏感性", re.I)


def parameter_keys(question: str) -> list[str]:
    """识别显式符号或有限名称别名；不从问题提取候选数值。"""
    if len(question) > 6000:
        return []
    from indexer.named_parameters import named_keys
    named = named_keys(question)
    from indexer.simulation_parameters import SIMULATION_ALIASES
    intent = (_INTENT.search(question) or
              (named and re.search(r'区别|差异|各是|\b(?:differ|compare)\b', question, re.I)) or
              (any(key in SIMULATION_ALIASES for _, _, key in named) and re.search(r'\bwhat is\b', question, re.I)))
    if not intent or _NEGATED.search(question):
        return []
    matches = [(m.start(), m.group()) for m in _SYMBOL.finditer(question)
               if not any(a <= m.start() < b for a, b, _ in named)]
    matches += [(m.start(), m.group(1)) for m in _QUOTED.finditer(question)
                if not any(a <= m.start(1) < b for a, b, _ in named)]
    matches += [(a, key) for a, _, key in named]
    keys = []
    for _, raw in sorted(matches):
        key = 'λ' if raw == 'lambda' else raw
        if key in ('Wh', 'Hz', 'Gb', 'Mb'):
            continue  # 常见单位不是这里支持的显式参数名。
        if key not in keys:
            keys.append(key)
    return keys[:MAX_KEYS]



def definition_keys(question: str) -> list[str]:
    """只识别明确询问符号含义的问句；不把一般方法问题改写为定义题。"""
    if not re.search(r"表示|含义|什么意思|\bmeaning\b|\bdenote\b|stand for", question, re.I):
        return []
    return list(dict.fromkeys(m.group() for m in _SYMBOL.finditer(question)))[:MAX_KEYS]


def definition_matches(text: str, keys: list[str]) -> list[str]:
    """识别已有候选中的定义句式，辅助保留；没有验证定义是否正确。"""
    found = []
    for key in keys:
        symbol = re.escape(key)
        pattern = (r"(?<![A-Za-z0-9_])" + symbol + r"\s+(?:denotes|means|represents|measures)\b|"
                   r"(?:score|symbol|variable|parameter|分数|符号|变量|参数)\s+" +
                   symbol + r"(?![A-Za-z0-9_])")
        if re.search(pattern, text, re.I):
            found.append(key)
    return found


def excerpt_origin(section: str, text: str) -> str:
    """只有明确摘要/笔记标记才分类；没有溯源字段的其它片段仍未核实。"""
    if _SUMMARY.search(section or '') or _SUMMARY.search((text or '')[:400]):
        return 'summary_or_note'
    return 'unverified_excerpt'


def _assignments(text: str, keys: list[str]) -> list[tuple[int, int, str]]:
    spans = []
    for key in keys:
        name = r"(?:λ|lambda)" if key == 'λ' else re.escape(key)
        pattern = re.compile(r"(?<![A-Za-z0-9_])" + name + r"\s*=\s*" + _NUMBER)
        spans.extend((m.start(), m.end(), key) for m in pattern.finditer(text))
    return sorted(spans)


def find_parameter_evidence(retriever: Any, questions: list[str], paper_scope: str,
                            section: str = '', exclude_chunks=(), text_limit: int = 2400):
    """只读、有限扫描单篇；失败时报告降级，调用者继续保留原检索结果。"""
    from indexer.search import _embedding_scope_clause, is_reference_section, _scope_ids
    if len(_scope_ids(paper_scope)) != 1:
        return [], {}
    from indexer.named_parameters import (ParameterMatch, named_matches, with_stages,
        parameter_requests, covered_conditions, appendix_bounds)
    from indexer.simulation_parameters import SIMULATION_ALIASES
    conditions = parameter_requests(questions, parameter_keys)
    requested = [(i, list(dict.fromkeys(r['key'] for r in conditions if r['question'] == i)))
                 for i in range(1, min(3, len(questions)) + 1)]
    requested = [(i, keys) for i, keys in requested if keys]
    if not requested:
        return [], {}
    status = {'state': 'complete', 'requested': [{'question': i, 'keys': keys} for i, keys in requested],
              'requested_conditions': conditions, 'matched_conditions': [], 'missing_conditions': conditions,
              'matched_keys': [], 'missing_keys': [], 'scanned_chunks': 0, 'stop': ''}
    candidates = []
    all_keys = list(dict.fromkeys(key for _, keys in requested for key in keys))
    try:
        clause, args = _embedding_scope_clause(paper_scope, section, exclude_chunks)
        clause = clause.replace('chunk_id IN', 'id IN', 1)
        total_chars = 0
        with closing(sqlite3.connect(Path(retriever.db_path).resolve().as_uri() + '?mode=ro',
                                    uri=True, timeout=0.2)) as conn:
            # SQLite 的 substr/length 对含 NUL 的 TEXT 提前结束；保持原字符偏移。
            conn.create_function('prefix_text', 2, lambda value, cap: (value or '')[:cap])
            conn.create_function('source_chars', 1, lambda value: len(value or ''))
            rows = conn.execute('SELECT id,paper_id,section,prefix_text(text,?),source_chars(text) FROM chunks '
                                'WHERE 1=1' + clause + ' ORDER BY seq,id LIMIT ?',
                                (MAX_TEXT_CHARS, *args, MAX_ROWS + 1))
            for cid, pid, sec, text, raw_length in rows:
                if status['scanned_chunks'] >= MAX_ROWS or total_chars + len(text or '') > MAX_SCAN_CHARS:
                    status.update(state='partial', stop='scan_limit')
                    break
                status['scanned_chunks'] += 1
                total_chars += len(text or '')
                if raw_length > MAX_TEXT_CHARS:
                    status.update(state='partial', stop='scan_limit')
                if is_reference_section(section) or excerpt_origin(sec, text) == 'summary_or_note':
                    continue
                base_left, base_right, boundary = appendix_bounds(sec, text or '')
                if base_left == base_right:
                    continue
                symbols = [k for k in all_keys if k not in SIMULATION_ALIASES]
                matches = [ParameterMatch(a, b, key) for a, b, key in _assignments(text or '', symbols)]
                matches += named_matches(text or '', all_keys)
                matches = sorted(set(matches), key=lambda m: (m.start, m.end, m.key))
                if len(matches) > MAX_MATCHES_PER_CHUNK:
                    status.update(state='partial', stop='match_limit')
                    matches = matches[:MAX_MATCHES_PER_CHUNK]
                matches = with_stages(text or '', sec or '', matches)
                matches = [m for m in matches if base_left <= m.start and m.end <= base_right]
                if not matches:
                    continue
                from core.scientific_text import math_regions, safe_math_window
                formula_regions = math_regions(text or '')
                cap = max(1, int(text_limit))
                windows = []
                for m in matches:
                    for anchor in {m.start, m.context_start}:
                        margin = min(180, max(0, cap - (m.end - anchor)))
                        left = max(base_left, min(anchor - margin, max(base_left, base_right - cap)))
                        right = min(base_right, left + cap)
                        left,right,formula_window = safe_math_window(text,left,right,cap,
                            lower=base_left,upper=base_right,regions=formula_regions,prefer_math=True)
                        covered = covered_conditions(matches, conditions, left, right)
                        windows.append((len(covered), -left, left, right, covered, formula_window))
                _, _, left, right, covered, formula_window = max(windows, key=lambda w: (w[0], w[1]))
                if not covered:
                    continue
                setup = bool(_SETUP.search((sec or '') + ' ' + text[max(base_left,left-180):right]))
                ablation = bool(_ABLATION.search(sec or ''))
                candidates.append({'cid': cid, 'left': left, 'right': right, 'conditions': covered,
                                   'setup': setup, 'not_ablation': not ablation, 'boundary': boundary,
                                   'formula_window': formula_window})
        # 复合模拟参数最多三段，其余保持两段；外层仍按实际引用预算截断。
        max_chunks = 3 if any(k in SIMULATION_ALIASES for k in all_keys) else 2
        remaining = {(r['question'], r['key'], r['stage']) for r in conditions}
        chosen = []
        while candidates and remaining and len(chosen) < max_chunks:
            def rank(candidate):
                pairs = {(r['question'], r['key'], r['stage']) for r in candidate['conditions']}
                return len(pairs & remaining), candidate['setup'], candidate['not_ablation'], -candidate['cid']
            candidate = max(candidates, key=rank)
            candidates.remove(candidate)
            delivered = candidate['conditions']
            pairs = {(r['question'], r['key'], r['stage']) for r in delivered}
            if not pairs & remaining:
                break
            hydrated = retriever._hydrate([candidate['cid']], {})
            if not hydrated:
                continue
            hit = dict(hydrated[0], score=None, match='parameter', source='parameter',
                       parameter_keys=sorted({r['key'] for r in delivered}),
                       parameter_conditions=delivered,
                       parameter_section_boundary=candidate['boundary'],
                       parameter_formula_window=candidate['formula_window'],
                       parameter_excerpt={'start': candidate['left'], 'end': candidate['right']},
                       question_indices=sorted({r['question'] for r in delivered}))
            chosen.append(hit)
            remaining.difference_update(pairs)
        update_parameter_status(status, chosen)
        return chosen, status
    except Exception:
        # 不泄露异常中的路径、凭证或 SQL；原检索结果由调用者保留。
        status.update(state='unavailable', stop='unavailable', missing_keys=all_keys, missing_conditions=conditions)
        return [], status


def update_parameter_status(status: dict, hits: list[dict]):
    """只计送入引用预算的组合；一个阶段命中不代表两阶段比较已有依据。"""
    requested = status.get('requested_conditions', [])
    delivered = {(r['question'], r['key'], r['stage']) for h in hits
                 for r in h.get('parameter_conditions', [])}
    matched = [r for r in requested if (r['question'], r['key'], r['stage']) in delivered]
    missing = [r for r in requested if r not in matched]
    status.update(matched_conditions=matched, missing_conditions=missing,
                  matched_keys=sorted({r['key'] for r in matched}),
                  missing_keys=sorted({r['key'] for r in missing}))


def parameter_snippet(text: str, excerpt: dict, text_limit: int) -> str | None:
    """参数窗口与引用、提示词共用；偏移无效时让调用者走普通截断。"""
    start, end = excerpt.get('start'), excerpt.get('end')
    if (type(start) is not int or type(end) is not int or
            not 0 <= start < end <= len(text) or end - start > text_limit):
        return None
    body = text[start:end]
    if start or end < len(text):
        body += ('\n\n…（参数附近片段，块内字符 %d–%d / %d；'
                 '前省略 %d 字，后省略 %d 字，参数值及适用条件仍需核对上下文）'
                 % (start + 1, end, len(text), start, len(text) - end))
    return body
