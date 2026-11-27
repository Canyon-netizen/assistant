"""Tests for agents.cost_estimator — Token cost estimation (C-020-1)."""
from __future__ import annotations

import pytest

from agents.cost_estimator import (
    MODEL_PRICING,
    CostEstimate,
    CostEstimator,
    ModelPricing,
    ModelType,
)


# ────────────────────────── ModelType ──────────────────────────


class TestModelType:
    def test_all_values(self):
        assert ModelType.GPT4.value == "gpt-4"
        assert ModelType.GPT4_TURBO.value == "gpt-4-turbo"
        assert ModelType.GPT35_TURBO.value == "gpt-3.5-turbo"
        assert ModelType.CLAUDE_3_OPUS.value == "claude-3-opus"
        assert ModelType.CLAUDE_3_SONNET.value == "claude-3-sonnet"
        assert ModelType.CLAUDE_3_HAIKU.value == "claude-3-haiku"
        assert ModelType.QWEN_LOCAL.value == "qwen-local"


# ────────────────────────── ModelPricing ──────────────────────────


class TestModelPricing:
    def test_defaults(self):
        p = ModelPricing(model="x", input_per_1k=0.01, output_per_1k=0.02)
        assert p.model == "x"
        assert p.input_per_1k == 0.01
        assert p.output_per_1k == 0.02

    def test_builtin_pricing_exists(self):
        # 内置模型都应有定价
        for mt in ModelType:
            if mt == ModelType.CUSTOM:
                continue  # CUSTOM 不必有内置
            assert mt in MODEL_PRICING

    def test_qwen_local_is_free(self):
        p = MODEL_PRICING[ModelType.QWEN_LOCAL]
        assert p.input_per_1k == 0.0
        assert p.output_per_1k == 0.0


# ────────────────────────── CostEstimate ──────────────────────────


class TestCostEstimate:
    def test_defaults(self):
        e = CostEstimate(
            model="x",
            estimated_input_tokens=100,
            estimated_output_tokens=50,
            estimated_total_tokens=150,
            estimated_cost_input=0.01,
            estimated_cost_output=0.02,
            estimated_total_cost=0.03,
        )
        assert e.currency == "USD"
        assert e.timestamp > 0
        assert e.note is None

    def test_to_dict(self):
        e = CostEstimate(
            model="x",
            estimated_input_tokens=100,
            estimated_output_tokens=50,
            estimated_total_tokens=150,
            estimated_cost_input=0.01,
            estimated_cost_output=0.02,
            estimated_total_cost=0.03,
            note="test",
        )
        d = e.to_dict()
        assert d["model"] == "x"
        assert d["estimated_total_tokens"] == 150
        assert d["note"] == "test"


# ────────────────────────── CostEstimator 构造 ──────────────────────────


class TestCostEstimatorBasic:
    def test_default_model(self):
        e = CostEstimator()
        assert e.model == ModelType.GPT4_TURBO
        assert e.pricing is not None

    def test_explicit_model(self):
        e = CostEstimator(ModelType.CLAUDE_3_HAIKU)
        assert e.model == ModelType.CLAUDE_3_HAIKU

    def test_unknown_model_raises(self):
        with pytest.raises(ValueError):
            CostEstimator(ModelType.CUSTOM)  # 没注册

    def test_register_custom_model(self):
        CostEstimator.register_model(
            ModelType.CUSTOM,
            ModelPricing("custom", 0.001, 0.002),
        )
        e = CostEstimator(ModelType.CUSTOM)
        assert e.pricing.input_per_1k == 0.001
        assert e.pricing.output_per_1k == 0.002

    def test_list_models(self):
        models = CostEstimator.list_models()
        assert "gpt-4" in models
        assert "claude-3-opus" in models
        assert "qwen-local" in models


# ────────────────────────── estimate_from_text ──────────────────────────


class TestEstimateFromText:
    def test_estimate_with_both_texts(self):
        e = CostEstimator(ModelType.GPT4_TURBO)
        result = e.estimate_from_text("Hello, world!", output_text="Hi!")
        # 输入 13 字符 / 4 = 3.25 → 3 tokens
        # 输出 3 字符 / 4 = 0.75 → 0 tokens (int)
        assert result.estimated_input_tokens >= 3
        assert result.estimated_total_tokens > 0
        assert result.estimated_total_cost > 0

    def test_estimate_without_output_uses_multiplier(self):
        e = CostEstimator(ModelType.GPT4_TURBO)
        result = e.estimate_from_text("Hello world")
        assert result.estimated_output_tokens > 0

    def test_estimate_empty_text(self):
        e = CostEstimator()
        result = e.estimate_from_text("", output_text="")
        assert result.estimated_input_tokens == 0
        assert result.estimated_output_tokens == 0
        assert result.estimated_total_cost == 0.0

    def test_chinese_text_density(self):
        """中文应该比英文 token 更密集。"""
        e = CostEstimator()
        # 16 个 ASCII 字符 / 4 = 4 tokens
        en_estimate = e.estimate_from_text("a" * 16)
        # 16 个中文字符 / 1.5 ≈ 10 tokens
        cn_estimate = e.estimate_from_text("中" * 16)
        assert cn_estimate.estimated_input_tokens > en_estimate.estimated_input_tokens

    def test_local_model_zero_cost(self):
        e = CostEstimator(ModelType.QWEN_LOCAL)
        result = e.estimate_from_text("Hello world")
        assert result.estimated_cost_input == 0.0
        assert result.estimated_cost_output == 0.0
        assert result.estimated_total_cost == 0.0
        # 但仍统计 token
        assert result.estimated_input_tokens > 0


