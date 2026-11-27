"""Tests for agents.react — ReAct (Reason + Act) 循环 (C-012-1)。"""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.react import (
    ActionResult,
    ReActLoop,
    ReActStep,
    ReActTrace,
    make_llm_react_reason,
)


# ────────────────────────── ReActStep ──────────────────────────


class TestReActStep:
    def test_creation_defaults(self):
        s = ReActStep(step_id=1, thought="分析中")
        assert s.step_id == 1
        assert s.thought == "分析中"
        assert s.action is None
        assert s.action_input == {}
        assert s.observation is None
        assert s.result == ActionResult.NEED_MORE
        assert s.timestamp > 0

    def test_to_dict_roundtrip(self):
        s = ReActStep(
            step_id=2, thought="调用搜索",
            action="search", action_input={"q": "DPR"},
            observation="找到 3 篇",
            result=ActionResult.SUCCESS,
        )
        d = s.to_dict()
        assert d["step_id"] == 2
        assert d["action"] == "search"
        assert d["action_input"] == {"q": "DPR"}
        assert d["result"] == "success"


# ────────────────────────── ReActTrace ──────────────────────────


class TestReActTrace:
    def test_empty_trace(self):
        t = ReActTrace(task="x")
        d = t.to_dict()
        assert d["task"] == "x"
        assert d["steps"] == []
        assert d["final_answer"] == ""
        assert d["finished_reason"] == "max_iterations"
        assert d["tools_used"] == []


# ────────────────────────── ReActLoop 基础流 ──────────────────────────


class TestReActLoopBasic:
    def test_max_iterations_must_be_positive(self):
        with pytest.raises(ValueError):
            ReActLoop(max_iterations=0)

    def test_run_with_no_llm_no_tools(self):
        """完全无外部依赖时,降级跑 max_iterations 步后停止。"""
        loop = ReActLoop(max_iterations=2)
        trace = asyncio.run(loop.run(task="测试任务"))
        assert len(trace.steps) == 2
        assert trace.finished_reason == "max_iterations"
        # 答案至少是 fallback
        assert trace.final_answer

    def test_tool_registration_chainable(self):
        loop = ReActLoop(max_iterations=2)
        result = loop.register_tool("dummy", lambda: "ok")
        assert result is loop
        assert "dummy" in loop.tools

    def test_unknown_tool_in_action(self):
        loop = ReActLoop(max_iterations=2)
        loop.bind(reason=lambda t, s, h: "Action: unknown_tool")
        trace = asyncio.run(loop.run(task="x"))
        # 工具不存在,observation 应提示
        assert trace.steps[0].observation
        assert "未知" in trace.steps[0].observation or "unknown" in trace.steps[0].observation

    def test_sync_entrypoint(self):
        loop = ReActLoop(max_iterations=2)
        trace = loop.run_sync(task="同步")
        assert len(trace.steps) == 2


# ────────────────────────── ReActLoop Action 解析 ──────────────────────────


class TestActionExtraction:
    def test_parse_action_with_json_input(self):
        loop = ReActLoop(max_iterations=2)
        action = loop._extract_action('Thought: 需要查\nAction: search {"query": "DPR"}')
        assert action == {"name": "search", "input": {"query": "DPR"}}

    def test_parse_action_no_input(self):
        loop = ReActLoop(max_iterations=2)
        action = loop._extract_action("Action: list")
        assert action == {"name": "list", "input": {}}

    def test_parse_action_chinese_marker(self):
        loop = ReActLoop(max_iterations=2)
        action = loop._extract_action("动作: search {\"q\": \"test\"}")
        assert action and action["name"] == "search"

    def test_parse_action_invalid_json_returns_name(self):
        loop = ReActLoop(max_iterations=2)
        action = loop._extract_action('Action: search {not valid json')
        assert action == {"name": "search", "input": {}}

    def test_parse_action_kv_format(self):
        loop = ReActLoop(max_iterations=2)
        action = loop._extract_action("Action: search query='DPR' top_k=5")
        assert action and action["name"] == "search"
        assert action["input"]["query"] == "DPR"
        assert action["input"]["top_k"] == 5

    def test_no_action_returns_none(self):
        loop = ReActLoop(max_iterations=2)
        action = loop._extract_action("我只是思考,不需要动作。")
        assert action is None


# ────────────────────────── ReActLoop 工具执行 ──────────────────────────


