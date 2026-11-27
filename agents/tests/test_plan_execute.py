"""Tests for agents.plan_execute — Plan-Execute 分离模式 (C-013-1)。"""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.plan_execute import (
    ExecutionPlan,
    ExecutionStep,
    PlanExecutor,
    PlanStatus,
    PlanTrace,
    make_llm_planner,
)


# ────────────────────────── ExecutionStep / ExecutionPlan ──────────────────────────


class TestExecutionStep:
    def test_defaults(self):
        s = ExecutionStep(step_id=1, description="x", action="do")
        assert s.status == PlanStatus.PENDING
        assert s.result is None
        assert s.error is None
        assert s.attempts == 0

    def test_to_dict(self):
        s = ExecutionStep(
            step_id=2, description="查", action="search",
            action_input={"q": "DPR"}, status=PlanStatus.COMPLETED,
            result="找到 3 篇",
        )
        d = s.to_dict()
        assert d["step_id"] == 2
        assert d["status"] == "completed"
        assert d["result"] == "找到 3 篇"


class TestExecutionPlan:
    def test_defaults(self):
        p = ExecutionPlan(goal="x")
        assert p.status == PlanStatus.PENDING
        assert p.steps == []
        assert p.current_step == 0

    def test_to_dict_includes_total_steps(self):
        p = ExecutionPlan(goal="x", steps=[
            ExecutionStep(step_id=1, description="a", action="do"),
            ExecutionStep(step_id=2, description="b", action="do"),
        ])
        d = p.to_dict()
        assert d["total_steps"] == 2
        assert len(d["steps"]) == 2


# ────────────────────────── PlanExecutor 基础流 ──────────────────────────


class TestPlanExecutorBasic:
    def test_constructor_rejects_negative_retries(self):
        with pytest.raises(ValueError):
            PlanExecutor(max_retries_per_step=-1)

    def test_constructor_rejects_zero_timeout(self):
        with pytest.raises(ValueError):
            PlanExecutor(step_timeout=0)

    def test_register_tool_chainable(self):
        pe = PlanExecutor()
        assert pe.register_tool("dummy", lambda: "ok") is pe
        assert "dummy" in pe._tools

    def test_register_tool_rejects_empty_name(self):
        pe = PlanExecutor()
        with pytest.raises(ValueError):
            pe.register_tool("", lambda: "x")

    def test_default_plan_used_when_no_planner(self):
        """无 LLM 规划器时,走默认三步计划。"""
        pe = PlanExecutor()
        trace = asyncio.run(pe.execute_task(task="测试任务"))
        assert trace.plan is not None
        assert len(trace.plan.steps) == 3
        assert trace.finished_reason == "completed"

    def test_default_plan_executes_builtin_actions(self):
        """analyze/execute/finalize 三个内置动作都能给出有意义的回执。"""
        pe = PlanExecutor()
        trace = asyncio.run(pe.execute_task(task="x"))
        # 三个内置动作都返回非空字符串
        assert all(s.result for s in trace.plan.steps)
        assert any("已分析" in s.result for s in trace.plan.steps)
        assert any("已执行" in s.result for s in trace.plan.steps)
        assert any("就绪" in s.result for s in trace.plan.steps)

    def test_sync_entrypoint(self):
        pe = PlanExecutor()
        trace = pe.execute_task_sync(task="同步")
        assert trace.plan is not None
        assert trace.finished_reason == "completed"


# ────────────────────────── 工具执行 ──────────────────────────