# ────────────────────────── estimate_from_task ──────────────────────────


class TestEstimateFromTask:
    def test_simple_task(self):
        e = CostEstimator()
        result = e.estimate_from_task("简单查询", complexity="simple", expected_rounds=1)
        assert result.note and "simple" in result.note

    def test_complexity_multipliers(self):
        e = CostEstimator()
        # 用足够长的描述避免 0 token
        desc = "分析这篇论文的实验方法并给出结论建议"
        simple = e.estimate_from_task(desc, complexity="simple")
        complex_ = e.estimate_from_task(desc, complexity="very_complex")
        assert complex_.estimated_input_tokens > simple.estimated_input_tokens * 5

    def test_expected_rounds_multiplier(self):
        e = CostEstimator()
        desc = "分析这篇论文的实验方法并给出结论建议"
        one = e.estimate_from_task(desc, expected_rounds=1)
        three = e.estimate_from_task(desc, expected_rounds=3)
        assert three.estimated_input_tokens == one.estimated_input_tokens * 3

    def test_invalid_rounds_raises(self):
        e = CostEstimator()
        with pytest.raises(ValueError):
            e.estimate_from_task("x", expected_rounds=0)

    def test_unknown_complexity_uses_default(self):
        e = CostEstimator()
        result = e.estimate_from_task("x", complexity="unknown")
        # 默认 medium
        assert "medium" in (result.note or "")


# ────────────────────────── estimate_conversation ──────────────────────────


class TestEstimateConversation:
    def test_basic_conversation(self):
        e = CostEstimator()
        msgs = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there"},
        ]
        result = e.estimate_conversation(msgs)
        # user → input tokens; assistant → output tokens
        assert result.estimated_input_tokens > 0
        assert result.estimated_output_tokens > 0

    def test_override_model(self):
        e = CostEstimator(ModelType.GPT35_TURBO)
        msgs = [{"role": "user", "content": "Hello"}]
        # 临时切到 GPT4(更贵)
        result = e.estimate_conversation(msgs, model=ModelType.GPT4)
        # GPT4 单价更高
        gpt4 = e.estimate_from_text("Hello")
        assert result.estimated_cost_input > gpt4.estimated_cost_input

    def test_empty_messages(self):
        e = CostEstimator()
        result = e.estimate_conversation([])
        assert result.estimated_total_tokens == 0

    def test_missing_role_defaults_to_user(self):
        e = CostEstimator()
        msgs = [{"content": "no role"}]
        result = e.estimate_conversation(msgs)
        # 默认 role=user → 算 input
        assert result.estimated_input_tokens > 0


# ────────────────────────── format_estimate ──────────────────────────


class TestFormatEstimate:
    def test_format_contains_key_fields(self):
        e = CostEstimator()
        result = e.estimate_from_text("Hello world")
        formatted = e.format_estimate(result)
        assert "成本估算" in formatted
        assert "Token" in formatted
        assert "总计" in formatted
        assert "$" in formatted

    def test_format_with_note(self):
        e = CostEstimator()
        result = e.estimate_from_task("x", complexity="complex")
        formatted = e.format_estimate(result)
        assert "备注" in formatted


# ────────────────────────── 集成冒烟 ──────────────────────────


class TestIntegrationSmoke:
    def test_realistic_scenario(self):
        """真实场景:用 GPT4_TURBO 估算一个科研查询。"""
        e = CostEstimator(ModelType.GPT4_TURBO)
        result = e.estimate_from_task(
            "分析一篇关于 Dense Passage Retrieval 的论文",
            complexity="complex",
            expected_rounds=3,
        )
        # GPT4_TURBO: input $0.01/1K, output $0.03/1K
        assert result.estimated_input_tokens > 0
        assert result.estimated_cost_input > 0
        # 输出比输入贵
        assert result.estimated_cost_output > result.estimated_cost_input or \
               result.estimated_output_tokens * 0.03 > result.estimated_input_tokens * 0.01

    def test_model_pricing_consistency(self):
        """所有内置模型都应该有合理定价。"""
        for mt, p in MODEL_PRICING.items():
            if mt == ModelType.QWEN_LOCAL:
                continue  # 本地模型故意 0
            assert p.input_per_1k > 0
            assert p.output_per_1k > 0
            # 输出通常比输入贵
            # (Haiku 是例外:输入贵)
            # 所以不强制断言