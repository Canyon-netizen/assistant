"""上下文预算分配（G2）：system/memory/检索/对话的比例。

本模块负责检索层的上下文预算管理：
- 检索结果的数量限制
- 每个 chunk 的 token 预算
- 检索结果与历史的权衡
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class RetrievalBudget:
    """检索层预算配置。"""
    max_chunks: int = 5  # 最多返回 chunk 数
    max_chunk_tokens: int = 512  # 单个 chunk 最大 token
    total_retrieval_tokens: int = 2048  # 检索部分总 token 预算


@dataclass
class ContextBudget:
    """完整上下文预算（用于检索+生成）。"""
    window: int = 131072  # 128k 窗口
    system: int = 4096
    memory: int = 8192
    retrieved: int = 61440
    history: int = 20480
    output: int = 8192
    buffer: int = 28672

    def check(self) -> None:
        total = sum([self.system, self.memory, self.retrieved,
                     self.history, self.output, self.buffer])
        if total > self.window:
            raise ValueError(f"预算超窗: {total} > {self.window}")


def count_tokens(text: str) -> int:
    """粗估 token：中文 ~1.5 字/token，英文 ~3.5 字符/token。"""
    cjk = sum(1 for c in text if "一" <= c <= "鿿")
    other = len(text) - cjk
    return int(cjk / 1.5 + other / 3.5) + 8


def fit_retrieved_chunks(chunks: List[Dict[str, Any]],
                         budget: RetrievalBudget) -> List[Dict[str, Any]]:
    """将检索结果裁剪到预算内。"""
    kept: List[Dict[str, Any]] = []
    used_tokens = 0

    for c in chunks[:budget.max_chunks]:
        text = c.get("text", "")
        tokens = count_tokens(text)

        if used_tokens + tokens > budget.total_retrieval_tokens:
            # 截断
            remain = budget.total_retrieval_tokens - used_tokens
            if remain > 100:
                chars = int(remain * 3.5)
                kept.append({**c, "text": text[:chars] + "\n[已截断]"})
            break

        kept.append(c)
        used_tokens += tokens

    return kept


def allocate_retrieval_budget(
    total_window: int = 131072,
    retrieved_ratio: float = 0.5,
) -> int:
    """根据窗口大小分配检索预算。"""
    return int(total_window * retrieved_ratio)


if __name__ == "__main__":
    budget = RetrievalBudget()
    print(f"检索预算: max_chunks={budget.max_chunks}, "
          f"total_tokens={budget.total_retrieval_tokens}")

    ctx = ContextBudget()
    ctx.check()
    print(f"上下文预算验证通过，总计 {ctx.window} tokens")
