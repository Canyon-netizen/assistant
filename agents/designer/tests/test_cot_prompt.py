"""Tests for agents.designer.cot_prompt — LLM CoT prompt (C-046-1)."""
from __future__ import annotations

import pytest

from agents.designer.cot_prompt import COT_EXAMPLES, CoTPromptBuilder, CoTStyle


class TestCoTStyle:
    def test_all_styles(self):
        assert CoTStyle.BASIC.value == "basic"
        assert CoTStyle.STRUCTURED.value == "structured"
        assert CoTStyle.FEW_SHOT.value == "few_shot"


class TestCoTPromptBuilder:
    def test_basic_style(self):
        b = CoTPromptBuilder(CoTStyle.BASIC)
        result = b.build("什么是 RAG?")
        assert "什么是 RAG?" in result.prompt
        assert "一步" in result.prompt or "思考" in result.prompt

    def test_structured_style(self):
        b = CoTPromptBuilder(CoTStyle.STRUCTURED)
        result = b.build("什么是 RAG?")
        assert "步骤 1" in result.prompt
        assert "步骤 2" in result.prompt
        assert "步骤 3" in result.prompt

    def test_structured_with_domain(self):
        b = CoTPromptBuilder(CoTStyle.STRUCTURED)
        result = b.build("问题", domain="科研")
        assert "[科研]" in result.prompt

    def test_zero_shot_style(self):
        b = CoTPromptBuilder(CoTStyle.ZERO_SHOT)
        result = b.build("问题")
        assert "<think>" in result.prompt
        assert "答案" in result.prompt

    def test_few_shot_style(self):
        b = CoTPromptBuilder(CoTStyle.FEW_SHOT)
        result = b.build("新问题")
        # 应包含示例中的关键词
        assert any(e["q"][:5] in result.prompt for e in COT_EXAMPLES)

    def test_self_ask_style(self):
        b = CoTPromptBuilder(CoTStyle.SELF_ASK)
        result = b.build("问题")
        assert "子问题" in result.prompt
        assert "最终答案" in result.prompt

    def test_unknown_style_falls_back_to_structured(self):
        # 模拟无效风格:直接调 _structured
        b = CoTPromptBuilder.__new__(CoTPromptBuilder)
        b.style = "garbage"  # type: ignore
        result = b.build("x")
        # 应该走 fallback 到 structured
        assert "步骤 1" in result.prompt

    def test_token_estimation(self):
        b = CoTPromptBuilder(CoTStyle.BASIC)
        result = b.build("a" * 100)
        assert result.estimated_tokens > 0


class TestExamples:
    def test_examples_exist(self):
        assert len(COT_EXAMPLES) >= 2
        for e in COT_EXAMPLES:
            assert "q" in e and "cot" in e