"""Tests for agents.cot — Chain of Thought 推理器 (C-011-1)。"""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.cot import (
    CoTReasoner,
    ReasoningTrace,
    StepKind,
    ThoughtStep,
    make_llm_thought_generator,
    make_skill_action_executor,
)


# ────────────────────────── ThoughtStep ──────────────────────────


class TestThoughtStep:
    def test_creation_defaults(self):
        s = ThoughtStep(step_id=1, thought="分析中")
        assert s.step_id == 1
        assert s.thought == "分析中"
        assert s.kind == StepKind.ANALYZE
        assert s.action is None
        assert s.observation is None
        assert s.confidence is None
        assert isinstance(s.metadata, dict)
        assert s.timestamp > 0

    def test_to_dict_roundtrip(self):
        s = ThoughtStep(step_id=2, thought="查询", kind=StepKind.ACT, action="skill:x", observation="ok")
        d = s.to_dict()
        assert d["step_id"] == 2
        assert d["thought"] == "查询"
        assert d["kind"] == "act"  # enum → str
        assert d["action"] == "skill:x"
        assert d["observation"] == "ok"
        # 序列化/反序列化不丢字段
        s2 = ThoughtStep(**{**d, "kind": StepKind(d["kind"])})
        assert s2.thought == s.thought


# ────────────────────────── ReasoningTrace ──────────────────────────


class TestReasoningTrace:
    def test_empty_trace(self):
        t = ReasoningTrace(query="x")
        d = t.to_dict()
        assert d["query"] == "x"
        assert d["steps"] == []
        assert d["answer"] is None
        assert d["finished_reason"] == "max_steps"
        assert d["used_skills"] == []

    def test_json_serializable(self):
        t = ReasoningTrace(
            query="DPR",
            steps=[ThoughtStep(step_id=1, thought="分析 DPR 问题", kind=StepKind.ANALYZE)],
            answer="结论",
            finished_reason="conclusion",
            total_elapsed_ms=12.5,
            used_llm=True,
            used_skills=["arxiv_search"],
        )
        s = json.dumps(t.to_dict(), ensure_ascii=False)
        loaded = json.loads(s)
        assert loaded["query"] == "DPR"
        assert loaded["finished_reason"] == "conclusion"
        assert loaded["used_skills"] == ["arxiv_search"]


# ────────────────────────── CoTReasoner 基础流 ──────────────────────────


class TestCoTReasonerBasic:
    def test_max_steps_must_be_positive(self):
        with pytest.raises(ValueError):
            CoTReasoner(max_steps=0)

    def test_default_degraded_run(self):
        """LLM/action 都未绑定时,走规则降级,跑完 max_steps。"""
        reasoner = CoTReasoner(max_steps=3)
        trace = asyncio.run(reasoner.reason(query="什么是 RAG？"))
        assert len(trace.steps) == 3
        assert trace.used_llm is False
        assert trace.used_skills == []
        # 最后一步应该是结论类别（fallback 文案触发"综上"关键词，提前结束）
        assert trace.steps[-1].kind == StepKind.CONCLUDE
        assert trace.finished_reason in ("max_steps", "conclusion")
        assert trace.answer  # 至少有 fallback 答案

    def test_default_degraded_run_no_conclusion_keyword(self):
        """用不触发关键词的 max_steps=2,真正跑完。"""
        reasoner = CoTReasoner(max_steps=2)
        # 用自定义 keywords 避免 fallback 触发 CONCLUDE
        reasoner.conclusion_keywords = ("ZZZ_NEVER_MATCH",)
        reasoner.action_keywords = ("YYY_NEVER_MATCH",)
        trace = asyncio.run(reasoner.reason(query="x"))
        # 到 max_steps 时强制结论,所以 finished_reason="conclusion" 也合理
        assert trace.finished_reason in ("max_steps", "conclusion")
        assert len(trace.steps) == 2

    def test_conclusion_keyword_short_circuits(self):
        """含"综上"关键词触发提前结束。"""
        def _gen(ctx, q, step):
            return "综上，答案是 42"

        reasoner = CoTReasoner(max_steps=10).bind(generate_thought=_gen)
        trace = asyncio.run(reasoner.reason(query="x"))
        assert len(trace.steps) == 1
        assert trace.finished_reason == "conclusion"
        assert trace.answer == "综上，答案是 42"

    def test_sync_entrypoint(self):
        reasoner = CoTReasoner(max_steps=2)
        trace = reasoner.reason_sync(query="同步测试")
        assert len(trace.steps) == 2
        assert trace.answer


# ────────────────────────── CoTReasoner LLM/Action 绑定 ──────────────────────────