class TestToolExecution:
    def test_sync_tool_called_with_inputs(self):
        called_with = {}

        def my_tool(query: str):
            called_with["query"] = query
            return f"结果: {query}"

        pe = PlanExecutor()
        pe.register_tool("search", my_tool)
        # 自定义计划只有一步 search
        async def plan_fn(task, ctx):
            return [{"description": "查", "action": "search", "action_input": {"query": "DPR"}}]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        assert called_with == {"query": "DPR"}
        assert trace.tools_used == ["search"]
        assert "DPR" in trace.final_answer

    def test_async_tool_called(self):
        async def async_tool(query: str):
            return f"async: {query}"

        pe = PlanExecutor()
        pe.register_tool("search", async_tool)

        async def plan_fn(task, ctx):
            return [{"description": "查", "action": "search", "action_input": {"query": "x"}}]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        assert "async" in trace.plan.steps[0].result

    def test_tool_exception_triggers_retry(self):
        call_count = {"n": 0}

        def flaky_tool(query: str):
            call_count["n"] += 1
            if call_count["n"] < 2:
                raise RuntimeError("first call fails")
            return "ok"

        pe = PlanExecutor(max_retries_per_step=2, continue_threshold=0)
        pe.register_tool("search", flaky_tool)

        async def plan_fn(task, ctx):
            return [{"description": "查", "action": "search", "action_input": {"query": "x"}}]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        assert call_count["n"] == 2
        assert trace.plan.steps[0].attempts == 2
        assert trace.plan.steps[0].status == PlanStatus.COMPLETED

    def test_tool_all_retries_exhausted(self):
        def always_fail(query: str):
            raise RuntimeError("nope")

        pe = PlanExecutor(max_retries_per_step=1, continue_threshold=0)
        pe.register_tool("search", always_fail)

        async def plan_fn(task, ctx):
            return [{"description": "查", "action": "search", "action_input": {"query": "x"}}]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        assert trace.finished_reason == "failed"
        assert trace.plan.status == PlanStatus.FAILED
        assert "失败" in trace.final_answer

    def test_step_timeout(self):
        async def slow_tool(query: str):
            await asyncio.sleep(2.0)
            return "ok"

        pe = PlanExecutor(max_retries_per_step=0, step_timeout=0.1, continue_threshold=0)
        pe.register_tool("slow", slow_tool)

        async def plan_fn(task, ctx):
            return [{"description": "慢", "action": "slow", "action_input": {"query": "x"}}]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        assert trace.finished_reason == "failed"
        assert trace.plan.steps[0].status == PlanStatus.FAILED


# ────────────────────────── 错误容忍与计划调整 ──────────────────────────


class TestErrorTolerance:
    def test_continue_threshold_skips_failed_step(self):
        """前几步失败 → SKIPPED 而不是直接失败。"""
        def fail_tool(**kw):
            raise RuntimeError("fail")

        pe = PlanExecutor(max_retries_per_step=0, continue_threshold=3)
        pe.register_tool("fail", fail_tool)

        async def plan_fn(task, ctx):
            return [
                {"description": "步骤1", "action": "fail"},
                {"description": "步骤2", "action": "execute"},  # 内置
            ]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        # step 1 failed → skipped; step 2 ok
        assert trace.plan.steps[0].status == PlanStatus.SKIPPED
        assert trace.plan.steps[1].status == PlanStatus.COMPLETED
        assert trace.finished_reason == "completed"

    def test_step_beyond_threshold_aborts(self):
        def fail_tool(**kw):
            raise RuntimeError("fail")

        pe = PlanExecutor(max_retries_per_step=0, continue_threshold=1)
        pe.register_tool("fail", fail_tool)

        async def plan_fn(task, ctx):
            return [
                {"description": "步骤1", "action": "execute"},
                {"description": "步骤2", "action": "fail"},
                {"description": "步骤3", "action": "execute"},
            ]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        # step 2 failed,step_id=2 > continue_threshold=1 → 整体失败
        assert trace.finished_reason == "failed"
        assert trace.plan.status == PlanStatus.FAILED


# ────────────────────────── 步骤输入规范化 ──────────────────────────


