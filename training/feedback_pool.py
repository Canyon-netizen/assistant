"""训练样本池高级接口（G-011）。

基于 training.pool 的底层功能，提供更友好的入池接口。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from training.pool import (  # noqa: F401
    POOL_DIR,
    add_sample,
    export_all,
    from_feedback,
    from_skill_outcome,
    stats,
)


def add_conversation_sample(
    sample_type: str,
    messages: List[Dict[str, Any]],
    meta: Optional[Dict[str, Any]] = None,
) -> bool:
    """添加对话样本的便捷包装。

    Args:
        sample_type: sft_positive / sft_negative / skill_ok / skill_fix
        messages: 对话消息列表
        meta: 额外元数据
    """
    return add_sample(sample_type, messages, meta)


def add_rating_feedback(
    messages: List[Dict[str, Any]],
    rating: str,
    reason: str = "",
) -> bool:
    """从用户评级生成训练样本。

    Args:
        messages: 对话消息列表
        rating: like / dislike
        reason: 用户可选的反馈理由
    """
    return from_feedback(messages, rating, reason)


def add_skill_feedback(
    skill: str,
    inputs: Dict[str, Any],
    output: str,
    ok: bool,
    fixed_output: Optional[str] = None,
) -> bool:
    """从 skill 执行结果生成训练样本。

    Args:
        skill: skill 名称
        inputs: skill 输入参数
        output: skill 输出
        ok: 是否成功执行
        fixed_output: 修复后的输出（失败 + 修复 = 黄金样本）
    """
    return from_skill_outcome(skill, inputs, output, ok, fixed_output)


def get_pool_stats() -> Dict[str, int]:
    """获取各类型样本数量。"""
    return stats()


def export_pool(dest: str) -> int:
    """导出整个训练池到指定目录。"""
    return export_all(dest)
