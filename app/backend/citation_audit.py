"""核对回复角标与本轮提供的原文片段；不把来源存在当成论断得到支持。"""
import re

MAX_TEXT = 1024 * 1024
MAX_MARKERS = 1000
SCOPE = "仅核对有效数字引用组中的编号与本轮来源；未核查论文真实性、论断支持或数值正确性"


def is_title_only(source):
    """仅凭片段与完整标题相同识别标题块，不按长度猜正文，摘要库也能保留。"""
    def normalized(value):
        return re.sub(r'\s+', ' ', str(value or '').strip().lstrip('#').strip()).casefold()
    text = normalized(source.get('snippet'))
    return bool(text) and any(text == normalized(source.get(key)) for key in ('title_en', 'title'))


def _prose(text, keep_inline_quotes=False, keep_numeric_groups=False):
    """按原字符位置遮掉代码、链接和转义，保留位置用于回看回复。"""
    masked = list(text)
    def erase(start, end):
        masked[start:end] = ['\n' if c == '\n' else ' ' for c in text[start:end]]
    fence, offset = None, 0
    for line in text.splitlines(keepends=True):
        found = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence:
            erase(offset, offset + len(line))
            if found and found[1][0] == fence[0] and len(found[1]) >= len(fence) and not found[2].strip():
                fence = None
        elif found:
            fence = found[1]
            erase(offset, offset + len(line))
        offset += len(line)
    for pattern in (r"(`+)([\s\S]*?)\1", r"!?\[[^\]\n]*\]\([^\n]*?\)", r"\[\d+\]\[[^\]\n]*\]"):
        for found in re.finditer(pattern, ''.join(masked)):
            # 模板使用 [1][2] 数字并列角标；它们不是 [1][ref] Markdown 链接。
            if pattern.startswith(r'\[\d+\]'):
                if re.fullmatch(r'\[\d+\]\[\d+\]', found[0]):
                    continue
                if keep_numeric_groups:
                    from core.citation_groups import numeric_markers
                    adjacent = numeric_markers(found[0])
                    if len(adjacent) == 2 and all(not m['reason'] for m in adjacent):
                        continue
            if keep_inline_quotes and pattern.startswith(r"(`+)") and re.fullmatch(r'^`+["“「][^`]*["”」]`+$', found[0]):
                continue
            erase(*found.span())
    # 奇数个反斜线表示转义；偶数个反斜线后仍可出现引用。
    for found in re.finditer(r"(?<!\\)\\+\[", ''.join(masked)):
        if len(found[0]) % 2 == 0:
            masked[found.end() - 1] = ' '
    return ''.join(masked)


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 < value < 10**9 else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        return _number(int(value))
    return None


