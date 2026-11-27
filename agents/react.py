"""agents.react — ReAct (Reason + Act) 循环。

按 C-012-1 规格实现。提供：

- ActionResult enum: 动作执行结果状态（SUCCESS / FAILURE / NEED_MORE）
- ReActStep dataclass: 一步的完整记录
- ReActLoop: 显式的 Reason → Extract Action → Act → Observe → Evaluate 循环

设计要点：
- 真支持工具注册（tools dict + 动态 add_tool）
- 从 thought 文本里解析结构化 action（"Action: tool_name {...}" 或 JSON）
- 同步/异步工具都支持（自动判别）
- 异常隔离（工具失败不会挂主流程）
- max_iterations 严格限制
- trace 完整可序列化
- 与 agents/cot.py 的 Reasoner 风格统一（共用 trace 概念）
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union


# ────────────────────────── 类型 ──────────────────────────


class ActionResult(str, Enum):
    """动作执行结果状态。"""
    SUCCESS = "success"        # 任务已完成
    FAILURE = "failure"        # 动作失败（但循环继续）
    NEED_MORE = "needs_more"   # 需要继续推理/动作


@dataclass
class ReActStep:
    """ReAct 循环的单步执行。

    - step_id: 1..N 全局递增
    - thought: 推理文本
    - action: 工具名（None 表示本步没动作）
    - action_input: 传给工具的 kwargs
    - observation: 工具返回（字符串化）
    - result: 评估结果
    - elapsed_ms: 本步耗时
    - metadata: 任意扩展
    """
    step_id: int
    thought: str
    action: Optional[str] = None
    action_input: Dict[str, Any] = field(default_factory=dict)
    observation: Optional[str] = None
    result: ActionResult = ActionResult.NEED_MORE
    elapsed_ms: float = 0.0
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["result"] = self.result.value
        return d


@dataclass
class ReActTrace:
    """一次完整 ReAct 循环的轨迹。"""
    task: str
    steps: List[ReActStep] = field(default_factory=list)
    final_answer: str = ""
    finished_reason: str = "max_iterations"  # max_iterations / success / failure / interrupted
    total_elapsed_ms: float = 0.0
    tools_used: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task": self.task,
            "steps": [s.to_dict() for s in self.steps],
            "final_answer": self.final_answer,
            "finished_reason": self.finished_reason,
            "total_elapsed_ms": self.total_elapsed_ms,
            "tools_used": self.tools_used,
        }


# 工具/协程签名的类型别名
Tool = Callable[..., Union[Any, Awaitable[Any]]]


# ────────────────────────── ReActLoop ──────────────────────────


class ReActLoop:
    """ReAct 循环执行器。

    用法：
        loop = ReActLoop(max_iterations=8)
        loop.register_tool("search", search_fn)
        loop.register_tool("calc", calc_fn)

        # 方式一：真接 LLM
        loop.bind(reason=llm_react_reason)
        trace = await loop.run(task="北京到上海的距离")

        # 方式二：默认降级（纯规则思考）
        trace = await loop.run(task="x")

    参数：
        max_iterations: 最大循环次数
        success_keywords: 评估 SUCCESS 的关键词
        failure_keywords: 评估 FAILURE 的关键词
        stop_keywords: 触发 stop 的关键词
    """

    DEFAULT_SUCCESS_KEYWORDS = ("完成", "成功", "已找到", "answer:", "answer is")
    DEFAULT_FAILURE_KEYWORDS = ("失败", "错误", "无法", "not found", "error")
    DEFAULT_STOP_KEYWORDS = ("完成", "结束", "done", "finish")

    # thought 文本里抽取 action 的模式：
    # "Action: tool_name" 或 "Action: tool_name {\"key\": \"val\"}"
    ACTION_PATTERN = re.compile(
        r"Action\s*:\s*([a-zA-Z_][a-zA-Z0-9_]*)"  # 工具名
        r"(?:\s*(\{.*?\}|\{.*\}))?\s*$",           # 可选 JSON 输入（多行/单行）
        re.MULTILINE | re.DOTALL,
    )

    def __init__(
        self,
        max_iterations: int = 8,
        success_keywords: Optional[tuple] = None,
        failure_keywords: Optional[tuple] = None,
        stop_keywords: Optional[tuple] = None,
    ) -> None:
        if max_iterations < 1:
            raise ValueError(f"max_iterations must be >= 1, got {max_iterations}")
        self.max_iterations = max_iterations
        self.success_keywords = success_keywords or self.DEFAULT_SUCCESS_KEYWORDS
        self.failure_keywords = failure_keywords or self.DEFAULT_FAILURE_KEYWORDS
        self.stop_keywords = stop_keywords or self.DEFAULT_STOP_KEYWORDS

        self.tools: Dict[str, Tool] = {}
        self._reason_fn: Optional[Callable[[str, int, List[ReActStep]], Awaitable[str] | str]] = None

    # ── 工具与能力绑定 ──

    def register_tool(self, name: str, fn: Tool) -> "ReActLoop":
        """注册一个工具(支持链式调用)。"""
        if not name or not isinstance(name, str):
            raise ValueError("tool name must be a non-empty string")
        self.tools[name] = fn
        return self

    def bind(
        self,
        reason: Optional[Callable[[str, int, List[ReActStep]], Union[str, Awaitable[str]]]] = None,
    ) -> "ReActLoop":
        """绑定 LLM 推理函数。"""
        if reason is not None:
            self._reason_fn = reason
        return self

    # ── 主入口 ──

    async def run(self, task: str, context: Optional[Dict[str, Any]] = None) -> ReActTrace:
        """执行 ReAct 循环。"""
        ctx = dict(context or {})
        ctx.setdefault("task", task)

        trace = ReActTrace(task=task)
        t0 = time.time()
        final_answer = ""

        try:
            for i in range(1, self.max_iterations + 1):
                step_t0 = time.time()
                thought = await self._call_reason(task, i, trace.steps)
                if not thought:
                    thought = self._fallback_reason(task, i, trace.steps)
                # 缓存最近一次 trace 给 get_trace()
                self._last_trace = trace

                step = ReActStep(
                    step_id=i,
                    thought=thought,
                    elapsed_ms=(time.time() - step_t0) * 1000,
                )

                # 抽取 action
                action_info = self._extract_action(thought)
                if action_info:
                    step.action = action_info["name"]
                    step.action_input = action_info["input"]
                    if step.action not in trace.tools_used:
                        trace.tools_used.append(step.action)

                    # 执行动作
                    observation = await self._act(step.action, step.action_input)
                    step.observation = self._truncate(observation)
                    step.result = self._evaluate_result(observation)

                    trace.steps.append(step)

                    if step.result == ActionResult.SUCCESS:
                        final_answer = self._format_final_response(observation)
                        trace.finished_reason = "success"
                        break
                else:
                    trace.steps.append(step)

                # 是否停止
                if self._should_stop(thought):
                    final_answer = self._format_final_response(thought)
                    trace.finished_reason = "success"
                    break
        except asyncio.CancelledError:
            trace.finished_reason = "interrupted"
            raise
        except Exception as e:
            trace.finished_reason = "failure"
            trace.steps.append(ReActStep(
                step_id=len(trace.steps) + 1,
                thought=f"循环异常: {type(e).__name__}: {e}",
                result=ActionResult.FAILURE,
            ))
        finally:
            trace.total_elapsed_ms = (time.time() - t0) * 1000
            if not final_answer:
                final_answer = self._compose_final_answer(trace)
            trace.final_answer = final_answer

        return trace

    # 同步入口

    def run_sync(self, task: str, context: Optional[Dict[str, Any]] = None) -> ReActTrace:
        return asyncio.run(self.run(task, context))

    # ── 内部：Reason ──

    async def _call_reason(self, task: str, step_id: int, history: List[ReActStep]) -> str:
        if self._reason_fn is None:
            return ""
        result = self._reason_fn(task, step_id, history)
        if asyncio.iscoroutine(result):
            return await result
        return result

    def _fallback_reason(self, task: str, step_id: int, history: List[ReActStep]) -> str:
        """LLM 不可用时的规则降级(让循环也能跑通)。"""
        # 第一步:分析
        if step_id == 1:
            return f"分析任务：{task}。我需要思考该怎么做。"
        # 中间步:基于上下文生成
        if history and history[-1].action:
            prev_tool = history[-1].action
            return (
                f"步骤 {step_id}：{prev_tool} 返回了 '{history[-1].observation}'，"
                "继续推理。"
            )
        return f"步骤 {step_id}：进一步推理 '{task}' 中。"

    # ── 内部：Action 抽取 ──

    def _extract_action(self, thought: str) -> Optional[Dict[str, Any]]:
        """从 thought 文本里抽取 action。

        支持：
        - "Action: tool_name {\"k\": \"v\"}"     (JSON 风格)
        - "Action: tool_name k=v k2='val'"      (kv 风格,无花括号)
        - "Action: tool_name"                  (无参数)
        - 中文 "行动：search {...}" / "动作：..."

        实现：两步法——先定位 "Action: tool_name",再把后面剩余文本按 JSON/kv 解析。
        """
        # 中文冒号兼容
        text = thought.replace("行动:", "Action:").replace("动作:", "Action:")

        # 找 "Action: tool_name"
        m = re.search(r"Action\s*:\s*([a-zA-Z_][a-zA-Z0-9_]*)", text)
        if not m:
            return None
        name = m.group(1)
        rest = text[m.end():].strip()  # 工具名之后的所有文本

        if not rest:
            return {"name": name, "input": {}}

        # 情况 1: JSON 花括号对象
        if rest.startswith("{"):
            try:
                parsed = json.loads(rest)
                if isinstance(parsed, dict):
                    return {"name": name, "input": parsed}
            except (json.JSONDecodeError, ValueError):
                pass

        # 情况 2: kv 风格（key=val / key='val' / key="val"）
        return {"name": name, "input": self._parse_kv_args(rest)}

    @staticmethod
    def _parse_kv_args(body: str) -> Dict[str, Any]:
        """解析 key=val / key='val' / key="val" 序列(逗号或空格分隔)。

        支持：
        - key=val, key2=val2            (逗号分隔)
        - key=val key2=val2            (空格分隔,当 val 不含空格)
        - key="hello world" key2=42    (引号字符串可含空格)
        - key=true / key=false / key=42 / key=3.14
        """
        out: Dict[str, Any] = {}
        # tokenize: 键名 + '=' + 值(值可以是引号字符串或裸值,跨空格)
        token_re = re.compile(
            r"([a-zA-Z_][a-zA-Z0-9_]*)"   # key
            r"\s*=\s*"                    # =
            r"("
            r'"(?:[^"\\]|\\.)*"'          # "..."
            r"|'(?:[^'\\]|\\.)*'"          # '...'
            r"|[^,\s]+"                   # 裸值(不含逗号/空格)
            r")"
        )
        for m in token_re.finditer(body):
            k = m.group(1)
            v = m.group(2)
            # 去引号
            if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                v = v[1:-1]
            elif v.lower() in ("true", "false"):
                v = v.lower() == "true"
            else:
                try:
                    v = int(v)
                except ValueError:
                    try:
                        v = float(v)
                    except ValueError:
                        pass
            out[k] = v
        return out

    # ── 内部：Act ──

    async def _act(self, name: str, inputs: Dict[str, Any]) -> str:
        if name not in self.tools:
            return f"未知工具: {name}(可用: {', '.join(self.tools) or '无'})"
        tool = self.tools[name]
        try:
            result = tool(**inputs)
            if asyncio.iscoroutine(result):
                result = await result
            return self._stringify(result)
        except TypeError as e:
            # 参数不匹配
            return f"工具 {name} 调用参数错误: {e}"
        except Exception as e:
            return f"工具 {name} 执行失败: {type(e).__name__}: {e}"

    @staticmethod
    def _stringify(result: Any) -> str:
        if isinstance(result, str):
            return result
        if isinstance(result, (dict, list)):
            try:
                return json.dumps(result, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                return str(result)
        return str(result)

    @staticmethod
    def _truncate(text: str, limit: int = 1000) -> str:
        if len(text) <= limit:
            return text
        return text[:limit] + f"...(截断 {len(text) - limit} 字符)"

    # ── 内部：评估与停止 ──

    def _evaluate_result(self, observation: str) -> ActionResult:
        if any(k in observation for k in self.failure_keywords):
            return ActionResult.FAILURE
        if any(k in observation for k in self.success_keywords):
            return ActionResult.SUCCESS
        return ActionResult.NEED_MORE

    def _should_stop(self, thought: str) -> bool:
        return any(k in thought for k in self.stop_keywords)

    def _format_final_response(self, observation_or_thought: str) -> str:
        return observation_or_thought

    def _compose_final_answer(self, trace: ReActTrace) -> str:
        if not trace.steps:
            return ""
        # 优先用最后一个 SUCCESS 的 observation
        for step in reversed(trace.steps):
            if step.result == ActionResult.SUCCESS and step.observation:
                return step.observation
        # 否则用最后一个 thought
        return f"基于 {len(trace.steps)} 步 ReAct 循环：{trace.steps[-1].thought}"

    # ── 轨迹导出 ──

    def get_trace(self) -> List[Dict[str, Any]]:
        """返回最近一次 run() 的步骤列表(用于调试/可视化)。

        如果还没跑过 run,返回空列表。
        """
        trace = getattr(self, "_last_trace", None)
        if trace is None:
            return []
        return [s.to_dict() for s in trace.steps]


# ────────────────────────── LLM 适配器(可选) ──────────────────────────


def make_llm_react_reason(llm_client: Any) -> Callable[[str, int, List[ReActStep]], str]:
    """构造一个用 LLMClient 生成 ReAct 推理的适配器。

    prompt 模板明确要求 LLM 输出格式：
        Thought: ...
        Action: tool_name {"k": "v"}

    LLM 不可用或抛异常时返回空串,让 ReActLoop 走 _fallback_reason。
    """
    def _reason(task: str, step_id: int, history: List[ReActStep]) -> str:
        history_text = "\n".join(
            f"  - Step {s.step_id}: {s.thought}"
            + (f" -> Action: {s.action}{s.action_input} -> Obs: {s.observation[:200]}"
               if s.action else "")
            for s in history[-3:]
        ) or "(无)"

        available_tools = ", ".join(f"{name}(...)" for name in ()) or "(注册后才能用)"
        prompt = (
            f"你是严谨的研究助手，使用 ReAct（Reason + Act）方法解决问题。\n\n"
            f"任务：{task}\n\n"
            f"可用工具：{available_tools or '(无外部工具)'}\n\n"
            f"历史：\n{history_text}\n\n"
            f"请输出第 {step_id} 步，按：\n"
            f"Thought: <你的推理>\n"
            f"Action: <tool_name> {{\"k\": \"v\"}}    (不要动作就只写 Thought:)\n"
        )

        try:
            if hasattr(llm_client, "generate"):
                resp = llm_client.generate(prompt=prompt, max_tokens=300)
            elif hasattr(llm_client, "chat"):
                resp = llm_client.chat(messages=[{"role": "user", "content": prompt}])
            else:
                return ""
            text = getattr(resp, "text", None) or (resp.get("text") if isinstance(resp, dict) else str(resp))
            return (text or "").strip()
        except Exception:
            return ""

    return _reason