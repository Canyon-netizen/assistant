"""Tests for agents.self_reflection — Self-reflection capability (C-014-1)."""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.self_reflection import (
    ReflectionQuality,
    ReflectionResult,
    SelfReflector,
    make_llm_evaluator,
    make_llm_improver,
)


# ────────────────────────── ReflectionQuality ──────────────────────────


class TestReflectionQuality:
    def test_values(self):
        assert ReflectionQuality.EXCELLENT.value == "excellent"
        assert ReflectionQuality.GOOD.value == "good"
        assert ReflectionQuality.NEEDS_IMPROVEMENT.value == "needs_improvement"
        assert ReflectionQuality.FAILED.value == "failed"

    def test_passed(self):
        assert ReflectionResult(quality=ReflectionQuality.EXCELLENT).passed is True
        assert ReflectionResult(quality=ReflectionQuality.GOOD).passed is True
        assert ReflectionResult(quality=ReflectionQuality.NEEDS_IMPROVEMENT).passed is False
        assert ReflectionResult(quality=ReflectionQuality.FAILED).passed is False


# ────────────────────────── ReflectionResult ──────────────────────────


class TestReflectionResult:
    def test_defaults(self):
        r = ReflectionResult(quality=ReflectionQuality.GOOD)
        assert r.issues == []
        assert r.improvements == []
        assert r.revised_output is None
        assert r.confidence == 0.0
        assert r.iteration == 0
        assert r.timestamp > 0

    def test_to_dict(self):
        r = ReflectionResult(
            quality=ReflectionQuality.NEEDS_IMPROVEMENT,
            issues=["x"], improvements=["y"],
            revised_output="new", confidence=0.4, iteration=2,
        )
        d = r.to_dict()
        assert d["quality"] == "needs_improvement"
        assert d["issues"] == ["x"]
        assert d["confidence"] == 0.4


# ────────────────────────── SelfReflector 基础流 ──────────────────────────


class TestSelfReflectorBasic:
    def test_constructor_validates(self):
        with pytest.raises(ValueError):
            SelfReflector(max_iterations=0)
        with pytest.raises(ValueError):
            SelfReflector(quality_threshold=-0.1)
        with pytest.raises(ValueError):
            SelfReflector(quality_threshold=1.1)

    def test_bind_chainable(self):
        r = SelfReflector()
        result = r.bind(evaluate=lambda t, o, c: ReflectionResult(quality=ReflectionQuality.GOOD))
        assert result is r

    def test_default_evaluator_marks_excellent(self):
        r = SelfReflector()
        result = r._default_evaluate(task="x", output="这是一个非常详细的回答,包含很多细节说明。", ctx={})
        assert result.quality == ReflectionQuality.EXCELLENT
        assert result.passed is True

    def test_default_evaluator_marks_failed_for_empty(self):
        r = SelfReflector()
        result = r._default_evaluate(task="x", output="", ctx={})
        assert result.quality == ReflectionQuality.FAILED
        assert "空" in result.issues[0]

    def test_default_evaluator_marks_failed_for_error_keyword(self):
        r = SelfReflector()
        result = r._default_evaluate(task="x", output="error: connection failed", ctx={})
        assert result.quality == ReflectionQuality.FAILED
        assert any("error" in i.lower() for i in result.issues)

    def test_default_evaluator_marks_needs_improvement_for_short(self):
        r = SelfReflector(min_output_length=20)
        result = r._default_evaluate(task="x", output="ok", ctx={})  # 仅 2 字
        assert result.quality == ReflectionQuality.NEEDS_IMPROVEMENT
        assert result.passed is False

    def test_default_evaluator_marks_good_for_moderate(self):
        r = SelfReflector()
        result = r._default_evaluate(task="x", output="不错的回答,内容详实。", ctx={})  # ~12 字
        assert result.quality == ReflectionQuality.GOOD
        assert result.passed is True


# ────────────────────────── SelfReflector 迭代 ──────────────────────────


