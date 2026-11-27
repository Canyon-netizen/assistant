"""agents.cost_estimator — Token 消耗与成本估算。

按 C-020-1 规格实现。提供：

- ModelType enum: GPT4 / GPT4_TURBO / GPT35_TURBO / CLAUDE_3_OPUS /
  CLAUDE_3_SONNET / CLAUDE_3_HAIKU / QWEN_LOCAL / CUSTOM
- ModelPricing dataclass: 模型定价(input_per_1k/output_per_1k)
- CostEstimate dataclass: 单次估算结果
- MODEL_PRICING: 内置定价表(可注册自定义模型)
- CostEstimator: 估算器(文本/任务/对话三种方式)

设计要点：
- 字符/token 估算(默认 1 token ≈ 4 字符)
- 复杂度乘数(simple/medium/complex/very_complex)
- 任务轮数乘数(expected_rounds)
- 自定义模型注册(register_custom_model)
- 格式化输出(format_estimate)
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional


# ────────────────────────── 模型类型 ──────────────────────────


class ModelType(str, Enum):
    """模型类型。"""
    GPT4 = "gpt-4"
    GPT4_TURBO = "gpt-4-turbo"
    GPT35_TURBO = "gpt-3.5-turbo"
    CLAUDE_3_OPUS = "claude-3-opus"
    CLAUDE_3_SONNET = "claude-3-sonnet"
    CLAUDE_3_HAIKU = "claude-3-haiku"
    # 本地模型(运行在用户机器上,边际成本 ≈ 0,但仍统计 token 估算)
    QWEN_LOCAL = "qwen-local"
    CUSTOM = "custom"


# ────────────────────────── 定价 ──────────────────────────


@dataclass
class ModelPricing:
    """模型定价(USD / 1K tokens)。"""
    model: str
    input_per_1k: float
    output_per_1k: float


# 内置定价表(价格 USD/1K tokens,实际请查询最新)
MODEL_PRICING: Dict[ModelType, ModelPricing] = {
    ModelType.GPT4: ModelPricing("gpt-4", 0.03, 0.06),
    ModelType.GPT4_TURBO: ModelPricing("gpt-4-turbo", 0.01, 0.03),
    ModelType.GPT35_TURBO: ModelPricing("gpt-3.5-turbo", 0.0015, 0.002),
    ModelType.CLAUDE_3_OPUS: ModelPricing("claude-3-opus", 0.015, 0.075),
    ModelType.CLAUDE_3_SONNET: ModelPricing("claude-3-sonnet", 0.003, 0.015),
    ModelType.CLAUDE_3_HAIKU: ModelPricing("claude-3-haiku", 0.00025, 0.00125),
    # 本地 qwen:0(运行在用户机器上,但仍统计 token 用于容量规划)
    ModelType.QWEN_LOCAL: ModelPricing("qwen-local", 0.0, 0.0),
}


# ────────────────────────── 估算结果 ──────────────────────────


@dataclass
class CostEstimate:
    """成本估算结果。"""
    model: str
    estimated_input_tokens: int
    estimated_output_tokens: int
    estimated_total_tokens: int
    estimated_cost_input: float
    estimated_cost_output: float
    estimated_total_cost: float
    currency: str = "USD"
    timestamp: float = field(default_factory=time.time)
    note: Optional[str] = None

    def to_dict(self) -> Dict[str, object]:
        return {
            "model": self.model,
            "estimated_input_tokens": self.estimated_input_tokens,
            "estimated_output_tokens": self.estimated_output_tokens,
            "estimated_total_tokens": self.estimated_total_tokens,
            "estimated_cost_input": self.estimated_cost_input,
            "estimated_cost_output": self.estimated_cost_output,
            "estimated_total_cost": self.estimated_total_cost,
            "currency": self.currency,
            "timestamp": self.timestamp,
            "note": self.note,
        }


# ────────────────────────── CostEstimator ──────────────────────────


class CostEstimator:
    """成本估算器。

    用法：
        # 默认模型(GPT4_TURBO)
        estimator = CostEstimator()

        # 文本估算
        estimate = estimator.estimate_from_text("Hello, world!", output_text="Hi!")

        # 任务估算(带复杂度)
        estimate = estimator.estimate_from_task("分析代码", complexity="medium", expected_rounds=3)

        # 对话估算
        estimate = estimator.estimate_conversation([
            {"role": "user", "content": "什么是 RAG?"},
            {"role": "assistant", "content": "RAG 是检索增强生成..."},
        ])

        # 本地 qwen 模型(0 成本)
        local = CostEstimator(ModelType.QWEN_LOCAL)

        # 自定义模型
        CostEstimator.register_model(ModelType.CUSTOM, ModelPricing("custom", 0.001, 0.002))
        custom = CostEstimator(ModelType.CUSTOM)
    """

    # Token 估算系数
    CHARS_PER_TOKEN = 4          # 平均 1 token ≈ 4 个字符(英文)
    CHARS_PER_TOKEN_CN = 1.5     # 中文更密集,1.5 字符/token

    COMPLEXITY_MULTIPLIERS = {
        "simple": 1.0,
        "medium": 2.0,
        "complex": 5.0,
        "very_complex": 10.0,
    }

    def __init__(self, model: ModelType = ModelType.GPT4_TURBO) -> None:
        self.model = model
        self.pricing = self._lookup_pricing(model)
        if self.pricing is None:
            raise ValueError(f"Unknown model: {model}")

    # ── 模型注册 ──

    @classmethod
    def register_model(cls, model_type: ModelType, pricing: ModelPricing) -> None:
        """注册/覆盖模型定价。"""
        MODEL_PRICING[model_type] = pricing

    @classmethod
    def list_models(cls) -> List[str]:
        return [m.value for m in MODEL_PRICING.keys()]

    @classmethod
    def _lookup_pricing(cls, model: ModelType) -> Optional[ModelPricing]:
        return MODEL_PRICING.get(model)

    # ── 估算方法 ──

    def estimate_from_text(
        self,
        input_text: str,
        output_text: Optional[str] = None,
        multiplier: float = 1.2,
    ) -> CostEstimate:
        """基于文本长度估算成本。

        参数：
            input_text: 输入文本
            output_text: 输出文本(若不指定,按 input * 0.5 * multiplier 估算)
            multiplier: 输出估算缓冲系数
        """
        input_tokens = self._estimate_tokens(input_text)

        if output_text is not None:
            output_tokens = self._estimate_tokens(output_text)
        else:
            output_tokens = int(input_tokens * 0.5 * multiplier)

        return self._calculate_cost(input_tokens, output_tokens)

    def estimate_from_task(
        self,
        task_description: str,
        complexity: str = "medium",
        expected_rounds: int = 1,
    ) -> CostEstimate:
        """基于任务描述估算成本。

        参数：
            task_description: 任务描述
            complexity: simple/medium/complex/very_complex(未知时 fallback 到 medium)
            expected_rounds: 预计对话轮数
        """
        if expected_rounds < 1:
            raise ValueError(f"expected_rounds must be >= 1, got {expected_rounds}")

        base_tokens = self._estimate_tokens(task_description)

        # 未知 complexity 时显式标记 fallback,便于后续审计
        if complexity in self.COMPLEXITY_MULTIPLIERS:
            mult = self.COMPLEXITY_MULTIPLIERS[complexity]
            actual_complexity = complexity
        else:
            mult = self.COMPLEXITY_MULTIPLIERS["medium"]
            actual_complexity = f"{complexity}→medium"

        input_tokens = int(base_tokens * mult * expected_rounds)
        # 输出按 input 的 0.6 倍
        output_tokens = int(input_tokens * 0.6)

        note = f"complexity={actual_complexity}, rounds={expected_rounds}"
        estimate = self._calculate_cost(input_tokens, output_tokens)
        estimate.note = note
        return estimate

    def estimate_conversation(
        self,
        messages: List[Dict[str, str]],
        model: Optional[ModelType] = None,
    ) -> CostEstimate:
        """估算对话成本。

        参数：
            messages: [{"role": "user"|"assistant", "content": "..."}, ...]
            model: 临时覆盖模型(默认 self.model)
        """
        target_model = model or self.model
        pricing = self._lookup_pricing(target_model)
        if pricing is None:
            raise ValueError(f"Unknown model: {target_model}")

        total_input = 0
        total_output = 0
        for msg in messages:
            content = msg.get("content", "")
            role = msg.get("role", "user")
            tokens = self._estimate_tokens(content)
            if role == "assistant":
                total_output += tokens
            else:
                total_input += tokens

        # 临时切换 pricing 计算
        original_pricing = self.pricing
        self.pricing = pricing
        try:
            return self._calculate_cost(total_input, total_output)
        finally:
            self.pricing = original_pricing

    # ── 内部 ──

    def _estimate_tokens(self, text: str) -> int:
        """估算 token 数量(中英文混合用加权)。"""
        if not text:
            return 0
        # 简化：分别统计中文字符和 ASCII 字符
        cn_count = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
        other_count = len(text) - cn_count
        cn_tokens = cn_count / self.CHARS_PER_TOKEN_CN
        other_tokens = other_count / self.CHARS_PER_TOKEN
        return int(cn_tokens + other_tokens)

    def _calculate_cost(
        self,
        input_tokens: int,
        output_tokens: int,
    ) -> CostEstimate:
        """计算成本。"""
        input_1k = input_tokens / 1000.0
        output_1k = output_tokens / 1000.0

        cost_input = input_1k * self.pricing.input_per_1k
        cost_output = output_1k * self.pricing.output_per_1k
        total_cost = cost_input + cost_output

        return CostEstimate(
            model=self.pricing.model,
            estimated_input_tokens=input_tokens,
            estimated_output_tokens=output_tokens,
            estimated_total_tokens=input_tokens + output_tokens,
            estimated_cost_input=cost_input,
            estimated_cost_output=cost_output,
            estimated_total_cost=total_cost,
        )

    def format_estimate(self, estimate: CostEstimate) -> str:
        """格式化估算结果(中文)。"""
        lines = [
            "📊 成本估算",
            "-----------",
            f"模型: {estimate.model}",
            f"输入 Token: {estimate.estimated_input_tokens:,}",
            f"输出 Token: {estimate.estimated_output_tokens:,}",
            f"总计 Token: {estimate.estimated_total_tokens:,}",
            "",
            "💰 费用",
            "-----------",
            f"输入: ${estimate.estimated_cost_input:.4f}",
            f"输出: ${estimate.estimated_cost_output:.4f}",
            f"总计: ${estimate.estimated_total_cost:.4f} {estimate.currency}",
        ]
        if estimate.note:
            lines.append("")
            lines.append(f"备注: {estimate.note}")
        return "\n".join(lines)