class TestToolExecution:
    def test_sync_tool_called(self):
        called_with = {}

        def my_tool(query: str):
            called_with["query"] = query
            return f"找到关于 {query} 的结果"

        loop = ReActLoop(max_iterations=1)
        loop.register_tool("search", my_tool)
        loop.bind(reason=lambda t, s, h: 'Action: search {"query": "DPR"}')

        trace = asyncio.run(loop.run(task="x"))
        assert called_with == {"query": "DPR"}
        assert trace.tools_used == ["search"]

    def test_async_tool_called(self):
        async def async_tool(query: str):
            return f"async: {query}"

        loop = ReActLoop(max_iterations=1)
        loop.register_tool("search", async_tool)
        loop.bind(reason=lambda t, s, h: 'Action: search {"query": "x"}')

        trace = asyncio.run(loop.run(task="x"))
        assert "async" in trace.steps[0].observation

    def test_tool_exception_recorded(self):
        def bad_tool(**kw):
            raise RuntimeError("工具炸了")

        loop = ReActLoop(max_iterations=1)
        loop.register_tool("bad", bad_tool)
        loop.bind(reason=lambda t, s, h: "Action: bad")

        trace = asyncio.run(loop.run(task="x"))
        assert "失败" in trace.steps[0].observation
        assert trace.steps[0].result == ActionResult.FAILURE

    def test_tool_wrong_args_recorded(self):
        def strict_tool(required_arg: str):
            return "ok"

        loop = ReActLoop(max_iterations=1)
        loop.register_tool("strict", strict_tool)
        loop.bind(reason=lambda t, s, h: "Action: strict")  # 缺 required_arg

        trace = asyncio.run(loop.run(task="x"))
        assert "参数错误" in trace.steps[0].observation

    def test_tool_returns_dict_serialized(self):
        loop = ReActLoop(max_iterations=1)
        loop.register_tool("search", lambda **kw: {"results": [1, 2, 3]})
        loop.bind(reason=lambda t, s, h: "Action: search")

        trace = asyncio.run(loop.run(task="x"))
        assert '"results"' in trace.steps[0].observation


# ────────────────────────── ReActLoop 评估与停止 ──────────────────────────


class TestResultEvaluation:
    def test_success_keyword_triggers_finish(self):
        loop = ReActLoop(max_iterations=5)
        loop.register_tool("search", lambda **kw: "搜索完成")
        loop.bind(reason=lambda t, s, h: "Action: search")

        trace = asyncio.run(loop.run(task="x"))
        assert trace.finished_reason == "success"
        assert trace.final_answer == "搜索完成"

    def test_failure_keyword_does_not_finish_loop(self):
        """FAILURE 不直接退出,而是标记后继续循环(让 LLM 反思/重试)。"""
        call_count = {"n": 0}

        def flaky_tool(**kw):
            call_count["n"] += 1
            return "工具执行失败" if call_count["n"] == 1 else "成功"

        loop = ReActLoop(max_iterations=3)
        loop.register_tool("flaky", flaky_tool)
        loop.bind(reason=lambda t, s, h: "Action: flaky")

        trace = asyncio.run(loop.run(task="x"))
        assert trace.finished_reason == "success"
        assert call_count["n"] >= 1

    def test_stop_keyword_terminates_loop(self):
        loop = ReActLoop(max_iterations=5)
        loop.bind(reason=lambda t, s, h: "任务完成,无需进一步操作。")

        trace = asyncio.run(loop.run(task="x"))
        assert trace.finished_reason == "success"
        # 没注册工具,所以 loop 应该在 stop_keyword 处结束
        assert "完成" in trace.final_answer


# ────────────────────────── ReActLoop 错误处理 ──────────────────────────


class TestErrorHandling:
    def test_reason_exception_does_not_crash(self):
        def bad_reason(task, step_id, history):
            raise RuntimeError("LLM 抽风")

        loop = ReActLoop(max_iterations=2)
        loop.bind(reason=bad_reason)
        trace = asyncio.run(loop.run(task="x"))
        assert trace.finished_reason == "failure"
        # 至少有一个步骤记录了异常
        assert any("异常" in s.thought for s in trace.steps)

    def test_get_trace_returns_serializable(self):
        loop = ReActLoop(max_iterations=2)
        trace = asyncio.run(loop.run(task="x"))
        trace_dicts = loop.get_trace()
        for d in trace_dicts:
            json.dumps(d, ensure_ascii=False)  # 不能序列化会抛


# ────────────────────────── LLM 适配器 ──────────────────────────


class TestLLMAdapter:
    def test_make_llm_react_reason_with_dict_response(self):
        class FakeLLM:
            def generate(self, prompt, max_tokens=300):
                return {"text": "Thought: test\nAction: search {\"q\": \"x\"}"}

        reason = make_llm_react_reason(FakeLLM())
        out = reason("task", 1, [])
        assert "Thought" in out
        assert "Action: search" in out

    def test_make_llm_react_reason_handles_exception(self):
        class BadLLM:
            def generate(self, prompt, max_tokens=300):
                raise RuntimeError("network down")

        reason = make_llm_react_reason(BadLLM())
        out = reason("task", 1, [])
        assert out == ""  # 降级,让 ReActLoop 走 fallback

    def test_make_llm_react_reason_handles_chat_style(self):
        class FakeChatLLM:
            def chat(self, messages):
                return {"text": "Action: search"}

        reason = make_llm_react_reason(FakeChatLLM())
        out = reason("task", 1, [])
        assert "Action: search" in out


# ────────────────────────── 集成:与 cot 风格的 trace 兼容性 ──────────────────────────


class TestIntegrationWithCOT:
    def test_react_step_to_dict_matches_cot_style(self):
        """让 react 的 trace 与 cot 的 trace 都能被同一前端可视化组件消费。

        CoT 用 StepKind 分类,ReAct 用 ActionResult 状态;
        共用字段为 step_id/thought/action/observation。
        """
        s = ReActStep(step_id=1, thought="x", action="search", observation="ok")
        d = s.to_dict()
        # 共用基础字段（前端共用渲染器时只需这些）
        assert {"step_id", "thought", "action", "observation"} <= set(d.keys())
        # ReAct 特有字段（result 替代了 kind 的角色）
        assert "result" in d
        assert d["result"] in ("success", "failure", "needs_more")