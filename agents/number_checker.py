"""agents.number_checker — 数字一致性核查（C-023）。

路径选择：与 scorer 同放在 agents/ 下（CLAUDE.md 已统一 agents/ 为 agent 相关模块路径）。

核心能力：
- NumberFact：文本中抽取出的一个数字（含 raw / value / unit / ntype / position）
- NumberCheckResult：vs ground_truth 的比对结果（passed / error_margin / message）
- NumberChecker：
  - extract_numbers(text) — 正则抽取百分比 / 货币 / 数量 / 年份
  - check(fact, ground_truth) — 单数字容差比对
  - check_all(text, ground_truths) — 模式匹配 + 批量比对

修复 spec bug：百分比/货币的相对误差分母应该是 abs(expected) 而非 expected，
避免 ground_truth=0 时把"绝对误差 0.001"放大成"无穷大 %"。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union


# ─── 数据类 ───────────────────────────────────────────────────────────────


@dataclass
class NumberFact:
    """文本中抽取出的一个数字事实。"""
    raw: str            # 原始文本，如 "99.5%" / "¥1,234.56"
    value: float        # 解析后的数值
    unit: str           # 单位：% / CNY / USD / EUR / count / year
    ntype: str          # 类型：percentage / currency / count / year
    position: int       # 在原文中的起始偏移


@dataclass
class NumberCheckResult:
    """单个数字 vs ground_truth 的比对结果。"""
    fact: NumberFact
    expected: Optional[float]
    passed: bool
    error_margin: float      # 相对误差或绝对误差（视 ntype 而定）
    message: str = ""

    def to_dict(self) -> Dict[str, Union[str, float, bool, int, None]]:
        return {
            "raw": self.fact.raw,
            "value": self.fact.value,
            "unit": self.fact.unit,
            "ntype": self.fact.ntype,
            "position": self.fact.position,
            "expected": self.expected,
            "passed": self.passed,
            "error_margin": self.error_margin,
            "message": self.message,
        }


# ─── 数字提取 ────────────────────────────────────────────────────────────


# 各类型正则：捕获组 1 是数字字符串
_NUMBER_PATTERNS: Dict[str, "re.Pattern[str]"] = {
    "percentage": re.compile(r"(-?\d+(?:\.\d+)?)\s*%"),
    # 货币：¥/$/€/£ 前缀；千分位逗号；最多 2 位小数
    "currency": re.compile(r"[¥$€£]\s*(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)"),
    # 数量：数字 + 个/人/次/件/条/位
    "count": re.compile(r"(\d+(?:\.\d+)?)\s*(?:个|人|次|件|条|位|只|条)"),
    # 年份：19xx / 20xx 年
    "year": re.compile(r"((?:19|20)\d{2})\s*年?"),
}

_CURRENCY_SYMBOL_TO_UNIT: Dict[str, str] = {
    "¥": "CNY", "$": "USD", "€": "EUR", "£": "GBP",
}

# ground_truth 是 key（pattern）→ expected float 的字典
GroundTruthDict = Dict[str, float]


class NumberChecker:
    """数字一致性核查器。

    Args:
        rel_tolerance: 百分比/货币的相对误差容限（默认 1%）
        abs_tolerance: count / 其他类型的绝对误差容限（默认 0.01）
    """

    def __init__(
        self,
        rel_tolerance: float = 0.01,
        abs_tolerance: float = 0.01,
    ) -> None:
        if rel_tolerance < 0 or abs_tolerance < 0:
            raise ValueError("容限必须 ≥ 0")
        self.rel_tolerance = rel_tolerance
        self.abs_tolerance = abs_tolerance

    def check_literal_evidence(self, text: str, quotes: List[str]) -> Dict[str, Any]:
        """已验证引句中的精确同值核对；独立于历史容差检查，不换算或推算。"""
        from core.numeric_evidence import review_numeric_evidence
        return review_numeric_evidence(text, quotes)

    def extract_numbers(self, text: str) -> List[NumberFact]:
        """从 text 中按 4 种类型抽取所有数字事实。"""
        results: List[NumberFact] = []
        if not text:
            return results
        for ntype, pattern in _NUMBER_PATTERNS.items():
            for m in pattern.finditer(text):
                raw = m.group(0).strip()
                raw_val = m.group(1).replace(",", "")
                try:
                    value = float(raw_val)
                except ValueError:
                    continue
                unit = self._infer_unit(raw, ntype)
                results.append(NumberFact(
                    raw=raw, value=value, unit=unit, ntype=ntype,
                    position=m.start(),
                ))
        # 按出现位置排序（spec 未要求，但便于测试与展示）
        results.sort(key=lambda f: f.position)
        return results

    @staticmethod
    def _infer_unit(raw: str, ntype: str) -> str:
        if ntype == "percentage":
            return "%"
        if ntype == "year":
            return "year"
        if ntype == "currency":
            for sym, unit in _CURRENCY_SYMBOL_TO_UNIT.items():
                if sym in raw:
                    return unit
            return "USD"  # 兜底
        return "count"

    # ── 比对 ──

    def check(self, fact: NumberFact, ground_truth: float) -> NumberCheckResult:
        """对单个数字 fact 做容差比对。"""
        expected = float(ground_truth)
        if fact.ntype in ("percentage", "currency"):
            # 相对误差；分母用 abs(expected) 避免 0 放大
            denom = max(abs(expected), 1e-9)
            error = abs(fact.value - expected) / denom
            passed = error <= self.rel_tolerance
            unit_str = "%" if fact.ntype == "percentage" else fact.unit
            message = (
                f"{fact.raw} vs {expected}{unit_str} "
                f"(相对误差 {error:.2%}, 容限 {self.rel_tolerance:.2%})"
            )
            return NumberCheckResult(
                fact=fact, expected=expected, passed=passed,
                error_margin=error, message=message,
            )
        # count / year：绝对误差
        abs_err = abs(fact.value - expected)
        passed = abs_err <= self.abs_tolerance
        return NumberCheckResult(
            fact=fact, expected=expected, passed=passed,
            error_margin=abs_err,
            message=f"{fact.raw} vs {expected} (绝对误差 {abs_err}, 容限 {self.abs_tolerance})",
        )

    def check_all(
        self,
        text: str,
        ground_truths: Union[List[Tuple[str, float]], GroundTruthDict],
    ) -> List[NumberCheckResult]:
        """抽取文本中的数字并逐个比对。

        Args:
            text: 待核查文本
            ground_truths: 模式 → 期望值的映射（dict）或 (pattern, expected) 元组列表

        Returns:
            匹配到 ground_truth 的 NumberCheckResult 列表；未匹配的 fact 被丢弃

        匹配规则（first-match-wins）：
            - pattern 在 fact.raw 里（精准）
            - 或 pattern 在 fact 上下文 ±20 字符内（容错）
            - 一旦 pattern 被某个 fact 用掉，从候选中移除（避免远处的 fact 误匹配）
        """
        facts = self.extract_numbers(text)
        if isinstance(ground_truths, dict):
            gt_list: List[Tuple[str, float]] = list(ground_truths.items())
        else:
            gt_list = list(ground_truths)

        results: List[NumberCheckResult] = []
        for fact in facts:
            ctx_start = max(0, fact.position - 20)
            ctx_end = fact.position + len(fact.raw) + 20
            ctx = text[ctx_start:ctx_end]
            matched_idx = -1
            matched_gt: Optional[Tuple[str, float]] = None
            for i, (pattern, expected) in enumerate(gt_list):
                if pattern in fact.raw or pattern in ctx:
                    matched_idx = i
                    matched_gt = (pattern, expected)
                    break
            if matched_gt is not None:
                results.append(self.check(fact, matched_gt[1]))
                gt_list.pop(matched_idx)
        return results

    # ── 聚合 ──

    def summary(self, results: List[NumberCheckResult]) -> Dict[str, Union[int, float, List]]:
        """汇总一批结果。"""
        total = len(results)
        passed = sum(1 for r in results if r.passed)
        return {
            "total": total,
            "passed": passed,
            "failed": total - passed,
            "pass_rate": passed / total if total > 0 else 1.0,
            "results": [r.to_dict() for r in results],
        }
