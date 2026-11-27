"""逐项模型建议的原字覆盖与出处绑定；不认证语义分解或科学正确性。"""
import unicodedata


def validate_parts(text, raw_parts, evidence_count, numeric_text):
    """最多八项，必须按顺序拼回全部原句；证据索引指向已定位的原窗。"""
    if not isinstance(raw_parts, list) or not 1 <= len(raw_parts) <= 8:
        return None
    parts = []
    offset = 0
    for raw in raw_parts:
        if not isinstance(raw, dict):
            return None
        fragment = raw.get('text')
        verdict = raw.get('verdict')
        reason = raw.get('reason')
        refs = raw.get('evidence')
        if (not isinstance(fragment, str) or not fragment or len(fragment) > 2000
                or verdict not in {'supported', 'contradicted', 'insufficient', 'non_claim'}
                or not isinstance(reason, str) or not reason.strip() or len(reason) > 800
                or not isinstance(refs, list) or len(refs) > 16
                or any(type(n) is not int or not 1 <= n <= evidence_count for n in refs)
                or len(set(refs)) != len(refs)):
            return None
        end = offset + len(fragment)
        if text[offset:end] != fragment:
            return None
        if verdict in {'supported', 'contradicted'} and not refs:
            return None
        # 非断言仅容许空白/标点；数学及其它符号不由字母数字正则排除。
        # 引用编号已由调用方原位遮罩，不能借此遮掉公式或控制字符。
        if verdict == 'non_claim' and any(
                not c.isspace() and not unicodedata.category(c).startswith('P')
                for c in numeric_text[offset:end]):
            return None
        parts.append(dict(text=fragment, span=[offset, end], verdict=verdict,
                          reason=reason, evidence=refs))
        offset = end
    return parts if offset == len(text) else None


def aggregate_parts(parts):
    """任何不足阻止整句支持；明确矛盾优先。仍是模型建议。"""
    verdicts = {p['verdict'] for p in parts}
    if 'contradicted' in verdicts:
        return 'contradicted'
    if 'insufficient' in verdicts:
        return 'insufficient'
    return 'supported' if 'supported' in verdicts else 'non_claim'
