"""原字片段编号只绑定出处；不认证模型选择的支持关系。"""


def build_catalog(sources, citations):
    """保留所有已发送字符，每段最多800字符；编号不等于论文来源编号。"""
    rows = []
    for n in citations:
        text = sources[n]['snippet']
        start = 0
        while start < len(text):
            end = min(start + 800, len(text))
            if end < len(text):
                boundary = text.rfind('\n', start + 400, end)
                if boundary >= 0:
                    end = boundary + 1
            rows.append(dict(evidence_id=f'e{len(rows)+1}', n=n,
                             span=[start, end], text=text[start:end]))
            start = end
    return rows


def resolve_catalog_item(item, catalog, claim_id):
    """将编号转换为程序保存的原字引句及分项引句序号；不猜非法编号。"""
    if (not isinstance(item, dict) or type(item.get('id')) is not int
            or item['id'] != claim_id or 'evidence' in item):
        raise ValueError('单句编号或输出协议无效')
    parts = item.get('parts')
    if not isinstance(parts, list) or not 1 <= len(parts) <= 8:
        raise ValueError('逐项结果缺失')
    by_id = {row['evidence_id']: row for row in catalog}
    selected = []
    for part in parts:
        refs = part.get('evidence') if isinstance(part, dict) else None
        if (not isinstance(refs, list) or len(refs) > 16
                or any(not isinstance(r, str) or r not in by_id for r in refs)
                or len(set(refs)) != len(refs)):
            raise ValueError('片段编号无效')
        for ref in refs:
            if ref not in selected:
                selected.append(ref)
    if len(selected) > 16:
        raise ValueError('片段数量超过上限')
    evidence = [dict(n=by_id[r]['n'], quote=by_id[r]['text'], catalog_id=r) for r in selected]
    converted = [dict(p, evidence=[selected.index(r)+1 for r in p['evidence']]) for p in parts]
    return dict(item, evidence=evidence, parts=converted)
