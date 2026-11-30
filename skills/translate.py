"""translate skill — LLM 翻译 + 机器可读片段掩码保护。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

SKILL_NAME = "translate"
SKILL_VERSION = "1.0.0"

PROTECT_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("placeholder", re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")),
    ("url", re.compile(r"https?://[^\s<>)]+")),
    ("email", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
    ("phone_or_id", re.compile(r"(?<![\w#])\+?\d[\d\s\-()]{6,}\d(?!\w)")),
    ("code", re.compile(r"`[^`\n]+`")),
    ("order_id", re.compile(r"\b[A-Z]{1,4}-\d{3,}\b")),
]
SIGNATURE_RE = re.compile(r"^--\s*$.*", re.DOTALL | re.MULTILINE)
TOKEN_TPL = "[[PH_{i}]]"

SYSTEM_PROMPT = (
    "You are a professional email translator. Translate the user's email faithfully "
    "and idiomatically. Tokens of the form [[PH_0]] are protected placeholders: copy "
    "them into the translation verbatim, never translate, reorder or drop them. "
    "Return only the translated email, no explanations."
)


def _mask(text: str, preserve_signature: bool = True) -> Tuple[str, Dict[str, str]]:
    """把受保护片段替换成 [[PH_n]] 哨兵，返回 (掩码文本, 哨兵->原文)。"""
    spans: Dict[str, str] = {}

    def _sub(kind: str, value: str) -> str:
        token = TOKEN_TPL.format(i=len(spans))
        spans[token] = value
        return token

    masked = text
    if preserve_signature:
        m = SIGNATURE_RE.search(masked)
        if m:
            masked = masked[: m.start()] + _sub("signature", m.group(0))
    for _kind, pattern in PROTECT_PATTERNS:
        masked = pattern.sub(lambda m: _sub(_kind, m.group(0)), masked)
    return masked, spans


def _restore(text: str, spans: Dict[str, str]) -> Tuple[str, List[str]]:
    """还原哨兵；LLM 丢掉的哨兵记入 lost。"""
    lost = [t for t in spans if t not in text]
    for token, value in spans.items():
        text = text.replace(token, value)
    return text, lost


@dataclass
class TranslateInput:
    text: str
    target_lang: str
    source_lang: str = "auto"
    preserve_signature: bool = True
    formality: str = "neutral"
    client: Any = None


@dataclass
class TranslateOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def run(input_data: TranslateInput) -> TranslateOutput:
    """翻译邮件正文，保护占位符 / 链接 / 号码 / 签名。"""
    if not (input_data.text or "").strip():
        return TranslateOutput(result=None, metadata={"error": "text 为空"})
    if input_data.client is None:
        try:
            from skills.router import get_default_client

            client = get_default_client()
        except Exception as e:
            return TranslateOutput(result=None, metadata={"error": f"LLM 不可用: {e}"})
    else:
        client = input_data.client

    masked, spans = _mask(input_data.text, preserve_signature=input_data.preserve_signature)
    user = (
        f"source_lang: {input_data.source_lang}\ntarget_lang: {input_data.target_lang}\n"
        f"formality: {input_data.formality}\n\n---\n{masked}"
    )
    try:
        chat_full = getattr(client, "chat_full", None)
        if callable(chat_full):
            translated = chat_full(
                SYSTEM_PROMPT, user, temperature=0.2, thinking=False, reasoning_effort="low",
            )["text"]
        else:
            translated = client.chat(SYSTEM_PROMPT, user, temperature=0.2)
    except Exception as e:
        return TranslateOutput(result=None, metadata={"error": f"LLM 调用失败: {e}"})
    restored, lost = _restore(translated, spans)
    result = {
        "text": restored,
        "target_lang": input_data.target_lang,
        "source_lang": input_data.source_lang,
        "protected_count": len(spans),
        "protected_spans": sorted(set(spans.values())),
        "lost_tokens": lost,
    }
    return TranslateOutput(result=result, metadata={})


def to_dict(obj: TranslateOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> TranslateOutput:
    """Deserialize from dict."""
    if "error" in data:
        return TranslateOutput(result=None, metadata=data)
    return TranslateOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("translate", lambda inp: to_dict(run(inp)))