class TestCoTReasonerBind:
    def test_bind_chainable(self):
        reasoner = CoTReasoner(max_steps=2)
        result = reasoner.bind(generate_thought=lambda c, q, s: "思考")
        assert result is reasoner

    def test_action_triggers_skill_call(self):
        """含"搜索"关键词 → 触发 skill action → 执行器被调用。"""
        def _gen(ctx, q, s):
            if s == 1:
                return "分析问题：需要搜索相关论文"
            return "结论：搜索得到的结果支持假设"

        actions_executed = []

        def _exec(action, ctx):
            actions_executed.append(action)
            return "召回 3 条：DPR, ..."

        reasoner = CoTReasoner(max_steps=2).bind(
            generate_thought=_gen,
            execute_action=_exec,
        )
        trace = asyncio.run(reasoner.reason(query="DPR 论文"))
        # 步骤 1 触发 ACT → execute_action 被调用
        assert any("arxiv_search" in a for a in actions_executed)
        assert "arxiv_search" in trace.used_skills
        # 步骤 1 有 action + observation
        step1 = trace.steps[0]
        assert step1.action and step1.action.startswith("skill:")
        assert step1.observation and "召回" in step1.observation

    def test_async_generate_supported(self):
        async def _async_gen(ctx, q, s):
            return f"异步生成：步骤 {s}"

        reasoner = CoTReasoner(max_steps=2).bind(generate_thought=_async_gen)
        trace = asyncio.run(reasoner.reason(query="x"))
        assert "异步生成" in trace.steps[0].thought


# ────────────────────────── CoTReasoner 错误处理 ──────────────────────────


class TestCoTReasonerErrors:
    def test_generator_exception_does_not_crash(self):
        def _bad_gen(ctx, q, s):
            raise RuntimeError("LLM 抽风")

        reasoner = CoTReasoner(max_steps=2).bind(generate_thought=_bad_gen)
        trace = asyncio.run(reasoner.reason(query="x"))
        assert trace.finished_reason == "failed"
        # 至少有一个反思步骤记录异常
        assert any("推理异常" in s.thought for s in trace.steps)

    def test_action_exception_recorded_in_observation(self):
        def _gen(ctx, q, s):
            return "应该查询 arxiv"

        def _bad_exec(action, ctx):
            raise ConnectionError("网络断了")

        reasoner = CoTReasoner(max_steps=2).bind(
            generate_thought=_gen,
            execute_action=_bad_exec,
        )
        trace = asyncio.run(reasoner.reason(query="x"))
        assert trace.steps[0].action
        assert trace.steps[0].observation
        assert "动作执行失败" in trace.steps[0].observation
        assert "ConnectionError" in trace.steps[0].observation


# ────────────────────────── LLM/Action 适配器 ──────────────────────────


class TestAdapters:
    def test_make_llm_thought_generator_with_dict_response(self):
        class FakeLLM:
            def generate(self, prompt, max_tokens=200):
                return {"text": "fake thought"}

        gen = make_llm_thought_generator(FakeLLM())
        out = gen({}, "x", 1)
        assert out == "fake thought"

    def test_make_llm_thought_generator_handles_exception(self):
        class BadLLM:
            def generate(self, prompt, max_tokens=200):
                raise RuntimeError("network down")

        gen = make_llm_thought_generator(BadLLM())
        out = gen({}, "x", 1)
        assert out == ""  # 降级,返回空让 reasoner 用 fallback

    def test_make_skill_action_executor_with_dict_result(self):
        class FakeRouter:
            def run_skill(self, name, query="", **kw):
                return {"papers": [{"title": "DPR 论文"}, {"title": "BM25"}]}

        exec_ = make_skill_action_executor(FakeRouter())
        out = exec_("skill:arxiv_search.query='DPR'.top_k=2", {"query": "DPR"})
        assert "召回 2 条" in out
        assert "DPR 论文" in out

    def test_make_skill_action_executor_handles_exception(self):
        class BadRouter:
            def run_skill(self, name, **kw):
                raise RuntimeError("router crashed")

        exec_ = make_skill_action_executor(BadRouter())
        out = exec_("skill:x.y=1", {})
        assert "skill 执行失败" in out


# ────────────────────────── 集成：与 orchestrator 的衔接(冒烟) ──────────────────────────


class TestOrchestratorIntegration:
    def test_reasoner_standalone_use(self):
        """独立使用,不依赖 orchestrator 主类也能工作。"""
        reasoner = CoTReasoner(max_steps=4)

        def _gen(ctx, q, s):
            thoughts = [
                "分析：用户问的是 LLM 推理",
                "需要查询相关论文",
                "搜索得到的结果说明 CoT 有效",
                "综上，CoT 能提升 LLM 推理能力",
            ]
            return thoughts[s - 1]

        executed = []

        def _exec(action, ctx):
            executed.append(action)
            return "召回 2 条：DPR"

        reasoner.bind(generate_thought=_gen, execute_action=_exec)
        trace = asyncio.run(reasoner.reason(query="CoT 有什么作用？"))
        assert trace.finished_reason == "conclusion"
        assert trace.used_llm is True
        assert "arxiv_search" in trace.used_skills
        assert any("arxiv_search" in a for a in executed)
