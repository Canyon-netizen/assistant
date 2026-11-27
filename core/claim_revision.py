"""修订输出严格解析；不把格式有效等同于内容正确。"""
import json


def _decode(output):
    if not isinstance(output, dict) or output.get("truncated"):
        raise ValueError("模型输出截断或格式不可用")
    raw = output.get("text")
    if not isinstance(raw, str) or len(raw) > 16_000:
        raise ValueError("修订输出无法判读")
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("修订输出字段重复")
            obj[key] = value
        return obj
    return json.loads(raw, object_pairs_hook=unique,
                      parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))


def parse_revision(output):
    data = _decode(output)
    text = data.get("text") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or set(data) != {"text"}
            or not isinstance(text, str) or not text.strip() or len(text) > 2_000):
        raise ValueError("修订输出缺少有效句子或超过长度上限")
    return text


def compose_qualifier_patch(original, targets, replacements):
    """目标由软件绑定；模型不能选跨度，所有非目标原字逐字保留。"""
    if not isinstance(original, str) or not 1 <= len(original) <= 2_000:
        raise ValueError("原句不在局部编辑预算内")
    if not isinstance(targets, list) or not 1 <= len(targets) <= 16:
        raise ValueError("限定编辑目标不可用")
    if not isinstance(replacements, list) or len(replacements) != len(targets):
        raise ValueError("必须完整覆盖全部目标")
    chunks, cursor = [], 0
    for i, (target, replacement) in enumerate(zip(targets, replacements), 1):
        span = target.get("span") if isinstance(target, dict) else None
        if (not isinstance(span, list) or len(span) != 2
                or any(type(x) is not int for x in span)
                or not cursor <= span[0] < span[1] <= len(original)
                or target.get("target_id") != f"t{i}"
                or target.get("text") != original[span[0]:span[1]]):
            raise ValueError("目标编号、原字或跨度失效")
        if (not isinstance(replacement, dict) or set(replacement) != {"target_id", "text"}
                or replacement["target_id"] != target["target_id"]):
            raise ValueError("替换编号不完整或顺序错误")
        text = replacement["text"]
        if (not isinstance(text, str) or not text.strip() or len(text) > 160
                or text == target["text"] or any(c in text for c in "[]\n\r`")):
            raise ValueError("替换必须是改变后的短语，不含引用、换行或代码")
        chunks.extend([original[cursor:span[0]], text])
        cursor = span[1]
    chunks.append(original[cursor:])
    result = "".join(chunks)
    if len(result) > 2_000:
        raise ValueError("组合新句超过核查预算")
    return result


def parse_qualifier_patch(output, original, targets):
    data = _decode(output)
    if not isinstance(data, dict) or set(data) != {"replacements"}:
        raise ValueError("局部替换结构不可用")
    replacements = data["replacements"]
    return compose_qualifier_patch(original, targets, replacements), replacements
