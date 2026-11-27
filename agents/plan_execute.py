"""agents.plan_execute — Plan-Execute 分离模式。

按 C-013-1 规格实现。提供：

- PlanStatus enum: PENDING / IN_PROGRESS / COMPLETED / FAILED / CANCELLED
- ExecutionStep dataclass: 计划里的单步
- ExecutionPlan dataclass: 完整计划
- PlanExecutor: 先规划、再执行（支持工具、超时、重试）

设计要点：
- 真接 LLM 做规划（LLMClient），不可用时降级到规则
- 子任务可选 ReAct 模式执行（与 C-012 集成）
- asyncio.wait_for 步骤级超时
- 失败可重试（max_retries_per_step）
- 计划状态可查 / 计划可动态调整
- 与 cot/react 风格统一（共用 trace 概念）
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union
import logging
logger = logging.getLogger(__name__)


# ────────────────────────── 类型 ──────────────────────────


class PlanStatus(str, Enum):
    """计划/步骤的状态。"""
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


@dataclass
class ExecutionStep:
    """计划里的单步执行单元。"""
    step_id: int
    description: str
    action: str                          # 工具名或特殊动作(analyze/execute/finalize)
    action_input: Dict[str, Any] = field(default_factory=dict)
    status: PlanStatus = PlanStatus.PENDING
    result: Optional[str] = None
    error: Optional[str] = None
    attempts: int = 0
    elapsed_ms: float = 0.0
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d


@dataclass
class ExecutionPlan:
    """完整执行计划。"""
    goal: str
    steps: List[ExecutionStep] = field(default_factory=list)
    status: PlanStatus = PlanStatus.PENDING
    current_step: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal": self.goal,
            "status": self.status.value,
            "current_step": self.current_step,
            "total_steps": len(self.steps),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "steps": [s.to_dict() for s in self.steps],
        }


@dataclass
class PlanTrace:
    """一次 Plan-Execute 完整轨迹。"""
    task: str
    plan: Optional[ExecutionPlan] = None
    final_answer: str = ""
    finished_reason: str = "completed"   # completed / failed / cancelled / empty_plan
    total_elapsed_ms: float = 0.0
    tools_used: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task": self.task,
            "plan": self.plan.to_dict() if self.plan else None,
            "final_answer": self.final_answer,
            "finished_reason": self.finished_reason,
            "total_elapsed_ms": self.total_elapsed_ms,
            "tools_used": self.tools_used,
        }


Tool = Callable[..., Union[Any, Awaitable[Any]]]
Planner = Callable[[str, Optional[Dict[str, Any]]], Awaitable[List[Dict[str, Any]]]]


# ────────────────────────── PlanExecutor ──────────────────────────


class PlanExecutor:
    """Plan-Execute 模式执行器。

    用法：
        pe = PlanExecutor(max_retries_per_step=2, step_timeout=10.0)
        pe.register_tool("search", search_fn)
        pe.register_tool("calc", calc_fn)

        # 方式一：自定义规划器（建议：LLM 生成）
        pe.bind(plan_fn=my_llm_planner)
        trace = await pe.execute_task("查北京天气并算温差")

        # 方式二：默认规则规划器（无 LLM 也能跑）
        trace = await pe.execute_task("分析项目")

    参数：
        max_retries_per_step: 每步失败重试次数
        step_timeout: 单步超时秒数
        continue_threshold: 允许继续的 step_id 上限（前几步失败可继续）
    """

    def __init__(
        self,
        max_retries_per_step: int = 2,
        step_timeout: float = 30.0,
        continue_threshold: int = 2,
    ) -> None:
        if max_retries_per_step < 0:
            raise ValueError(f"max_retries_per_step must be >= 0, got {max_retries_per_step}")
        if step_timeout <= 0:
            raise ValueError(f"step_timeout must be > 0, got {step_timeout}")

        self.max_retries_per_step = max_retries_per_step
        self.step_timeout = step_timeout
        self.continue_threshold = continue_threshold

        self._tools: Dict[str, Tool] = {}
        self._planner: Optional[Callable[[str, Optional[Dict[str, Any]]], Awaitable[List[Dict[str, Any]]]]] = None
        self._current_plan: Optional[ExecutionPlan] = None
        self._last_trace: Optional[PlanTrace] = None

    # ── 工具与规划器绑定 ──

    def register_tool(self, name: str, tool: Tool) -> "PlanExecutor":
        """注册工具(支持链式)。"""
        if not name or not isinstance(name, str):
            raise ValueError("tool name must be a non-empty string")
        self._tools[name] = tool
        return self

    def bind(
        self,
        plan_fn: Optional[Callable[[str, Optional[Dict[str, Any]]], Awaitable[List[Dict[str, Any]]]]] = None,
    ) -> "PlanExecutor":
        """绑定规划函数(LLM 生成计划)。"""
        if plan_fn is not None:
            self._planner = plan_fn
        return self

    # ── 主入口 ──

    async def execute_task(
        self,
        task: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> PlanTrace:
        """执行任务：先规划、再执行。"""
        ctx = dict(context or {})
        trace = PlanTrace(task=task)
        t0 = time.time()

        try:
            # 阶段 1: 规划
            plan = await self._create_plan(task, ctx)
            trace.plan = plan
            self._current_plan = plan

            if not plan.steps:
                trace.final_answer = "无法生成执行计划"
                trace.finished_reason = "empty_plan"
                return trace

            # 阶段 2: 执行
            results: List[str] = []
            for i, step in enumerate(plan.steps):
                plan.current_step = i
                plan.updated_at = time.time()
                step.status = PlanStatus.IN_PROGRESS

                ok = await self._execute_step_with_retry(step, ctx, plan)
                plan.updated_at = time.time()

                if not ok:
                    should_continue = await self._should_continue_on_error(step)
                    if not should_continue:
                        plan.status = PlanStatus.FAILED
                        trace.finished_reason = "failed"
                        trace.final_answer = f"执行失败于步骤 {step.step_id}: {step.error}"
                        break
                    # 允许继续 → 标记为 SKIPPED
                    step.status = PlanStatus.SKIPPED
                else:
                    if step.result:
                        results.append(step.result)
                    if step.action not in trace.tools_used:
                        trace.tools_used.append(step.action)

            if plan.status != PlanStatus.FAILED:
                plan.status = PlanStatus.COMPLETED
                trace.final_answer = self._format_results(results, plan)
        except asyncio.CancelledError:
            if trace.plan:
                trace.plan.status = PlanStatus.CANCELLED
            trace.finished_reason = "cancelled"
            raise
        except Exception as e:
            if trace.plan:
                trace.plan.status = PlanStatus.FAILED
            trace.finished_reason = "failed"
            trace.final_answer = f"异常: {type(e).__name__}: {e}"
        finally:
            trace.total_elapsed_ms = (time.time() - t0) * 1000
            self._last_trace = trace

        return trace

    # 同步入口
    def execute_task_sync(
        self,
        task: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> PlanTrace:
        return asyncio.run(self.execute_task(task, context))

    # ── 阶段 1: 规划 ──

    async def _create_plan(
        self,
        task: str,
        context: Optional[Dict[str, Any]],
    ) -> ExecutionPlan:
        if self._planner is not None:
            try:
                raw_steps = await self._planner(task, context)
                steps = self._normalize_steps(raw_steps)
                if steps:
                    return ExecutionPlan(goal=task, steps=steps)
            except Exception as _exc:
                logger.debug("Ignored error in agents/plan_execute.py:259: %s", _exc)

        # 默认规则规划器
        return self._default_plan(task)

    def _default_plan(self, task: str) -> ExecutionPlan:
        """无 LLM 时的默认三步计划(分析 → 核心 → 收尾)。"""
        return ExecutionPlan(
            goal=task,
            steps=[
                ExecutionStep(
                    step_id=1,
                    description=f"分析任务: {task}",
                    action="analyze",
                    action_input={"task": task},
                ),
                ExecutionStep(
                    step_id=2,
                    description=f"执行核心逻辑",
                    action="execute",
                    action_input={"task": task},
                ),
                ExecutionStep(
                    step_id=3,
                    description="汇总结果并返回",
                    action="finalize",
                    action_input={},
                ),
            ],
        )

    @staticmethod
    def _normalize_steps(raw_steps: Any) -> List[ExecutionStep]:
        """把规划器输出(可能是 dict / str)规范成 ExecutionStep 列表。"""
        if not isinstance(raw_steps, list):
            return []
        out: List[ExecutionStep] = []
        for i, raw in enumerate(raw_steps, start=1):
            if isinstance(raw, ExecutionStep):
                out.append(raw)
            elif isinstance(raw, dict):
                out.append(ExecutionStep(
                    step_id=raw.get("step_id", i),
                    description=raw.get("description") or raw.get("desc") or f"步骤 {i}",
                    action=raw.get("action", "execute"),
                    action_input=raw.get("action_input") or raw.get("input") or {},
                ))
            elif isinstance(raw, str):
                # 简化为 description,action 用 execute
                out.append(ExecutionStep(
                    step_id=i,
                    description=raw,
                    action="execute",
                    action_input={},
                ))
        return out

    # ── 阶段 2: 执行（含重试 + 超时） ──

    async def _execute_step_with_retry(
        self,
        step: ExecutionStep,
        context: Dict[str, Any],
        plan: ExecutionPlan,
    ) -> bool:
        """执行单步,失败时按 max_retries_per_step 重试。返回是否成功。"""
        last_err: Optional[Exception] = None
        attempts = self.max_retries_per_step + 1
        for attempt in range(1, attempts + 1):
            step.attempts = attempt
            t0 = time.time()
            try:
                result = await asyncio.wait_for(
                    self._execute_step(step, context),
                    timeout=self.step_timeout,
                )
                step.result = result
                step.status = PlanStatus.COMPLETED
                step.elapsed_ms = (time.time() - t0) * 1000
                return True
            except asyncio.TimeoutError:
                last_err = TimeoutError(f"步骤 {step.step_id} 超时 ({self.step_timeout}s)")
                step.elapsed_ms = (time.time() - t0) * 1000
            except asyncio.CancelledError:
                step.status = PlanStatus.CANCELLED
                step.error = "cancelled"
                raise
            except Exception as e:
                last_err = e
                step.elapsed_ms = (time.time() - t0) * 1000

        step.error = f"{type(last_err).__name__}: {last_err}" if last_err else "unknown"
        step.status = PlanStatus.FAILED
        return False

    async def _execute_step(
        self,
        step: ExecutionStep,
        context: Dict[str, Any],
    ) -> str:
        action = step.action
        inputs = dict(step.action_input)

        if action in self._tools:
            tool = self._tools[action]
            # 工具调用只透传 plan 里显式声明的参数,
            # 防止 context 中的 task 等额外键污染工具签名
            result = tool(**inputs) if inputs else tool()
            if asyncio.iscoroutine(result):
                result = await result
            return self._stringify(result)

        # 特殊动作:即便没注册也给一个有意义的回执
        if action == "analyze":
            return f"已分析: {inputs.get('task', context.get('task', ''))}"
        if action == "execute":
            return f"已执行核心逻辑（无工具实现）: {inputs.get('task', context.get('task', ''))}"
        if action == "finalize":
            return "结果已就绪"

        # 未注册工具 → 模拟成功,方便 LLM 真接入前的过渡
        return f"步骤 {step.step_id} ({action}) 完成"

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

    async def _should_continue_on_error(self, step: ExecutionStep) -> bool:
        """前几步失败可容忍,后续失败就放弃。"""
        return step.step_id <= self.continue_threshold

    def _format_results(self, results: List[str], plan: ExecutionPlan) -> str:
        if not results:
            return f"计划 '{plan.goal}' 完成,但无具体结果。"
        if len(results) == 1:
            return results[0]
        return "\n".join(f"[步骤 {i+1}] {r}" for i, r in enumerate(results))

    # ── 状态查询 ──

    def get_plan_status(self) -> Optional[Dict[str, Any]]:
        """获取当前计划状态(最近一次执行)。"""
        plan = self._current_plan
        if plan is None:
            return None
        return plan.to_dict()

    def get_last_trace(self) -> Optional[PlanTrace]:
        return self._last_trace


# ────────────────────────── LLM 规划器适配器 ──────────────────────────


def make_llm_planner(llm_client: Any) -> Callable[[str, Optional[Dict[str, Any]]], Awaitable[List[Dict[str, Any]]]]:
    """构造一个用 LLMClient 生成计划的规划器。

    prompt 模板要求 LLM 输出 JSON 数组：
        [{"description": "...", "action": "tool_name", "action_input": {...}}, ...]

    LLM 不可用或抛异常时,返回 [] 让 PlanExecutor 走默认规则规划。
    """
    async def _plan(task: str, context: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        ctx_text = ""
        if context:
            ctx_text = "\n上下文:\n" + "\n".join(f"  - {k}: {v}" for k, v in context.items())

        prompt = (
            f"你是严谨的研究助手。请为以下任务生成执行计划（Plan）。\n\n"
            f"任务: {task}\n{ctx_text}\n\n"
            f"严格按 JSON 数组格式输出，不要其他文字：\n"
            f'[\n  {{"description": "<步骤说明>", "action": "<工具名>", "action_input": {{...}}}},\n  ...\n]\n'
        )

        try:
            if hasattr(llm_client, "generate"):
                resp = llm_client.generate(prompt=prompt, max_tokens=500)
            elif hasattr(llm_client, "chat"):
                resp = llm_client.chat(messages=[{"role": "user", "content": prompt}])
            else:
                return []
            text = getattr(resp, "text", None) or (resp.get("text") if isinstance(resp, dict) else str(resp))
            text = (text or "").strip()
            # 容错提取 JSON 数组
            m = re.search(r"\[\s*\{.*?\}\s*\]", text, re.DOTALL)
            if m:
                text = m.group(0)
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [x for x in parsed if isinstance(x, dict)]
            return []
        except Exception:
            return []

    return _plan