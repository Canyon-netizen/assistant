"""agents.cot — Chain of Thought (CoT) 推理链。

按 C-011-1 规格实现。提供：

- ThoughtStep: 推理链中的单步思考（含 action/observation/类别）
- ReasoningTrace: 完整推理轨迹（可序列化/可回放）
- CoTReasoner: 步进式推理器

设计要点：
- 真接 LLMClient（已有 skills/router.LLMClient），LLM 不可用时降级到规则生成
- action 通过 skill router 执行（让 CoT 能调 skill，不是纯文本）
- max_steps 严格限制,避免无限循环
- trace 既支持 dataclass 也支持 dict(供 API 序列化)
- 同步/异步两种接口
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union


# ────────────────────────── 类型 ──────────────────────────


class StepKind(str, Enum):
    """推理步骤的语义类别(便于追踪与可视化)。"""
    ANALYZE = "analyze"      # 拆解问题
    PLAN = "plan"            # 规划下一步
    ACT = "act"              # 调用工具/skill
    OBSERVE = "observe"      # 汇总动作结果
    REFLECT = "reflect"      # 反思/检视
    CONCLUDE = "conclude"    # 给出结论


@dataclass
class ThoughtStep:
    """推理链中的单步思考。

    - step_id: 1..N 全局递增
    - kind: 步骤类别（见 StepKind）
    - thought: 文字思考内容
    - action: 可选动作（如 "skill:arxiv_search.query='DPR'"）
    - observation: 动作执行后观察
    - confidence: 0..1 置信度（LLM 可选返回）
    - elapsed_ms: 本步耗时
    - metadata: 任意扩展数据
    """
    step_id: int
    thought: str
    kind: StepKind = StepKind.ANALYZE
    action: Optional[str] = None
    observation: Optional[str] = None
    confidence: Optional[float] = None
    elapsed_ms: float = 0.0
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["kind"] = self.kind.value
        return d


@dataclass
class ReasoningTrace:
    """一次完整 CoT 推理的轨迹。"""
    query: str
    steps: List[ThoughtStep] = field(default_factory=list)
    answer: Optional[str] = None
    finished_reason: str = "max_steps"  # max_steps / conclusion / failed / interrupted
    total_elapsed_ms: float = 0.0
    used_llm: bool = False
    used_skills: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "query": self.query,
            "steps": [s.to_dict() for s in self.steps],
            "answer": self.answer,
            "finished_reason": self.finished_reason,
            "total_elapsed_ms": self.total_elapsed_ms,
            "used_llm": self.used_llm,
            "used_skills": self.used_skills,
        }


# ────────────────────────── LLM/Action 接口 ──────────────────────────

# 生成思考的接口签名：sync(callable) 或 async(callable)
ThoughtGenerator = Callable[[Dict[str, Any], str, int], Union[str, Awaitable[str]]]
# 执行动作的接口：(action, context) -> observation(字符串)
ActionExecutor = Callable[[str, Dict[str, Any]], Union[str, Awaitable[str]]]


# ────────────────────────── CoTReasoner ──────────────────────────


class CoTReasoner:
    """Chain of Thought 推理器。

    用法：
        reasoner = CoTReasoner(max_steps=8)
        # 方式一：真接 LLM + skill router
        reasoner.bind(generate_thought=llm_cot_thought, execute_action=router.run_skill)
        trace = await reasoner.reason(query="DPR 怎么做的？")

        # 方式二：不接 LLM，纯规则降级（默认行为）
        trace = await reasoner.reason(query="...")

    参数：
        max_steps: 最大推理步数（防无限循环）
        conclusion_keywords: 触发"结论"的中文关键词
        action_keywords: 触发"动作"的关键词
    """

    DEFAULT_CONCLUSION_KEYWORDS = (
        "结论", "答案是", "因此", "综上", "所以", "最终", "结论是",
    )
    DEFAULT_ACTION_KEYWORDS = (
        "需要", "应该", "查询", "搜索", "调用", "执行", "查一下",
    )

    def __init__(
        self,
        max_steps: int = 8,
        conclusion_keywords: Optional[tuple] = None,
        action_keywords: Optional[tuple] = None,
    ) -> None:
        if max_steps < 1:
            raise ValueError(f"max_steps must be >= 1, got {max_steps}")
        self.max_steps = max_steps
        self.conclusion_keywords = conclusion_keywords or self.DEFAULT_CONCLUSION_KEYWORDS
        self.action_keywords = action_keywords or self.DEFAULT_ACTION_KEYWORDS

        self._generate_thought: Optional[ThoughtGenerator] = None
        self._execute_action: Optional[ActionExecutor] = None

    # ── 注入外部能力 ──

    def bind(
        self,
        generate_thought: Optional[ThoughtGenerator] = None,
        execute_action: Optional[ActionExecutor] = None,
    ) -> "CoTReasoner":
        """绑定 LLM 思考生成器与动作执行器(支持链式调用)。"""
        if generate_thought is not None:
            self._generate_thought = generate_thought
        if execute_action is not None:
            self._execute_action = execute_action
        return self

    # ── 主入口 ──

    async def reason(
        self,
        query: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> ReasoningTrace:
        """异步推理入口。"""
        ctx = dict(context or {})
        ctx.setdefault("query", query)
        ctx.setdefault("history", [])

        trace = ReasoningTrace(query=query)
        t0 = time.time()
        answer: Optional[str] = None

        try:
            for step_id in range(1, self.max_steps + 1):
                step_t0 = time.time()
                thought = await self._call_generate(ctx, query, step_id)
                if not thought:
                    thought = self._fallback_thought(query, step_id)

                kind = self._classify_kind(thought, step_id)
                step = ThoughtStep(
                    step_id=step_id,
                    thought=thought,
                    kind=kind,
                    elapsed_ms=(time.time() - step_t0) * 1000,
                )

                # 是否需要执行动作（即便没绑执行器，也先把 action 意图写下来）
                if kind == StepKind.ACT:
                    step.action = self._plan_action(thought)
                    if step.action and self._execute_action is not None:
                        try:
                            obs = await self._call_execute(step.action, ctx)
                            step.observation = obs or "(无返回)"
                            if step.action.startswith("skill:"):
                                skill_name = step.action.split(":", 2)[1].split(".", 1)[0]
                                if skill_name not in trace.used_skills:
                                    trace.used_skills.append(skill_name)
                        except Exception as e:
                            step.observation = f"动作执行失败: {type(e).__name__}: {e}"
                    elif step.action:
                        step.observation = "(未绑定 execute_action,跳过执行)"

                trace.steps.append(step)
                ctx["history"].append(step.to_dict())

                # 是否到达结论
                if self._is_conclusion(thought) or kind == StepKind.CONCLUDE:
                    answer = self._extract_answer(thought)
                    trace.finished_reason = "conclusion"
                    break
        except asyncio.CancelledError:
            trace.finished_reason = "interrupted"
            raise
        except Exception as e:
            trace.finished_reason = "failed"
            trace.steps.append(ThoughtStep(
                step_id=len(trace.steps) + 1,
                thought=f"推理异常: {type(e).__name__}: {e}",
                kind=StepKind.REFLECT,
            ))
        finally:
            trace.total_elapsed_ms = (time.time() - t0) * 1000
            trace.answer = answer if answer else self._finalize_answer(trace)
            trace.used_llm = self._generate_thought is not None

        return trace

    # 同步入口(给不想写 async 的调用方)

    def reason_sync(self, query: str, context: Optional[Dict[str, Any]] = None) -> ReasoningTrace:
        return asyncio.run(self.reason(query, context))

    # ── 内部辅助 ──

    async def _call_generate(self, ctx: Dict[str, Any], query: str, step_id: int) -> str:
        if self._generate_thought is None:
            return ""
        result = self._generate_thought(ctx, query, step_id)
        if asyncio.iscoroutine(result):
            return await result
        return result

    async def _call_execute(self, action: str, ctx: Dict[str, Any]) -> str:
        assert self._execute_action is not None
        result = self._execute_action(action, ctx)
        if asyncio.iscoroutine(result):
            return await result
        return result

    def _classify_kind(self, thought: str, step_id: int) -> StepKind:
        """根据关键词分类(优先级:结论 > 动作 > 分析 > 计划)。

        step_id 只在无法判定时兜底：
        - step_id == 1 → ANALYZE
        - step_id == max_steps 且无关键词 → CONCLUDE
        """
        if any(k in thought for k in self.conclusion_keywords):
            return StepKind.CONCLUDE
        if any(k in thought for k in self.action_keywords):
            return StepKind.ACT
        if step_id == 1:
            return StepKind.ANALYZE
        if step_id == self.max_steps:
            return StepKind.CONCLUDE
        return StepKind.PLAN

    def _fallback_thought(self, query: str, step_id: int) -> str:
        """LLM 不可用时的规则降级。"""
        if step_id == 1:
            return f"分析问题：{query}"
        if step_id == self.max_steps:
            return f"综上，{query} 的结论是：基于已有信息给出答复。"
        return f"步骤 {step_id}：进一步推理中。"

    def _plan_action(self, thought: str) -> Optional[str]:
        """从 thought 文本里抽出最可能需要调用的 skill。"""
        # 简化：含"搜索/查询/arxiv/论文" → arxiv_search
        if any(k in thought for k in ("arxiv", "论文", "文献", "搜索")):
            return "skill:arxiv_search.query='related'"
        if any(k in thought for k in ("github", "代码", "仓库", "复现")):
            return "skill:github_search.query='related'"
        if any(k in thought for k in ("引用", "网络")):
            return "skill:citation_network.query='related'"
        return None

    def _is_conclusion(self, thought: str) -> bool:
        return any(k in thought for k in self.conclusion_keywords)

    def _extract_answer(self, thought: str) -> str:
        return thought

    def _finalize_answer(self, trace: ReasoningTrace) -> str:
        if not trace.steps:
            return ""
        # 综合最后一步作为答案
        last = trace.steps[-1]
        return f"基于 {len(trace.steps)} 步推理：{last.thought}"


# ────────────────────────── LLM 适配器(可选) ──────────────────────────


def make_llm_thought_generator(llm_client: Any) -> ThoughtGenerator:
    """构造一个用 LLMClient 生成思考的适配器(同步)。

    若 llm_client 不可用,返回一个降级生成器(返回空串让 reasoner 走规则)。
    """
    def _gen(ctx: Dict[str, Any], query: str, step_id: int) -> str:
        history = ctx.get("history") or []
        history_text = "\n".join(
            f"  {i+1}. {h.get('thought','')}" for i, h in enumerate(history[-3:])
        ) or "(无)"

        prompt = (
            f"你是一个严谨的研究助手。请用中文进行第 {step_id} 步推理。\n\n"
            f"用户问题：{query}\n\n"
            f"历史步骤：\n{history_text}\n\n"
            f"只输出一段简洁的中文思考，不要分点。"
        )

        try:
            # LLMClient.generate 通常是同步的；如果不存在则降级
            if hasattr(llm_client, "generate"):
                resp = llm_client.generate(prompt=prompt, max_tokens=200)
            elif hasattr(llm_client, "chat"):
                resp = llm_client.chat(messages=[{"role": "user", "content": prompt}])
            else:
                return ""
            text = getattr(resp, "text", None) or (resp.get("text") if isinstance(resp, dict) else str(resp))
            return (text or "").strip()
        except Exception:
            return ""

    return _gen


def make_skill_action_executor(router: Any) -> ActionExecutor:
    """构造一个把 action 路由到 skill 的执行器。"""
    def _exec(action: str, ctx: Dict[str, Any]) -> str:
        if not action.startswith("skill:"):
            return ""
        # 形如 "skill:arxiv_search.query='DPR'"
        try:
            body = action[len("skill:"):]
            name, _, rest = body.partition(".")
            # 简单解析 query='xxx' / top_k=5
            kwargs: Dict[str, Any] = {}
            for chunk in rest.split("."):
                if "=" not in chunk:
                    continue
                k, v = chunk.split("=", 1)
                v = v.strip()
                if v.startswith("'") and v.endswith("'"):
                    v = v[1:-1]
                elif v.startswith('"') and v.endswith('"'):
                    v = v[1:-1]
                else:
                    try:
                        v = int(v)
                    except ValueError:
                        try:
                            v = float(v)
                        except ValueError:
                            pass
                kwargs[k] = v

            if hasattr(router, "run_skill"):
                # 避免与 router 默认参数冲突：如果 kwargs 里已有 query/... 则不传默认
                kwargs_for_call = {k: v for k, v in kwargs.items() if k not in ("name",)}
                result = router.run_skill(name=name, **kwargs_for_call)
            elif hasattr(router, "run"):
                kwargs_for_call = {k: v for k, v in kwargs.items() if k not in ("name",)}
                result = router.run(name=name, **kwargs_for_call)
            else:
                return "router 不支持 run/run_skill"

            # 摘要返回
            if isinstance(result, dict):
                items = result.get("papers") or result.get("results") or result.get("data") or []
                if isinstance(items, list) and items:
                    preview = items[:2]
                    summary = "; ".join(
                        (p.get("title") or p.get("name") or str(p))[:80] for p in preview
                        if isinstance(p, dict)
                    )
                    return f"召回 {len(items)} 条：{summary}"
                return f"OK：{list(result.keys())[:5]}"
            return str(result)[:200]
        except Exception as e:
            return f"skill 执行失败: {type(e).__name__}: {e}"

    return _exec
