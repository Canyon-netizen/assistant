"""polish skill — 规则化邮件润色（不调 LLM）。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SKILL_NAME = "polish"
SKILL_VERSION = "1.0.0"

VERBOSE_MAP: Dict[str, str] = {
    r"\bin order to\b": "to",
    r"\bat this point in time\b": "now",
    r"\bdue to the fact that\b": "because",
    r"\bin the event that\b": "if",
    r"\bprior to\b": "before",
    r"\bwe are of the opinion that\b": "we think",
    r"\bplease be advised that\b": "",
    r"\bI would like to kindly\b": "I",
}
PASSIVE_RE = re.compile(
    r"\b(?:was|were|is|are|been|being|be)\s+(\w+(?:ed|en)|written|sent|made|held|done)\b",
    re.IGNORECASE,
)
REPEAT_RE = re.compile(r"\b(\w+)(\s+\1)\b", re.IGNORECASE)
SENTENCE_RE = re.compile(r"[^.!?\n]+[.!?\n]")
WORD_RE = re.compile(r"\b\w+\b")


def _scan(text: str, checks: List[str], max_words: int) -> List[Dict[str, Any]]:
    """按 checks 依次扫一遍，返回 issue 列表（span 为字符偏移）。"""
    issues: List[Dict[str, Any]] = []
    if "verbose" in checks:
        for pattern, repl in VERBOSE_MAP.items():
            for m in re.finditer(pattern, text, re.IGNORECASE):
                issues.append(
                    {
                        "type": "verbose",
                        "span": [m.start(), m.end()],
                        "found": m.group(0),
                        "suggest": repl,
                    }
                )
    if "passive" in checks:
        for m in PASSIVE_RE.finditer(text):
            issues.append(
                {
                    "type": "passive",
                    "span": [m.start(), m.end()],
                    "found": m.group(0),
                    "suggest": "改成主动语态：<主语> + 动词",
                }
            )
    if "repeated_word" in checks:
        for m in REPEAT_RE.finditer(text):
            issues.append(
                {
                    "type": "repeated_word",
                    "span": [m.start(), m.end()],
                    "found": m.group(0),
                    "suggest": m.group(1),
                }
            )
    if "long_sentence" in checks:
        for m in SENTENCE_RE.finditer(text):
            n = len(WORD_RE.findall(m.group(0)))
            if n > max_words:
                issues.append(
                    {
                        "type": "long_sentence",
                        "span": [m.start(), m.end()],
                        "found": m.group(0).strip()[:120],
                        "suggest": f"拆成 2-3 句（当前 {n} 词 > {max_words}）",
                    }
                )
    return issues


def apply_fixes(text: str, checks: Optional[List[str]] = None) -> str:
    """只应用可安全机械替换的修复：冗词 + 重复词。被动/长句留给人改。"""
    checks = checks or ["verbose", "repeated_word"]
    out = text
    if "repeated_word" in checks:
        out = REPEAT_RE.sub(r"\1", out)
    if "verbose" in checks:
        for pattern, repl in VERBOSE_MAP.items():
            out = re.sub(pattern, repl, out, flags=re.IGNORECASE)
    return re.sub(r"[ \t]{2,}", " ", out)


def polish(
    text: str,
    checks: Optional[List[str]] = None,
    max_sentence_words: int = 35,
    apply: bool = False,
) -> Dict[str, Any]:
    """润色主入口：返回 issues + 可选改写文本。"""
    checks = checks or ["verbose", "passive", "long_sentence", "repeated_word"]
    if not text or not text.strip():
        return {"issue_count": 0, "score": 100, "issues": [], "char_count": 0}
    issues = _scan(text, checks, max_sentence_words)
    out: Dict[str, Any] = {
        "issue_count": len(issues),
        "score": max(0, 100 - 8 * len(issues)),
        "issues": issues,
        "char_count": len(text),
    }
    if apply:
        out["polished"] = apply_fixes(text, checks)
    return out


@dataclass
class PolishInput:
    text: str
    apply: bool = False
    checks: Optional[List[str]] = None
    max_sentence_words: int = 35


@dataclass
class PolishOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def run(input_data: PolishInput) -> PolishOutput:
    """registry 入口。text 要求非空，空文本返回 error。"""
    if not (input_data.text or "").strip():
        return PolishOutput(result=None, metadata={"error": "text 为空"})
    result = polish(
        input_data.text,
        checks=input_data.checks,
        max_sentence_words=input_data.max_sentence_words,
        apply=input_data.apply,
    )
    return PolishOutput(result=result, metadata={})


def to_dict(obj: PolishOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> PolishOutput:
    """Deserialize from dict."""
    if "error" in data:
        return PolishOutput(result=None, metadata=data)
    return PolishOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("polish", lambda inp: to_dict(run(inp)))