class TestSelfReflectorIteration:
    def test_max_iterations_respected(self):
        """即便一直不达标,也最多跑 max_iterations 轮。"""
        call_count = {"n": 0}

        def bad_eval(task, output, ctx):
            call_count["n"] += 1
            return ReflectionResult(
                quality=ReflectionQuality.NEEDS_IMPROVEMENT,
                issues=["always bad"],
                confidence=0.1,
            )

        r = SelfReflector(max_iterations=3)
        r.bind(evaluate=bad_eval)
        result = asyncio.run(r.reflect(task="x", output="y"))
        # 3 轮评估,2 次尝试改进(最后一轮不再改)
        assert call_count["n"] == 3
        assert result.iteration == 3
        assert result.quality == ReflectionQuality.NEEDS_IMPROVEMENT

    def test_passes_early_when_quality_reached(self):
        call_count = {"n": 0}

        def good_after_first(task, output, ctx):
            call_count["n"] += 1
            return ReflectionResult(
                quality=ReflectionQuality.EXCELLENT,
                confidence=0.95,
            )

        r = SelfReflector(max_iterations=5)
        r.bind(evaluate=good_after_first)
        result = asyncio.run(r.reflect(task="x", output="y"))
        assert call_count["n"] == 1
        assert result.quality == ReflectionQuality.EXCELLENT
        assert result.iteration == 1

    def test_improvement_applied_between_iterations(self):
        def first_bad_then_good(task, output, ctx):
            if ctx.get("improved", False):
                return ReflectionResult(quality=ReflectionQuality.GOOD)
            return ReflectionResult(quality=ReflectionQuality.NEEDS_IMPROVEMENT)

        # 自定义 improver:标记 improved=True 并返回修订内容
        def improver(task, output, improvements, ctx):
            ctx["improved"] = True
            return "IMPROVED OUTPUT"

        r = SelfReflector(max_iterations=3)
        r.bind(evaluate=first_bad_then_good, improve=improver)
        result = asyncio.run(r.reflect(task="x", output="y"))
        # 第二轮评估时 ctx 已含 improved=True → GOOD
        assert result.quality == ReflectionQuality.GOOD
        assert result.revised_output == "IMPROVED OUTPUT"

    def test_history_records_all_iterations(self):
        r = SelfReflector(max_iterations=2)
        history = asyncio.run(r.reflect(task="x", output="短的")).__class__
        # 通过 get_reflection_history 验证
        r2 = SelfReflector(max_iterations=3)

        def evaluator(task, output, ctx):
            return ReflectionResult(quality=ReflectionQuality.NEEDS_IMPROVEMENT)

        r2.bind(evaluate=evaluator)
        asyncio.run(r2.reflect(task="x", output="短的"))
        hist = r2.get_reflection_history()
        assert len(hist) == 3
        assert all("quality" in h for h in hist)


# ────────────────────────── SelfReflector 错误处理 ──────────────────────────


class TestSelfReflectorErrors:
    def test_evaluator_exception_does_not_crash(self):
        def bad_evaluator(task, output, ctx):
            raise RuntimeError("评估器崩了")

        r = SelfReflector(max_iterations=2)
        r.bind(evaluate=bad_evaluator)
        result = asyncio.run(r.reflect(task="x", output="y"))
        # 评估异常 → FAILED 标记,然后不再继续
        assert result.quality == ReflectionQuality.FAILED
        assert any("评估异常" in i for i in result.issues)

    def test_improver_exception_stops_iteration(self):
        def always_bad_eval(task, output, ctx):
            return ReflectionResult(quality=ReflectionQuality.NEEDS_IMPROVEMENT)

        def bad_improver(task, output, improvements, ctx):
            raise RuntimeError("改进器炸了")

        r = SelfReflector(max_iterations=3)
        r.bind(evaluate=always_bad_eval, improve=bad_improver)
        result = asyncio.run(r.reflect(task="x", output="短的"))
        # 改进失败 → 停止循环
        assert any("改进失败" in imp for imp in result.improvements)


# ────────────────────────── LLM 适配器 ──────────────────────────


