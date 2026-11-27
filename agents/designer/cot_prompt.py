"""agents.designer.cot_prompt — LLM 层 Chain-of-Thought prompt 设计 (C-046-1)。

注:agents/cot.py 是推理引擎;这里专注于 LLM prompt 层 CoT。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import List, Optional


class CoTStyle(str, Enum):
    BASIC = "basic"               # Let's think step by step.
    STRUCTURED = "structured"     # 分步:1. 分析 2. 推理 3. 结论
    ZERO_SHOT = "zero_shot"       # 不给例子
    FEW_SHOT = "few_shot"         # 给几个例子
    SELF_ASK = "self_ask"         # 引导自我提问


@dataclass
class CoTPromptResult:
    prompt: str
    style: CoTStyle
    estimated_tokens: int = 0


COT_EXAMPLES = [
    {"q": "我有 5 个苹果,吃了 2 个,还剩几个?", "cot": "先想: 5-2=3。答: 还剩 3 个。"},
    {"q": "如果火车 3 小时跑 180 公里,平均时速?", "cot": "想: 180÷3=60。答: 60 km/h。"},
]


class CoTPromptBuilder:
    """CoT prompt 生成器。"""

    def __init__(self, style: CoTStyle = CoTStyle.STRUCTURED) -> None:
        self.style = style

    def build(self, question: str, domain: Optional[str] = None) -> CoTPromptResult:
        if self.style == CoTStyle.BASIC:
            return self._basic(question, domain)
        if self.style == CoTStyle.STRUCTURED:
            return self._structured(question, domain)
        if self.style == CoTStyle.ZERO_SHOT:
            return self._zero_shot(question, domain)
        if self.style == CoTStyle.FEW_SHOT:
            return self._few_shot(question, domain)
        if self.style == CoTStyle.SELF_ASK:
            return self._self_ask(question, domain)
        return self._structured(question, domain)

    def _basic(self, q: str, domain: Optional[str]) -> CoTPromptResult:
        prompt = f"问题: {q}\n\n让我们一步步思考。"
        return CoTPromptResult(prompt=prompt, style=self.style, estimated_tokens=len(prompt) // 4)

    def _structured(self, q: str, domain: Optional[str]) -> CoTPromptResult:
        prefix = f"[{domain}] " if domain else ""
        prompt = (
            f"{prefix}请按以下结构思考并回答:\n"
            f"问题: {q}\n\n"
            f"步骤 1 - 分析: 把问题拆解成子问题\n"
            f"步骤 2 - 推理: 对每个子问题逐步求解\n"
            f"步骤 3 - 综合: 把结果综合成最终答案\n\n"
            f"请先输出思考过程,再给出答案。"
        )
        return CoTPromptResult(prompt=prompt, style=self.style, estimated_tokens=len(prompt) // 4)

    def _zero_shot(self, q: str, domain: Optional[str]) -> CoTPromptResult:
        prompt = (
            f"问题: {q}\n\n"
            f"要求: 先输出推理步骤,再给出最终答案。\n"
            f"格式:\n"
            f"<think>\n[推理步骤]\n</think>\n"
            f"答案: [最终答案]"
        )
        return CoTPromptResult(prompt=prompt, style=self.style, estimated_tokens=len(prompt) // 4)

    def _few_shot(self, q: str, domain: Optional[str]) -> CoTPromptResult:
        examples_str = "\n\n".join(
            f"问题: {e['q']}\n推理: {e['cot']}" for e in COT_EXAMPLES
        )
        prompt = (
            f"以下是几个示例:\n\n{examples_str}\n\n"
            f"现在请按同样方式回答:\n"
            f"问题: {q}\n推理: ?"
        )
        return CoTPromptResult(prompt=prompt, style=self.style, estimated_tokens=len(prompt) // 4)

    def _self_ask(self, q: str, domain: Optional[str]) -> CoTPromptResult:
        prompt = (
            f"问题: {q}\n\n"
            f"请先问自己需要哪些子问题来回答主问题,然后逐一回答:\n"
            f"格式:\n"
            f"子问题 1: ...\n回答: ...\n"
            f"子问题 2: ...\n回答: ...\n"
            f"最终答案: ..."
        )
        return CoTPromptResult(prompt=prompt, style=self.style, estimated_tokens=len(prompt) // 4)