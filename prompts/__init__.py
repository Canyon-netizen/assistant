"""prompts — Prompt 注册表（G-012）。

集中管理所有 prompt：YAML 存储 + 版本号 + 模型族标注 + 快照测试防静默漂移。

子模块：
- registry: 注册表核心（get_prompt, list_all, Prompt 类）
- snapshot: 快照对比（verify_snapshot, save_snapshot, list_changed_prompts）

用法：
    from prompts import get_prompt
    p = get_prompt("router.intent_route")
    text = p.render(skills_description="...", user_query="...")
"""
from prompts.registry import Prompt, get_prompt, list_all  # noqa: F401
from prompts.snapshot import (  # noqa: F401
    compute_digest,
    get_snapshot,
    save_snapshot,
    verify_snapshot,
    list_changed_prompts,
)

__all__ = [
    "Prompt",
    "get_prompt",
    "list_all",
    "compute_digest",
    "get_snapshot",
    "save_snapshot",
    "verify_snapshot",
    "list_changed_prompts",
]