def audit_reply(text, sources):
    """返回有覆盖范围的定位报告；所有字段都是规则结果，没有概率评分。"""
    if not isinstance(text, str) or not isinstance(sources, list):
        return unavailable("回复或来源载荷无法判读")
    limited = len(text) > MAX_TEXT
    text = text[:MAX_TEXT]
    groups = {}
    for source in sources:
        if isinstance(source, dict):
            n = _number(source.get('n'))
            if n is not None:
                groups.setdefault(n, []).append(source)
    from app.backend.reading_citations import markers as reading_markers
    groups_found = reading_markers(text)
    # 上限按编号绑定项计；一组最多8个编号，不把未处理项当已定位。
    markers = [(m, n) for m in groups_found for n in (m['numbers'] or [None])]
    limited |= len(markers) > MAX_MARKERS
    entries = []
    for marker, n in markers[:MAX_MARKERS]:
        label = marker['raw']
        candidates = groups.get(n, []) if n is not None else []
        entry = {"marker": label if len(label) <= 130 else label[:18] + '…]', "n": n,
                 "span": marker['span'], "state": "unresolved"}
        if marker['reason']:
            entry['reason'] = marker['reason']
        elif not candidates:
            entry['reason'] = "本轮没有对应来源"
        elif len(candidates) != 1:
            entry['reason'] = "本轮来源编号重复，无法唯一定位"
        else:
            source = candidates[0]
            identity = source.get('paper_id') or source.get('url')
            if not isinstance(identity, (str, int)) or not str(identity).strip():
                entry['reason'] = "来源缺少论文标识或地址"
            elif not isinstance(source.get('snippet'), str) or not source['snippet'].strip():
                entry['reason'] = "本轮未提供可读原文片段"
            else:
                entry.update(state='resolved', reason="可定位到本轮提供片段", source={key: source.get(key) for key in ('paper_id', 'chunk_id', 'url', 'title', 'section')})
        entries.append(entry)
    resolved = sum(e['state'] == 'resolved' for e in entries)
    missing = len(entries) - resolved
    status = 'unresolved' if missing else 'partial' if limited else 'resolved' if entries else 'not_checked'
    from app.backend.quote_attribution import audit_for_reply as quote_audit
    return {'quote_attribution': quote_audit(text, sources), 'version': 2, 'status': status, 'coverage': 'partial' if limited else 'full', 'scope': SCOPE,
            'reason': '超出处理上限，只核对部分回复' if limited else '回复未包含有效数字引用组' if not entries else '',
            'checked': len(entries), 'resolved': resolved, 'unresolved': missing, 'entries': entries}


def unavailable(reason):
    return {'version': 2, 'status': 'unavailable', 'coverage': 'unknown', 'scope': SCOPE,
            'reason': reason, 'checked': None, 'resolved': None, 'unresolved': None, 'entries': []}


def audit_for_reply(text, sources, question="", scoped=False):
    """保存来源检查与独立计算依据；不改原答或将算术当语义通过。"""
    try:
        report = audit_reply(text, sources)
    except Exception as exc:
        report = unavailable(f"来源核对不可用：{type(exc).__name__}")
    try:
        from app.backend.table_quantities import quantity_notes
        quantities = quantity_notes(sources, question)
    except Exception:
        quantities = dict(state='unknown', entries=[], reason='表格计算依据不可用，状态未知')
    report['table_quantities'] = dict(version=1, **quantities)
    try:
        from app.backend.field_attribution import audit_for_reply as field_audit
        report['field_attribution'] = field_audit(text, sources)
    except Exception:
        report['field_attribution'] = dict(version=1, status='unavailable', coverage='unknown', entries=[], source_fields=[], attention=None, reason='PDF字段归属核对不可用，状态未知')
    try:
        from app.backend.method_claim_review import review_for_reply
        method = review_for_reply(text, sources, question, scoped)
    except Exception:
        method = dict(version=1,status='unavailable',coverage='unknown',entries=[],attention=None,length=None,reason='方法断言回看不可用，状态未知') if scoped is True else None
    if method is not None:
        report['method_review'] = method
        try:
            from app.backend.method_qualifiers import review_for_reply as qualifier_review
            report['qualifier_review'] = qualifier_review(text, sources)
        except Exception:
            report['qualifier_review'] = dict(version=1,status='unavailable',coverage='unknown',entries=[],attention=None,reply_chars=None,meaning_verified=False)
    try:
        from app.backend.reading_status_evidence import review_for_reply as status_review
        status = status_review(text, sources, question, scoped)
    except Exception:
        status = dict(version=1,status='unavailable',coverage='unknown',entries=[],meaning_verified=False) if scoped is True else None
    if status is not None:
        report['reading_status_evidence'] = status
    try:
        from app.backend.method_relation_evidence import review_for_reply as relation_review
        relations = relation_review(text, sources, question, scoped)
    except Exception:
        relations = dict(version=1,status='unavailable',coverage='unknown',entries=[],meaning_verified=False) if scoped is True else None
    if relations is not None:
        report['method_relation_evidence'] = relations
    return report