class TestPlanNormalization:
    def test_planner_returns_dict_list(self):
        pe = PlanExecutor()

        async def plan_fn(task, ctx):
            return [
                {"description": "查", "action": "search", "action_input": {"q": "x"}},
                {"description": "算", "action": "calc", "action_input": {"n": 1}},
            ]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        assert len(trace.plan.steps) == 2

    def test_planner_returns_string_list(self):
        pe = PlanExecutor()

        async def plan_fn(task, ctx):
            return ["第一步:查", "第二步:算"]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        assert len(trace.plan.steps) == 2
        assert trace.plan.steps[0].description == "第一步:查"

    def test_planner_returns_empty_falls_back_to_default(self):
        pe = PlanExecutor()

        async def plan_fn(task, ctx):
            return []  # 空 → 走默认
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        assert len(trace.plan.steps) == 3  # 默认三步

    def test_planner_exception_falls_back(self):
        pe = PlanExecutor()

        async def plan_fn(task, ctx):
            raise RuntimeError("LLM 抽风")

        pe.bind(plan_fn=plan_fn)
        trace = asyncio.run(pe.execute_task(task="x"))
        assert len(trace.plan.steps) == 3  # 降级到默认


# ────────────────────────── LLM 适配器 ──────────────────────────


class TestLLMAdapter:
    def test_make_llm_planner_with_json_response(self):
        class FakeLLM:
            def generate(self, prompt, max_tokens=500):
                return {"text": '[{"description": "查", "action": "search", "action_input": {"q": "DPR"}}]'}

        planner = make_llm_planner(FakeLLM())
        steps = asyncio.run(planner("test", None))
        assert len(steps) == 1
        assert steps[0]["action"] == "search"

    def test_make_llm_planner_with_surrounding_text(self):
        """LLM 经常在 JSON 外加废话 → 容错提取。"""
        class FakeLLM:
            def generate(self, prompt, max_tokens=500):
                return {"text": "好的,计划如下:\n[{\"description\": \"a\"}]\n完毕"}

        planner = make_llm_planner(FakeLLM())
        steps = asyncio.run(planner("test", None))
        assert len(steps) == 1

    def test_make_llm_planner_with_chat_style(self):
        class FakeChatLLM:
            def chat(self, messages):
                return {"text": '[{"description": "a", "action": "x"}]'}

        planner = make_llm_planner(FakeChatLLM())
        steps = asyncio.run(planner("test", None))
        assert steps[0]["action"] == "x"

    def test_make_llm_planner_handles_exception(self):
        class BadLLM:
            def generate(self, prompt, max_tokens=500):
                raise RuntimeError("down")

        planner = make_llm_planner(BadLLM())
        steps = asyncio.run(planner("test", None))
        assert steps == []


# ────────────────────────── 状态查询 ──────────────────────────


class TestStatusQueries:
    def test_get_plan_status_none_before_run(self):
        pe = PlanExecutor()
        assert pe.get_plan_status() is None

    def test_get_plan_status_after_run(self):
        pe = PlanExecutor()
        asyncio.run(pe.execute_task(task="x"))
        status = pe.get_plan_status()
        assert status is not None
        assert status["status"] == "completed"
        assert status["total_steps"] == 3

    def test_get_last_trace_returns_plan_trace(self):
        pe = PlanExecutor()
        trace = asyncio.run(pe.execute_task(task="x"))
        last = pe.get_last_trace()
        assert last is trace


# ────────────────────────── 与 cot/react 的衔接(冒烟) ──────────────────────────


class TestIntegrationSmoke:
    def test_plan_executor_uses_registered_tool(self):
        """完整链路: 自定义计划 → 调用工具 → 最终答案含工具返回。"""
        def search(q: str) -> str:
            return f"找到关于 {q} 的论文 5 篇"

        def summarize(text: str) -> str:
            return f"摘要: {text[:30]}"

        pe = PlanExecutor()
        pe.register_tool("search", search)
        pe.register_tool("summarize", summarize)

        async def plan_fn(task, ctx):
            return [
                {"description": "搜索", "action": "search", "action_input": {"q": "DPR"}},
                {"description": "摘要", "action": "summarize", "action_input": {"text": "DPR 论文"}},
            ]
        pe.bind(plan_fn=plan_fn)

        trace = asyncio.run(pe.execute_task(task="x"))
        assert trace.finished_reason == "completed"
        assert trace.tools_used == ["search", "summarize"]
        # 最终答案应该引用工具输出
        assert "摘要" in trace.final_answer or "搜索" in trace.final_answer