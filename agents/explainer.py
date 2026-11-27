"""agents.explainer — 检查结果可解释性（C-027）。

路径选择：与 scorer / number_checker / calibration / threshold_config /
consistency_checker 同放在 agents/ 下。

核心能力：
- ReasonStep：单步推理 + 证据 + 规则 + 置信度
- CheckExplanation：claim + verdict + 步骤序列 + summary + recommendation
- CheckExplainer：
  - explain(check_results) — 批量检查结果 → 完整解释
  - explain_simple(results) → markdown 字符串
  - register_template(check_type, verdict, tmpl) — 自定义模板

修复 spec bug：
1. min(generator, default=...) 在 Python 3.9 上不可用 → 改用 next/列表
2. "不" in reasoning 判断失败太宽 → 改用 result["passed"] 字段
3. 内置模板的字段名以 result 为准，不是固定参数
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional


Verdict = Literal["pass", "fail", "uncertain"]


# ─── 数据类 ───────────────────────────────────────────────────────────────


@dataclass
class ReasonStep:
    """推理链中的单步说明。"""
    step: int
    reasoning: str
    evidence: List[str] = field(default_factory=list)
    rule_applied: str = ""
    confidence: float = 0.5
    # ⚠ 2026-10-03 加。**这个字段原先不存在**，是本模块一处假绿的根因。
    #
    # 实测（把真实的 citation_format/error 与 url_malformed/warning 喂进来，
    # 且**逐条显式给了 verdict**）：
    #
    #     **判定**: ✅ 通过
    #     共执行 2 项检查（citation_format×1, url_malformed×1）。 所有检查均通过。
    #
    # 而其中一条的 verdict 明确是 `fail`。
    # 根因：`_build_step` 收到了调用方显式传的 `verdict`，**却没存**，
    # 于是 `_step_verdict_key()` 只能回头在 reasoning 文本里找
    # 「矛盾 / 不符 / 未找到」这些关键词硬猜 —— 而 `FactIssue.message`
    # 不保证含这些词，于是「规则确实没过」被猜成 `pass`。
    #
    # ⇒ verdict 现在**由构建方如实记下来**，关键词猜测只作为
    #   「压根没给 verdict」时的兜底，且那条兜底路径会被判据盯住。
    #   `None` = 本步没有权威判定（由 `_step_verdict_key` 兜底推断）。
    verdict: Optional[str] = None


@dataclass
class CheckExplanation:
    """单条声明的事实检查完整解释。"""
    claim: str
    verdict: Verdict
    overall_confidence: float
    steps: List[ReasonStep] = field(default_factory=list)
    summary: str = ""
    recommendation: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "claim": self.claim,
            "verdict": self.verdict,
            "overall_confidence": self.overall_confidence,
            "summary": self.summary,
            "recommendation": self.recommendation,
            "steps": [
                {
                    "step": s.step,
                    "reasoning": s.reasoning,
                    "evidence": list(s.evidence),
                    "rule_applied": s.rule_applied,
                    "confidence": s.confidence,
                }
                for s in self.steps
            ],
        }

    def to_markdown(self) -> str:
        lines = [
            "## 事实检查结果",
            "",
            f"**声明**: {self.claim}",
            self._verdict_label(),
            f"**置信度**: {self.overall_confidence:.1%}",
            "",
            "### 推理过程",
        ]
        for step in self.steps:
            lines.append("")
            lines.append(f"**步骤 {step.step}**: {step.reasoning}")
            lines.append(f"- 规则: `{step.rule_applied}`")
            if step.evidence:
                for ev in step.evidence:
                    lines.append(f"- 证据: {ev}")
            lines.append(f"- 置信度: {step.confidence:.1%}")
        if self.summary:
            lines += ["", "### 总结", self.summary]
        if self.recommendation:
            lines += ["", "### 建议", self.recommendation]
        return "\n".join(lines)

    def _verdict_label(self) -> str:
        return {
            "pass": "**判定**: ✅ 通过",
            "fail": "**判定**: ❌ 不通过",
            "uncertain": "**判定**: ⚠️ 不确定",
        }[self.verdict]


# ─── 默认模板 ────────────────────────────────────────────────────────────


DEFAULT_TEMPLATES: Dict[str, Dict[str, str]] = {
    "accuracy": {
        "pass": "{claim} 与权威数据源 '{source}' 一致，误差在容差范围内。",
        "fail": "{claim} 与 '{source}' 不符，期望值 {expected}，实际 {actual}，误差 {error:.1%}。",
        "uncertain": "{claim} 的准确性需要人工核对（缺乏权威数据）。",
    },
    "consistency": {
        "pass": "在上下文中未发现与 {subject} 相关的矛盾声明。",
        "fail": "发现矛盾：{conflict}。位置：{location}。",
        "uncertain": "上下文中有 {subject} 的多种说法，需要人工裁定。",
    },
    "hallucination": {
        "pass": "声明包含适当的限定词，语气谨慎。",
        "fail": "声明 '{claim}' 缺乏来源支撑或语气过于确定，存在幻觉风险。",
        "uncertain": "声明语气介于确定和不确定之间，建议补充引用。",
    },
    "citation": {
        "pass": "找到 {count} 个来源支撑，平均可信度 {avg_conf:.1%}。",
        "fail": "未找到可验证的来源。建议补充引用。",
        "uncertain": "来源数量不足（{count}），建议补充 {needed} 个以上。",
    },
    "numeric": {
        "pass": "{claim} 中的数字 {value} 与 ground truth {expected} 一致（误差 {error:.2%}）。",
        "fail": "{claim} 中的数字 {value} 与 ground truth {expected} 不符（误差 {error:.2%}，超容限 {tolerance:.2%}）。",
        "uncertain": "{claim} 中的数字 {value} 无法与已知数据源对比。",
    },
}


# ─── CheckExplainer ──────────────────────────────────────────────────────


class CheckExplainer:
    """将一批结构化检查结果转成人类可读的解释。"""

    def __init__(self, templates: Optional[Dict[str, Dict[str, str]]] = None) -> None:
        self._templates: Dict[str, Dict[str, str]] = {}
        # 先加载默认，再用户覆盖
        for check_type, verdicts in DEFAULT_TEMPLATES.items():
            self._templates[check_type] = dict(verdicts)
        if templates:
            for check_type, verdicts in templates.items():
                self._templates.setdefault(check_type, {})
                self._templates[check_type].update(verdicts)
        self._step_counter = 0

    def register_template(self, check_type: str, verdict: str, template: str) -> None:
        """注册/覆盖模板。"""
        self._templates.setdefault(check_type, {})
        self._templates[check_type][verdict] = template

    # ── 入口 ──

    def explain(self, check_results: List[Dict[str, Any]]) -> CheckExplanation:
        """根据检查结果生成解释。"""
        self._step_counter = 0
        claim = (check_results[0].get("claim") or "") if check_results else ""

        steps: List[ReasonStep] = []
        for result in check_results:
            step = self._build_step(result)
            if step:
                steps.append(step)

        verdict, confidence = self._aggregate_verdict(steps, check_results)
        recommendation = self._recommendation_for(verdict)
        summary = self._generate_summary(steps, verdict)

        return CheckExplanation(
            claim=claim,
            verdict=verdict,
            overall_confidence=confidence,
            steps=steps,
            summary=summary,
            recommendation=recommendation,
        )

    def explain_simple(self, check_results: List[Dict[str, Any]]) -> str:
        """直接返回 markdown 字符串（适合聊天窗口）。"""
        return self.explain(check_results).to_markdown()

    # ── 内部 ──

    def _build_step(self, result: Dict[str, Any]) -> Optional[ReasonStep]:
        """根据单个 result 构建一个 ReasonStep。"""
        self._step_counter += 1
        check_type = result.get("type", "unknown")
        template = self._templates.get(check_type)

        if template is None:
            return ReasonStep(
                step=self._step_counter,
                reasoning=result.get("message") or f"执行了 {check_type} 检查",
                evidence=list(result.get("evidence") or []),
                rule_applied=check_type,
                confidence=float(result.get("confidence", 0.5)),
                # ⚠ 原来这一支**不算也不存** verdict，交给下游关键词去猜。
                verdict=self._result_verdict(result),
            )

        verdict = self._result_verdict(result)
        tmpl = template.get(verdict) or template.get("fail") or template.get("pass", "{claim}")

        # 安全格式化：缺字段时不抛
        try:
            reasoning = tmpl.format(**{k: v for k, v in result.items() if isinstance(v, (str, int, float))})
        except (KeyError, IndexError, ValueError):
            reasoning = tmpl.replace("{claim}", str(result.get("claim", "")))

        return ReasonStep(
            step=self._step_counter,
            reasoning=reasoning,
            evidence=list(result.get("evidence") or []),
            rule_applied=check_type,
            confidence=float(result.get("confidence", 0.5)),
            # ⚠ 关键：verdict 在上面**已经算出来了**（`verdict = self._result_verdict(result)`），
            #   原来却只用来挑模板、不写进 ReasonStep ⇒ 聚合阶段拿不到它，
            #   只好回头在 reasoning 文本里猜「矛盾/不符/未找到」。
            verdict=verdict,
        )

    @staticmethod
    def _result_verdict(result: Dict[str, Any]) -> str:
        """从 result dict 推断 verdict：显式 verdict 字段优先，passed 字段兜底。"""
        if "verdict" in result:
            v = str(result["verdict"]).lower()
            if v in ("pass", "fail", "uncertain"):
                return v
        if "passed" in result:
            return "pass" if bool(result["passed"]) else "fail"
        # 默认：uncertain（未知）
        return "uncertain"

    def _aggregate_verdict(
        self,
        steps: List[ReasonStep],
        check_results: List[Dict[str, Any]],
    ) -> tuple:
        """综合各 step 的 verdict → 整体 verdict + 置信度。

        规则：
            - 任一 fail → 整体 fail
            - 否则任一 uncertain → 整体 uncertain
            - 否则 pass
        """
        verdict_map = {self._step_verdict_key(s): s for s in steps}

        if "fail" in verdict_map:
            verdict = "fail"
            confidences = [s.confidence for s in steps if self._step_verdict_key(s) == "fail"]
            confidence = min(confidences) if confidences else 0.0
        elif "uncertain" in verdict_map:
            verdict = "uncertain"
            confidences = [s.confidence for s in steps if self._step_verdict_key(s) == "uncertain"]
            confidence = sum(confidences) / len(confidences) if confidences else 0.5
        elif verdict_map:
            verdict = "pass"
            confidences = [s.confidence for s in steps]
            confidence = min(confidences) if confidences else 1.0
        else:
            verdict = "pass"
            confidence = 1.0

        return verdict, round(float(confidence), 4)

    def _step_verdict_key(self, step: ReasonStep) -> str:
        """本步的 verdict。**有权威判定就用它**。

        ⚠ 2026-10-03 改。原来的实现**只有猜**：

            if "矛盾" in r or "不符" in r or "未找到" in r: return "fail"
            ...

        而 `FactIssue.message` 不保证含这些词。于是实测出现：
        一条 `verdict="fail"` 的 citation_format 错误被渲染成
        「✅ 通过 / 所有检查均通过」。

        ⇒ 关键词猜测**对正常路径已经不可达**：`explain()` 建的每个 step
          都带 verdict（`_result_verdict` 永不返回 None），而调用方没给
          任何判定时它返回 `uncertain` —— 「不知道」就是「不确定」，
          这是诚实答案，不该再拿文本关键词去猜一个更像样的结论。
          下面那段关键词只对**手工构造 `ReasonStep(verdict=None)`** 的调用方
          （现存 20 条测试里有）保留，避免把它们的既有行为改掉。
        """
        v = getattr(step, "verdict", None)
        if v in ("pass", "fail", "uncertain"):
            return v
        r = step.reasoning
        if "矛盾" in r or "不符" in r or "未找到" in r:
            return "fail"
        if "不确定" in r or "需要人工" in r or "不足" in r:
            return "uncertain"
        return "pass"

    @staticmethod
    def _recommendation_for(verdict: str) -> str:
        return {
            "pass": "",
            "fail": "建议人工复核上述问题后重新生成内容。",
            "uncertain": "建议补充来源或使用更谨慎的表述。",
        }[verdict]

    def _generate_summary(self, steps: List[ReasonStep], verdict: str) -> str:
        counts: Dict[str, int] = {}
        for s in steps:
            key = self._step_verdict_key(s)
            counts[key] = counts.get(key, 0) + 1
        rule_counts: Dict[str, int] = {}
        for s in steps:
            r = s.rule_applied
            rule_counts[r] = rule_counts.get(r, 0) + 1

        rule_str = ", ".join(f"{r}×{c}" for r, c in rule_counts.items()) or "无"
        head = f"共执行 {len(steps)} 项检查（{rule_str}）。"
        if verdict == "pass":
            tail = "所有检查均通过。"
        elif verdict == "fail":
            tail = f"{counts.get('fail', 0)} 项检查未通过。"
        else:
            tail = f"{counts.get('uncertain', 0)} 项结果不确定，{counts.get('fail', 0)} 项未通过。"
        return f"{head} {tail}"