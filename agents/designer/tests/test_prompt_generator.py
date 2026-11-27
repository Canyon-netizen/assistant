"""Tests for agents.designer.prompt_generator — Specialized prompts (C-042-1)."""
from __future__ import annotations

import pytest

from agents.designer.prompt_generator import (
    PROMPT_TEMPLATES,
    PromptConfig,
    PromptGenerator,
    TaskType,
)


class TestTaskType:
    def test_values(self):
        assert TaskType.CODE_GENERATION.value == "code_generation"
        assert TaskType.QUESTION_ANSWER.value == "question_answer"
        assert TaskType.TRANSLATION.value == "translation"


class TestPromptConfig:
    def test_defaults(self):
        c = PromptConfig(task_type=TaskType.QUESTION_ANSWER)
        assert c.requirement == ""
        assert c.examples == []
        assert c.constraints == []
        assert c.style is None


class TestBuiltinTemplates:
    def test_all_task_types_have_templates(self):
        for tt in TaskType:
            assert tt in PROMPT_TEMPLATES
            assert len(PROMPT_TEMPLATES[tt]) > 0


class TestPromptGenerator:
    def test_basic_generation(self):
        gen = PromptGenerator()
        result = gen.generate(PromptConfig(
            task_type=TaskType.QUESTION_ANSWER,
            requirement="什么是 RAG?",
        ))
        assert "什么是 RAG?" in result
        assert "回答" in result or "引用" in result

    def test_with_context(self):
        gen = PromptGenerator()
        result = gen.generate(PromptConfig(
            task_type=TaskType.QUESTION_ANSWER,
            requirement="x",
            context="相关背景知识",
        ))
        assert "背景" in result
        assert "相关背景知识" in result

    def test_with_examples(self):
        gen = PromptGenerator()
        result = gen.generate(PromptConfig(
            task_type=TaskType.CODE_GENERATION,
            requirement="写一个 hello world",
            examples=["print('hi')"],
        ))
        assert "示例" in result
        assert "print('hi')" in result

    def test_with_constraints(self):
        gen = PromptGenerator()
        result = gen.generate(PromptConfig(
            task_type=TaskType.ANALYSIS,
            requirement="分析这段代码",
            constraints=["时间复杂度", "空间复杂度"],
        ))
        assert "约束" in result
        assert "时间复杂度" in result

    def test_register_custom_template(self):
        gen = PromptGenerator()
        gen.register(TaskType.SUMMARIZATION, ["自定义模板: {requirement}"])
        result = gen.generate(PromptConfig(
            task_type=TaskType.SUMMARIZATION, requirement="x",
        ))
        assert "自定义模板: x" in result

    def test_unknown_task_type_raises(self):
        # 用空 templates 测试
        gen = PromptGenerator(templates={})
        with pytest.raises(ValueError):
            gen.generate(PromptConfig(task_type=TaskType.CODE_GENERATION))

    def test_code_generation_uses_language(self):
        gen = PromptGenerator()
        result = gen.generate(PromptConfig(
            task_type=TaskType.CODE_GENERATION,
            requirement="排序",
            language="Rust",
        ))
        assert "Rust" in result

    def test_translation_uses_language(self):
        gen = PromptGenerator()
        result = gen.generate(PromptConfig(
            task_type=TaskType.TRANSLATION,
            requirement="hello",
            language="中文",
        ))
        assert "中文" in result

    def test_style_in_creative_writing(self):
        gen = PromptGenerator()
        result = gen.generate(PromptConfig(
            task_type=TaskType.CREATIVE_WRITING,
            requirement="一段关于秋天的文字",
            style="诗意",
        ))
        assert "诗意" in result


# ────────── AutoPromptGenerator (C-098) ──────────


from agents.designer.prompt_generator import AutoPromptGenerator, PromptTemplate


class TestAutoPromptGenerator:
    def test_generate_qa(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("回答这个问题")
        assert "问答" in prompt or "回答" in prompt

    def test_generate_summary(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("总结这段文字")
        assert "总结" in prompt or "摘要" in prompt

    def test_generate_with_examples(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("summary", examples=[("input1", "output1")])
        assert "示例" in prompt

    def test_register_template(self):
        gen = AutoPromptGenerator()
        gen.register_template("custom", "Task: {task}", "custom task")
        prompt = gen.generate_with_placeholder("custom", {"task": "do something"})
        assert "do something" in prompt

    def test_generate_translation(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("翻译这段话")
        assert "翻译" in prompt

    def test_generate_code(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("写一段代码")
        assert "代码" in prompt

    def test_generate_analysis(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("分析这个问题")
        assert "分析" in prompt

    def test_generate_reasoning(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("推理这个结论")
        assert "推理" in prompt or "逐步" in prompt

    def test_generate_default(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate("做一些事情")
        assert "处理" in prompt or "任务" in prompt

    def test_generate_with_placeholder_custom(self):
        gen = AutoPromptGenerator()
        prompt = gen.generate_with_placeholder("summary", {"content": "test content"})
        assert "test content" in prompt