"""只在明确指定 /skill 的这一轮应用本机技能正文。"""
from __future__ import annotations

from dataclasses import dataclass
import re

from core.assets.schema import AssetError

_COMMAND = re.compile(r'^/skill(?:\s+([A-Za-z][A-Za-z0-9_-]{0,79})(?:\s+([\s\S]+))?)?$')


_PUBLIC_ERROR = {
    "usage": "请用 /skill 技能名称 加上本轮要处理的问题",
    "unreadable": "无法读取技能文件，请在能力中心检查",
    "unavailable": "技能未发布、未启用或未授权，请在能力中心检查",
}


class _ChatSkillError(AssetError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(_PUBLIC_ERROR[reason])


def public_skill_error(error: AssetError | OSError) -> str:
    reason = error.reason if isinstance(error, _ChatSkillError) else "unreadable"
    return _PUBLIC_ERROR.get(reason, _PUBLIC_ERROR["unreadable"])


@dataclass(frozen=True)
class ChatSkill:
    question: str
    instruction: str

    def model_messages(self, messages: list) -> list:
        return [*messages[:-1], dict(messages[-1], content=self.instruction)]


def chat_skill(message: str) -> ChatSkill | None:
    if message.split(maxsplit=1)[:1] != ['/skill']:
        return None
    match = _COMMAND.fullmatch(message.strip())
    if not match or not match[1] or not match[2] or not match[2].strip():
        raise _ChatSkillError("usage")
    from app.backend.assets_api import get_asset_store

    try:
        asset = get_asset_store().get('skill', match[1])
    except (OSError, ValueError, TypeError) as exc:
        raise _ChatSkillError("unreadable") from exc
    if asset is None or asset.lifecycle_state != 'published' or not (asset.enabled and asset.authorized):
        raise _ChatSkillError("unavailable")
    question = match[2].strip()
    instruction = (
        f"本轮使用已授权的技能 {asset.name}。技能说明是本轮的任务要求，适用现有工具与访问权限。\n\n"
        f"{asset.body}\n\n需要处理的问题\n{question}"
    )
    return ChatSkill(question, instruction)
