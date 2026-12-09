"""tone_adjust skill — 语气档位改写。"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

SKILL_NAME = "tone_adjust"
SKILL_VERSION = "1.1.0"

TONE_PRESETS: Dict[str, List[Tuple[str, str]]] = {
    "formal": [
        (r"^\s*Hi\b", "Dear"),
        (r"\bThanks a lot\b", "Thank you very much"),
        (r"\bThanks\b", "Thank you"),
        (r"\bASAP\b", "at your earliest convenience"),
        (r"\bcan't\b", "cannot"),
        (r"\bwon't\b", "will not"),
        (r"\bCheer(s)?\b", "Best regards"),
        (r"\bjust wanted to\b", "I would like to"),
    ],
    "neutral": [
        (r"^\s*Dear\b", "Hi"),
        (r"\bat your earliest convenience\b", "when you have time"),
        (r"\bI would like to kindly\b", "I would like to"),
        (r"\bBest regards\b", "Best"),
    ],
    "casual": [
        (r"^\s*Dear\b", "Hi"),
        (r"\bI would like to\b", "I'd like to"),
        (r"\bI am\b", "I'm"),
        (r"\bdo not\b", "don't"),
        (r"\bat your earliest convenience\b", "when you get a chance"),
        (r"\bBest regards\b", "Cheers"),
    ],
}

SIGNATURE_RE = re.compile(r"^(--\s*$)", re.MULTILINE)


def _split_signature(text: str, keep_signature: bool) -> Tuple[str, str]:
    """把 '-- ' 之后的签名块切出来，避免机器改写签名/联系方式。"""
    if not keep_signature:
        return text, ""
    m = SIGNATURE_RE.search(text)
    if not m:
        return text, ""
    return text[: m.start()], text[m.start():]


def adjust_tone(
    text: str,
    tone: str,
    keep_signature: bool = True,
) -> Dict[str, Any]:
    """按 tone 预设改写，返回 ops + unified diff + 改写结果。"""
    if tone not in TONE_PRESETS:
        return {"error": f"未知语气: {tone}", "available": sorted(TONE_PRESETS)}
    head, tail = _split_signature(text, keep_signature)
    ops: List[Dict[str, Any]] = []
    out = head
    for pattern, repl in TONE_PRESETS[tone]:
        for m in re.finditer(pattern, out, re.IGNORECASE | re.MULTILINE):
            ops.append(
                {"found": m.group(0).strip(), "suggest": repl, "span": [m.start(), m.end()]}
            )
        out = re.sub(pattern, repl, out, flags=re.IGNORECASE | re.MULTILINE)
    out += tail
    diff = "\n".join(
        difflib.unified_diff(
            text.splitlines(),
            out.splitlines(),
            fromfile="before",
            tofile=f"after:{tone}",
            lineterm="",
        )
    )
    return {
        "tone": tone,
        "ops": ops,
        "diff": diff,
        "polished": out,
        "changed_char_count": sum(len(o["suggest"]) - len(o["found"]) for o in ops),
    }


@dataclass
class ToneAdjustInput:
    text: str
    tone: Optional[str] = None
    apply: bool = True
    keep_signature: bool = True


@dataclass
class ToneAdjustOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def run(input_data: ToneAdjustInput) -> ToneAdjustOutput:
    """统一入口：给了 tone 就改写，否则退回 polish 的 lint 模式。"""
    if not (input_data.text or "").strip():
        return ToneAdjustOutput(result=None, metadata={"error": "text 为空"})
    if not input_data.tone:
        # Fall back to polish for lint mode
        from skills.media.polish import polish

        result = polish(input_data.text)
        return ToneAdjustOutput(result=result, metadata={})
    out = adjust_tone(input_data.text, input_data.tone, keep_signature=input_data.keep_signature)
    if "error" in out or not input_data.apply:
        return ToneAdjustOutput(result=None, metadata=out)
    return ToneAdjustOutput(result=out, metadata={})


def to_dict(obj: ToneAdjustOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> ToneAdjustOutput:
    """Deserialize from dict."""
    if "error" in data:
        return ToneAdjustOutput(result=None, metadata=data)
    return ToneAdjustOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("tone_adjust", lambda inp: to_dict(run(inp)))
