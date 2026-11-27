"""agents.self_reflection — Agent 自我反思。

按 C-014-1 规格实现。提供：

- ReflectionQuality enum: EXCELLENT / GOOD / NEEDS_IMPROVEMENT / FAILED
- ReflectionResult dataclass: 单次反思结果
- SelfReflector: 迭代改进直到达标或达 max_iterations

设计要点：
- 评估/改进/应用三个环节都可注入（LLM/规则均可）
- 默认规则评估器（基于长度/错误关键词/confidence 阈值）
- 真接 LLMClient 时自动走 LLM 评估
- 反思历史可查、可重置
- max_iterations 防无限循环
- 与 cot/react 风格统一
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union  # noqa: F401
import logging
logger = logging.getLogger(__name__)


# ────────────────────────── 类型 ──────────────────────────


class ReflectionQuality(str, Enum):
    """反思质量等级(从高到低)。"""
    EXCELLENT = "excellent"
    GOOD = "good"
    NEEDS_IMPROVEMENT = "needs_improvement"
    FAILED = "failed"


@dataclass
class ReflectionResult:
    """单次反思的结果。"""
    quality: ReflectionQuality
    issues: List[str] = field(default_factory=list)
    improvements: List[str] = field(default_factory=list)
    revised_output: Optional[str] = None
    confidence: float = 0.0
    iteration: int = 0
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["quality"] = self.quality.value
        return d

    @property
    def passed(self) -> bool:
        """质量是否达标(GOOD 及以上)。"""
        return self.quality in (ReflectionQuality.EXCELLENT, ReflectionQuality.GOOD)


# 异步/同步函数签名类型别名
Evaluator = Callable[..., Any]
Improver = Callable[..., Any]


# ────────────────────────── SelfReflector ──────────────────────────


class SelfReflector:
    """自我反思器。

    用法：
        reflector = SelfReflector(max_iterations=3, quality_threshold=0.7)

        # 方式一：默认规则评估器
        result = await reflector.reflect(task="...", output="...")

        # 方式二：注入 LLM 评估/改进
        reflector.bind(
            evaluate=make_llm_evaluator(llm_client),
            improve=make_llm_improver(llm_client),
        )
        result = await reflector.reflect(task="...", output="...")

    参数：
        max_iterations: 最大反思轮数（含首次评估）
        quality_threshold: 视为通过的 confidence 阈值（>= 通过）
        min_output_length: 输出长度下限（过短视为需要改进）
        fail_keywords: 视为失败的关键词（error / 失败 / exception）
    """

    DEFAULT_FAIL_KEYWORDS = ("error", "失败", "exception", "traceback", "错误")
    DEFAULT_NEEDS_IMPROVEMENT_LENGTH = 10  # < 10 字视为过短
    DEFAULT_QUALITY_THRESHOLD = 0.7

    def __init__(
        self,
        max_iterations: int = 3,
        quality_threshold: float = DEFAULT_QUALITY_THRESHOLD,
        min_output_length: int = DEFAULT_NEEDS_IMPROVEMENT_LENGTH,
        fail_keywords: Optional[tuple] = None,
    ) -> None:
        if max_iterations < 1:
            raise ValueError(f"max_iterations must be >= 1, got {max_iterations}")
        if not 0.0 <= quality_threshold <= 1.0:
            raise ValueError(f"quality_threshold must be in [0, 1], got {quality_threshold}")

        self.max_iterations = max_iterations
        self.quality_threshold = quality_threshold
        self.min_output_length = min_output_length
        self.fail_keywords = fail_keywords or self.DEFAULT_FAIL_KEYWORDS

        self._reflection_history: List[ReflectionResult] = []
        self._evaluate_fn: Optional[Evaluator] = None
        self._improve_fn: Optional[Improver] = None

    # ── 注入 ──

    def bind(
        self,
        evaluate: Optional[Evaluator] = None,
        improve: Optional[Improver] = None,
    ) -> "SelfReflector":
        """注入评估/改进函数(支持链式)。"""
        if evaluate is not None:
            self._evaluate_fn = evaluate
        if improve is not None:
            self._improve_fn = improve
        return self

    # ── 主入口 ──

    async def reflect(
        self,
        task: str,
        output: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> ReflectionResult:
        """对给定输出做自我反思,迭代改进直到达标或达 max_iterations。"""
        ctx = dict(context or {})
        self._reflection_history.clear()

        current_output = output
        result: Optional[ReflectionResult] = None

        for iteration in range(1, self.max_iterations + 1):
            t0 = time.time()
            try:
                result = await self._call_evaluate(task, current_output, ctx)
                result.iteration = iteration
                # 改进后的轮次:把当前已应用改进的输出记录为 revised_output 初值
                if current_output != output:
                    result.revised_output = current_output
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # 评估失败 → 视为 FAILED,带错误信息
                result = ReflectionResult(
                    quality=ReflectionQuality.FAILED,
                    issues=[f"评估异常: {type(e).__name__}: {e}"],
                    confidence=0.0,
                    iteration=iteration,
                )
            self._reflection_history.append(result)

            if result.passed:
                # 已达标,不再改进
                return result

            if iteration >= self.max_iterations:
                # 已达上限,即使未达标也停止
                return result

            # 生成改进建议并应用
            try:
                improvements = await self._call_generate_improvements(task, current_output, result.issues, ctx)
                result.improvements = improvements
                revised = await self._call_apply_improvements(task, current_output, improvements, ctx)
                if revised and revised != current_output:
                    current_output = revised
                    result.revised_output = revised
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # 改进失败 → 不再循环
                result.improvements.append(f"(改进失败: {type(e).__name__}: {e})")
                return result

            # 加 elapsed 信息便于追踪
            result.timestamp = time.time()  # 用最后一次更新的时间

        # 循环结束(理论不会到这里,因为最后一次迭代会 return)
        return result if result is not None else ReflectionResult(
            quality=ReflectionQuality.FAILED,
            issues=["reflect() 未产生结果(异常状态)"],
            confidence=0.0,
        )

    def reflect_sync(
        self,
        task: str,
        output: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> ReflectionResult:
        return asyncio.run(self.reflect(task, output, context))

    # ── 内部：评估 ──

    async def _call_evaluate(self, task: str, output: str, ctx: Dict[str, Any]) -> ReflectionResult:
        if self._evaluate_fn is None:
            return self._default_evaluate(task, output, ctx)
        result = self._evaluate_fn(task, output, ctx)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    def _default_evaluate(self, task: str, output: str, ctx: Dict[str, Any]) -> ReflectionResult:
        """默认规则评估器(LLM 不可用时使用)。"""
        issues: List[str] = []
        improvements: List[str] = []

        text = (output or "").strip()
        lower = text.lower()

        # 1. 空输出 → FAILED
        if not text:
            return ReflectionResult(
                quality=ReflectionQuality.FAILED,
                issues=["输出为空"],
                improvements=["重新生成输出"],
                confidence=0.0,
            )

        # 2. 错误关键词 → FAILED
        for kw in self.fail_keywords:
            if kw in lower:
                issues.append(f"输出包含错误关键词: '{kw}'")

        # 3. 过短 → NEEDS_IMPROVEMENT
        if len(text) < self.min_output_length:
            issues.append(f"输出过短（{len(text)} < {self.min_output_length}）")

        # 4. 综合判定
        has_error_kw = any(kw in lower for kw in self.fail_keywords)
        too_short = len(text) < self.min_output_length

        if has_error_kw:
            # 含错误关键词 → 直接 FAILED(无论长度)
            quality = ReflectionQuality.FAILED
            confidence = 0.2
        elif too_short:
            quality = ReflectionQuality.NEEDS_IMPROVEMENT
            confidence = 0.4
        elif len(text) < self.min_output_length * 2:
            quality = ReflectionQuality.GOOD
            confidence = 0.75
        else:
            quality = ReflectionQuality.EXCELLENT
            confidence = 0.9

        return ReflectionResult(
            quality=quality,
            issues=issues,
            improvements=improvements,
            confidence=confidence,
        )

    # ── 内部：改进 ──

    async def _call_generate_improvements(
        self,
        task: str,
        output: str,
        issues: List[str],
        ctx: Dict[str, Any],
    ) -> List[str]:
        if self._improve_fn is not None:
            improvements = self._improve_fn(task, output, issues, ctx)
            if asyncio.iscoroutine(improvements):
                improvements = await improvements
            return list(improvements or [])
        return self._default_improvements(issues)

    async def _call_apply_improvements(
        self,
        task: str,
        output: str,
        improvements: List[str],
        ctx: Dict[str, Any],
    ) -> str:
        # _improve_fn 既用作"生成建议"也用作"应用改进"两个角色;
        # 默认实现里两者职责不同,所以 _call_generate_improvements 直接传 list
        # 而这里我们让 improve_fn 既可返回 str 也可返回 list,统一当作"修订后输出"
        if self._improve_fn is not None:
            try:
                result = self._improve_fn(task, output, improvements, ctx)
                if asyncio.iscoroutine(result):
                    result = await result
                # 如果返回 list,join 成修订说明;返回 str 直接用
                if isinstance(result, list):
                    return self._default_apply(task, output, result)
                if isinstance(result, str) and result:
                    return result
                # 返回空 → fallback
            except Exception as _exc:
                logger.debug("Ignored error in agents/self_reflection.py:303: %s", _exc)
        return self._default_apply(task, output, improvements)

    @staticmethod
    def _default_improvements(issues: List[str]) -> List[str]:
        if not issues:
            return ["优化输出结构", "增加细节"]
        return [f"修复: {issue}" for issue in issues] + ["扩充输出"]

    @staticmethod
    def _default_apply(task: str, output: str, improvements: List[str]) -> str:
        """默认改进应用：标记改进点,保留原内容（无 LLM 时的占位）。"""
        if not improvements:
            return output
        marker = " ".join(f"[改进:{imp[:30]}]" for imp in improvements[:3])
        return f"{output}\n\n---\n本次反思已记录 {len(improvements)} 项改进：{marker}"

    # ── 状态查询 ──

    def get_reflection_history(self) -> List[Dict[str, Any]]:
        return [r.to_dict() for r in self._reflection_history]

    def reset_history(self) -> None:
        self._reflection_history.clear()

    def get_last_result(self) -> Optional[ReflectionResult]:
        return self._reflection_history[-1] if self._reflection_history else None


# ────────────────────────── LLM 适配器 ──────────────────────────


def make_llm_evaluator(llm_client: Any) -> Evaluator:
    """构造一个用 LLM 评估输出的适配器。

    prompt 要求 LLM 输出严格 JSON：
        {"quality": "excellent"|"good"|"needs_improvement"|"failed",
         "issues": [...], "improvements": [...], "confidence": 0.0~1.0}

    LLM 不可用或抛异常时,返回一个默认 evaluator 抛 FAILED,
    让 SelfReflector 走默认规则评估作为兜底。
    """
    def _eval(task: str, output: str, ctx: Optional[Dict[str, Any]]) -> ReflectionResult:
        prompt = (
            f"你是严格的研究评审。请评估以下输出的质量。\n\n"
            f"任务: {task}\n\n"
            f"输出: {output}\n\n"
            f"严格按 JSON 输出（不要其他文字）：\n"
            f'{{\n  "quality": "excellent|good|needs_improvement|failed",\n'
            f'  "issues": ["..."],\n'
            f'  "improvements": ["..."],\n'
            f'  "confidence": 0.0\n}}'
        )
        try:
            if hasattr(llm_client, "generate"):
                resp = llm_client.generate(prompt=prompt, max_tokens=300)
            elif hasattr(llm_client, "chat"):
                resp = llm_client.chat(messages=[{"role": "user", "content": prompt}])
            else:
                raise RuntimeError("llm_client 不支持 generate/chat")
            text = getattr(resp, "text", None) or (resp.get("text") if isinstance(resp, dict) else str(resp))
            text = (text or "").strip()
            # 容错提取 {...}
            m = re.search(r"\{.*\}", text, re.DOTALL)
            if m:
                parsed = json.loads(m.group(0))
            else:
                parsed = json.loads(text)
            return ReflectionResult(
                quality=ReflectionQuality(parsed.get("quality", "needs_improvement")),
                issues=list(parsed.get("issues") or []),
                improvements=list(parsed.get("improvements") or []),
                confidence=float(parsed.get("confidence", 0.5)),
            )
        except Exception as e:
            return ReflectionResult(
                quality=ReflectionQuality.FAILED,
                issues=[f"LLM 评估异常: {type(e).__name__}: {e}"],
                confidence=0.0,
            )
    return _eval


def make_llm_improver(llm_client: Any) -> Improver:
    """构造一个用 LLM 改进输出的适配器。

    第一个返回值: List[str] (建议列表,调用时用)
    实际使用：作为 improver 时返回的是"改进后的输出"字符串
    """
    def _improve(task: str, output: str, improvements_or_issues: List[str], ctx: Optional[Dict[str, Any]]) -> str:
        # 第一个调用是 generate_improvements(list 输出),
        # 但因为只支持一个签名,这里返回字符串当作"改进后输出"
        prompt = (
            f"你是严谨的研究助手。请根据改进建议重新生成输出。\n\n"
            f"任务: {task}\n\n"
            f"原输出: {output}\n\n"
            f"改进建议: {', '.join(improvements_or_issues)}\n\n"
            f"直接输出改进后的内容，不要前缀说明。"
        )
        try:
            if hasattr(llm_client, "generate"):
                resp = llm_client.generate(prompt=prompt, max_tokens=500)
            elif hasattr(llm_client, "chat"):
                resp = llm_client.chat(messages=[{"role": "user", "content": prompt}])
            else:
                return output  # 降级
            text = getattr(resp, "text", None) or (resp.get("text") if isinstance(resp, dict) else str(resp))
            return (text or "").strip() or output
        except Exception:
            return output
    return _improve