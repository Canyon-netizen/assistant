"""反馈路由到正确的训练池（G-011）。

根据反馈类型自动路由到对应的训练池。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from training.pool import add_sample  # noqa: F401


def route_feedback(
    feedback_type: str,
    messages: List[Dict[str, Any]],
    meta: Optional[Dict[str, Any]] = None,
) -> bool:
    """根据反馈类型路由到对应训练池。

    Args:
        feedback_type: 类型标识
            - "positive" / "like" → sft_positive
            - "negative" / "dislike" → sft_negative
            - "skill_success" → skill_ok
            - "skill_fix" → skill_fix
        messages: 消息列表
        meta: 元数据
    """
    type_map = {
        "positive": "sft_positive",
        "like": "sft_positive",
        "negative": "sft_negative",
        "dislike": "sft_negative",
        "skill_success": "skill_ok",
        "skill_fix": "skill_fix",
    }
    pool_type = type_map.get(feedback_type)
    if not pool_type:
        return False
    return add_sample(pool_type, messages, meta)


def route_skill_feedback(
    skill: str,
    inputs: Dict[str, Any],
    output: str,
    success: bool,
    fixed_output: Optional[str] = None,
) -> bool:
    """路由 skill 反馈到对应池。

    Args:
        skill: skill 名称
        inputs: 输入参数
        output: 输出
        success: 是否成功
        fixed_output: 修复后的输出
    """
    if success:
        messages = [
            {"role": "user", "content": str(inputs)},
            {"role": "assistant", "content": output},
        ]
        return add_sample("skill_ok", messages, {"skill": skill})

    if fixed_output:
        messages = [
            {"role": "user", "content": str(inputs)},
            {"role": "assistant", "content": fixed_output},
        ]
        return add_sample("skill_fix", messages,
                          {"skill": skill, "failed_output": output[:500]})
    return False