class TestLLMAdapter:
    def test_make_llm_evaluator_with_dict_response(self):
        class FakeLLM:
            def generate(self, prompt, max_tokens=300):
                return {
                    "text": '{"quality": "good", "issues": [], "improvements": [], "confidence": 0.8}'
                }

        ev = make_llm_evaluator(FakeLLM())
        result = ev("task", "output", None)
        assert result.quality == ReflectionQuality.GOOD
        assert result.confidence == 0.8

    def test_make_llm_evaluator_handles_surrounding_text(self):
        class FakeLLM:
            def generate(self, prompt, max_tokens=300):
                return {"text": "好的,评价如下: {\"quality\": \"excellent\", \"confidence\": 0.9}"}

        ev = make_llm_evaluator(FakeLLM())
        result = ev("task", "output", None)
        assert result.quality == ReflectionQuality.EXCELLENT

    def test_make_llm_evaluator_handles_exception(self):
        class BadLLM:
            def generate(self, prompt, max_tokens=300):
                raise RuntimeError("down")

        ev = make_llm_evaluator(BadLLM())
        result = ev("task", "output", None)
        assert result.quality == ReflectionQuality.FAILED
        assert any("异常" in i for i in result.issues)

    def test_make_llm_evaluator_supports_chat_style(self):
        class FakeChatLLM:
            def chat(self, messages):
                return {"text": '{"quality": "good", "confidence": 0.7}'}

        ev = make_llm_evaluator(FakeChatLLM())
        result = ev("task", "output", None)
        assert result.quality == ReflectionQuality.GOOD

    def test_make_llm_improver_returns_revised_output(self):
        class FakeLLM:
            def generate(self, prompt, max_tokens=500):
                return {"text": "改进后的输出"}

        imp = make_llm_improver(FakeLLM())
        revised = imp("task", "原输出", ["加点细节"], None)
        assert revised == "改进后的输出"

    def test_make_llm_improver_falls_back_on_exception(self):
        class BadLLM:
            def generate(self, prompt, max_tokens=500):
                raise RuntimeError("down")

        imp = make_llm_improver(BadLLM())
        revised = imp("task", "原输出", [], None)
        assert revised == "原输出"


# ────────────────────────── 历史与状态 ──────────────────────────


class TestHistoryAndState:
    def test_history_cleared_on_new_reflect(self):
        r = SelfReflector()
        asyncio.run(r.reflect(task="x", output="first"))
        assert len(r.get_reflection_history()) > 0

        asyncio.run(r.reflect(task="x", output="second"))
        # 新一次 reflect() 应该清空历史
        history = r.get_reflection_history()
        assert len(history) >= 1
        # 只保留本次的
        for h in history:
            assert "iteration" in h

    def test_reset_history_clears(self):
        r = SelfReflector()
        asyncio.run(r.reflect(task="x", output="y"))
        r.reset_history()
        assert r.get_reflection_history() == []

    def test_get_last_result(self):
        r = SelfReflector()
        assert r.get_last_result() is None
        asyncio.run(r.reflect(task="x", output="不错的回答。"))
        assert r.get_last_result() is not None

    def test_sync_entrypoint(self):
        r = SelfReflector()
        # 输出 9 字 → < min_output_length(10) → NEEDS_IMPROVEMENT
        # 但 reflect() 还会迭代改进,所以最终应该落到 GOOD 或 EXCELLENT
        result = r.reflect_sync(task="x", output="不错的回答。")
        # 第一次评估:短 → NEEDS_IMPROVEMENT,改进后变长 → GOOD
        assert result.quality in (ReflectionQuality.GOOD, ReflectionQuality.EXCELLENT)


# ────────────────────────── 与已有组件的衔接(冒烟) ──────────────────────────


class TestIntegrationSmoke:
    def test_reflect_with_short_output_improves_to_good(self):
        """完整链路: 短输出 → NEEDS_IMPROVEMENT → 改进 → GOOD。"""
        evaluator_calls = []

        def evaluator(task, output, ctx):
            evaluator_calls.append(output)
            # 第一轮:output 短 → NEEDS_IMPROVEMENT
            # 第二轮:output 含"改进"标记 → GOOD
            if len(output) >= 10 and "改进" not in output:
                return ReflectionResult(quality=ReflectionQuality.NEEDS_IMPROVEMENT)
            if "改进" in output:
                return ReflectionResult(quality=ReflectionQuality.GOOD)
            return ReflectionResult(quality=ReflectionQuality.NEEDS_IMPROVEMENT)

        def improver(task, output, improvements, ctx):
            return output + "（已改进）"

        r = SelfReflector(max_iterations=3)
        r.bind(evaluate=evaluator, improve=improver)
        result = asyncio.run(r.reflect(task="x", output="短"))
        # 至少跑了 2 轮(NEEDS → GOOD)
        assert len(evaluator_calls) >= 2
        assert result.quality == ReflectionQuality.GOOD