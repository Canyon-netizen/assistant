"""email_template skill — 模板化邮件起草（规则渲染，不调 LLM）。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SKILL_NAME = "email_template"
SKILL_VERSION = "1.0.0"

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


class _SafeDict(dict):
    """缺失占位符保留为 {name}，而不是抛 KeyError。"""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


@dataclass
class EmailTemplateInput:
    template: str
    to: Optional[str] = None
    variables: Optional[Dict[str, str]] = None
    include_missing: bool = True


@dataclass
class EmailTemplateOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def render(template: str, variables: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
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


def run(input_data: EmailTemplateInput) -> EmailTemplateOutput:
    """按模板起草邮件。缺 required 变量时直接返回 error + missing。"""
    out = render(input_data.template, input_data.variables)
    if "error" in out:
        return EmailTemplateOutput(result=None, metadata=out)
    if out["missing"] and not input_data.include_missing:
        return EmailTemplateOutput(
            result=None,
            metadata={"error": "缺少变量: " + ", ".join(out["missing"]), "missing": out["missing"], "template": input_data.template},
        )
    if input_data.to:
        out["to"] = input_data.to
        out["headers"] = {"To": input_data.to, "Subject": out["subject"]}
    out["body_char_count"] = len(out["body"])
    return EmailTemplateOutput(result=out, metadata={})


def to_dict(obj: EmailTemplateOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> EmailTemplateOutput:
    """Deserialize from dict."""
    if "error" in data:
        return EmailTemplateOutput(result=None, metadata=data)
    return EmailTemplateOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("email_template", lambda inp: to_dict(run(inp)))
