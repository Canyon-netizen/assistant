"""email_draft skill — 模板渲染 + LLM 起草。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SKILL_NAME = "email_draft"
SKILL_VERSION = "1.1.0"

PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")

TEMPLATES: Dict[str, Dict[str, Any]] = {
    "meeting-confirm": {
        "subject": "Meeting confirmation: {topic} ({when})",
        "body": (
            "Hi {recipient},\n\nConfirming our meeting on {when} about {topic}.\n\n"
            "Agenda:\n{agenda}\n\n"
            "Please let me know if the time still works for you.\n\n"
            "Best regards,\n{sender}"
        ),
        "required": ["recipient", "topic", "when"],
    },
    "followup": {
        "subject": "Following up: {topic}",
        "body": (
            "Hi {recipient},\n\nJust following up on {topic}. "
            "Do you have any updates on your side?\n\n"
            "Happy to jump on a quick call if that is easier.\n\nBest regards,\n{sender}"
        ),
        "required": ["recipient", "topic"],
    },
    "intro": {
        "subject": "Introduction: {topic}",
        "body": (
            "Hi {recipient},\n\nI would like to introduce {topic}.\n\n{detail}\n\n"
            "Would you be open to a short chat?\n\nBest regards,\n{sender}"
        ),
        "required": ["recipient", "topic"],
    },
    "apology": {
        "subject": "Apologies regarding {topic}",
        "body": (
            "Hi {recipient},\n\nI am sorry about {topic}. {detail}\n\n"
            "Here is what I will do to make it right: {remedy}\n\nBest regards,\n{sender}"
        ),
        "required": ["recipient", "topic", "remedy"],
    },
}

DEFAULT_VARIABLES: Dict[str, str] = {"agenda": "(none)", "detail": "", "sender": ""}

LLM_SYSTEM_PROMPT = (
    "You are an email drafting assistant. Turn the user's bullet points into ONE "
    "concise professional email. Do not invent facts absent from the points. "
    "Reply with strict JSON only, no markdown fence: "
    '{"subject": str, "subject_alternatives": [str], "body": str}'
)

TONE_HINT = {
    "formal": "Formal business tone, no contractions.",
    "neutral": "Plain professional tone.",
    "casual": "Friendly conversational tone, contractions allowed.",
}


class _SafeDict(dict):
    """缺失占位符保留为 {name}，而不是抛 KeyError。"""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _render_template(template: str, variables: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """渲染模板，返回 subject/body/missing/unused_variables。"""
    tpl = TEMPLATES.get(template)
    if tpl is None:
        return {"error": f"未知模板: {template}", "available": sorted(TEMPLATES)}
    merged = {**DEFAULT_VARIABLES, **{k: str(v) for k, v in (variables or {}).items()}}
    missing = [k for k in tpl["required"] if not merged.get(k)]
    used = set(PLACEHOLDER_RE.findall(tpl["subject"] + tpl["body"]))
    return {
        "template": template,
        "subject": tpl["subject"].format_map(_SafeDict(merged)),
        "body": tpl["body"].format_map(_SafeDict(merged)),
        "missing": missing,
        "unused_variables": sorted(set(merged) - used - set(DEFAULT_VARIABLES)),
    }


def _draft_from_points(
    points: List[str],
    tone: str = "neutral",
    language: str = "en",
    recipient_name: Optional[str] = None,
    sender_name: Optional[str] = None,
    client: Any = None,
) -> Dict[str, Any]:
    """要点 -> 邮件正文 + 主题行建议（LLM 模式）。client 可注入以便测试。"""
    points = [p for p in (points or []) if str(p).strip()]
    if not points:
        return {"error": "points 为空，至少给 1 条要点"}
    if client is None:
        try:
            from skills.router import get_default_client

            client = get_default_client()
        except Exception as e:
            return {"error": f"LLM 不可用: {e}", "fallback": "改用 template 模式"}
    user = json.dumps(
        {
            "points": points,
            "tone": TONE_HINT.get(tone, TONE_HINT["neutral"]),
            "language": language,
            "recipient_name": recipient_name,
            "sender_name": sender_name,
        },
        ensure_ascii=False,
        indent=2,
    )
    try:
        chat_full = getattr(client, "chat_full", None)
        if callable(chat_full):
            raw = chat_full(
                LLM_SYSTEM_PROMPT, user, temperature=0.3, thinking=False, reasoning_effort="low",
            )["text"]
        else:
            raw = client.chat(LLM_SYSTEM_PROMPT, user, temperature=0.3)
    except Exception as e:
        return {"error": f"LLM 调用失败: {e}", "fallback": "改用 template 模式"}
    start, end = raw.find("{"), raw.rfind("}")
    try:
        data = json.loads(raw[start:end + 1]) if start >= 0 and end > start else {}
    except ValueError:
        return {"error": "LLM 输出不是合法 JSON", "raw_preview": raw[:300]}
    body = str(data.get("body") or "").strip()
    if not body:
        return {"error": "LLM 没给出 body", "raw_preview": raw[:300]}
    return {
        "mode": "llm",
        "subject": str(data.get("subject") or "").strip(),
        "subject_alternatives": [str(s) for s in (data.get("subject_alternatives") or [])][:3],
        "body": body,
        "body_char_count": len(body),
        "tone": tone,
        "language": language,
    }


@dataclass
class EmailDraftInput:
    template: Optional[str] = None
    variables: Optional[Dict[str, str]] = None
    points: Optional[List[str]] = None
    tone: str = "neutral"
    language: str = "en"
    recipient_name: Optional[str] = None
    sender_name: Optional[str] = None
    to: Optional[str] = None


@dataclass
class EmailDraftOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def run(input_data: EmailDraftInput) -> EmailDraftOutput:
    """统一入口：有 points 走 LLM，有 template 走规则渲染，都没有则报错。"""
    if input_data.points:
        out = _draft_from_points(
            input_data.points,
            tone=input_data.tone,
            language=input_data.language,
            recipient_name=input_data.recipient_name,
            sender_name=input_data.sender_name,
        )
        if "error" not in out:
            out["mode"] = out.get("mode") or "llm"
            # ⚠ 2026-10-02：`to` 原来**只在 template 分支**被兑现
            # （下面 `if input_data.template:` 那一支）。points 分支 —
            # 也就是 LLM 主路径 —— 完全无视它，调用方传了收件人地址
            # 就静默丢掉，产出一封没有收件人的邮件。
            # 声明在 Input 上、只在半条路上生效，比不声明更糟：
            # 调用方会以为邮件是发给谁的。
            if input_data.to:
                out["to"] = input_data.to
                out["headers"] = {"To": input_data.to, "Subject": out.get("subject", "")}
        return EmailDraftOutput(result=out if "error" not in out else None, metadata=out)
    if input_data.template:
        out = _render_template(input_data.template, input_data.variables)
        if "error" not in out:
            out["mode"] = "template"
            if input_data.to:
                out["to"] = input_data.to
                out["headers"] = {"To": input_data.to, "Subject": out["subject"]}
        return EmailDraftOutput(result=out if "error" not in out else None, metadata=out)
    return EmailDraftOutput(result=None, metadata={"error": "需要 template 或 points 之一"})


def to_dict(obj: EmailDraftOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> EmailDraftOutput:
    """Deserialize from dict."""
    if "error" in data:
        return EmailDraftOutput(result=None, metadata=data)
    return EmailDraftOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("email_draft", lambda inp: to_dict(run(inp)))
