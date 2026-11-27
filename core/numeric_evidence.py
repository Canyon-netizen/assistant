"""C-023-3：显式数值在已验证引句中的同值核对，不推断语义或换算单位。"""
import re
from decimal import Decimal, InvalidOperation

SCOPE = "仅核对常规阿拉伯数值在已验证引句中的同值；单位、指标、条件和关系未验证，不推算或换算。"
MAX_CLAIM = 2_000
MAX_QUOTES = 16
MAX_QUOTE = 800
MAX_VALUES = 128
MAX_DIGITS = 128
MAX_EXPONENT = 128

# 宽匹配后再整段校验，不能把 1,23 拆成两个有效数字。
_CANDIDATE = re.compile(r"[+\-−]?(?:\d+(?:[,.]\d+)*|\.\d+)(?:[eE][+\-−]?\d+)?(?:[ \t]*[%％‰])?")
_VALID = re.compile(r"[+\-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?")
_MASK = re.compile(r"\[[0-9]+\]|https?://[^\s<>]+|\barxiv:\s*[0-9]{4}\.[0-9]{4,5}(?:v[0-9]+)?"
                   r"|(?<![A-Za-z_])(?:[APVH][0-9]{2,4}|(?:RTX|GTX)[0-9]{3,4}|GPT-[0-9]+(?:\.[0-9]+)*|H2O)(?![A-Za-z0-9_]|\.\d)", re.I)
_COMPOUND = re.compile(r"\d\s*(?:[×·]\s*10\s*\^?|\*\s*10\s*\^|[⁰¹²³⁴⁵⁶⁷⁸⁹])|\d\s*/\s*\d")


def unknown_number_check(reason="尚未完成数值证据核对"):
    return {"version": 1, "state": "unknown", "scope": SCOPE, "values": [],
            "missing": [], "unparsed": [], "reason": reason}


def _values(text):
    masked = _MASK.sub(lambda m: " " * len(m[0]), text)
    found, unparsed = [], []
    # 分数、排版指数不能按普通整数拆开后冒充已核对。
    if _COMPOUND.search(masked):
        unparsed.append("分数或排版指数需要人工判读")
    for match in _CANDIDATE.finditer(masked):
        a, b = match.span()
        # 只屏蔽上面明确识别的型号，不能把 BLEU99.9 等无空格的数值漏掉。
        raw = text[a:b]
        token = match[0].replace("−", "-").strip()
        kind = "percentage" if token.endswith(("%", "％")) else "permille" if token.endswith("‰") else "number"
        if kind != "number":
            token = token[:-1].rstrip()
        if (not _VALID.fullmatch(token) or len(re.sub(r"\D", "", token)) > MAX_DIGITS
                or (a and masked[a - 1] in ".,^/")
                or (a and token.startswith(("+", "-")) and masked[a - 1].isdigit())
                or (b < len(masked) and masked[b] in "eE^/")):
            unparsed.append(raw)
            continue
        exponent = re.search(r"[eE]([+\-]?\d+)$", token)
        if exponent and abs(int(exponent[1])) > MAX_EXPONENT:
            unparsed.append(raw)
            continue
        try:
            value = Decimal(token.replace(",", ""))
        except InvalidOperation:
            unparsed.append(raw)
            continue
        # Decimal 不经过 float 或 normalize（后者受默认精度影响）。
        canonical = format(value, "f")
        if "." in canonical:
            canonical = canonical.rstrip("0").rstrip(".")
        if value == 0:
            canonical = "0"
        found.append({"raw": raw, "value": canonical, "kind": kind, "span": [a, b]})
        if len(found) > MAX_VALUES:
            return found[:MAX_VALUES], ["数值数量超过处理上限"]
    return found, unparsed[:MAX_VALUES]


def review_numeric_evidence(claim, quotes):
    """quotes 只能是调用方已经逐字验证的引句，不接收未引用的整段来源。"""
    if (not isinstance(claim, str) or len(claim) > MAX_CLAIM or not isinstance(quotes, list)
            or len(quotes) > MAX_QUOTES
            or any(not isinstance(q, str) or len(q) > MAX_QUOTE for q in quotes)):
        return unknown_number_check("数值核对输入无法判读或超过处理上限")
    values, unparsed = _values(claim)
    references = set()
    quote_errors = []
    for quote in quotes:
        nums, errors = _values(quote)
        references.update((n["kind"], n["value"]) for n in nums)
        quote_errors.extend(errors)
    missing = [n for n in values if (n["kind"], n["value"]) not in references]
    if unparsed or quote_errors:
        state, reason = "needs_review", "回答或引句含未完成判读的数值写法，需人工复核"
    elif missing:
        state, reason = "needs_review", "回答数值未在本次原文引句中找到同值：" + "、".join(n["raw"] for n in missing)
    elif values:
        state, reason = "values_found", "回答的常规数值均在本次引句中找到同值；这不证明语义支持"
    else:
        state, reason = "not_applicable", "未识别到需核对的常规阿拉伯数值"
    return {"version": 1, "state": state, "scope": SCOPE, "values": values, "missing": missing,
            "unparsed": unparsed, "quote_unparsed": quote_errors[:MAX_VALUES], "reason": reason}
