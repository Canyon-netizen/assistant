#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agents/tests/test_explainer_verdict.py —— 显式 verdict 不得被关键词猜测覆盖。

# 起因：一段**已经算了、已经传了、却被丢掉**的判定

`agents/explainer.py` 的 `_build_step` 里有一段：

    verdict = self._result_verdict(result)     # ← 算出来了
    tmpl = template.get(verdict) or ...        # ← 只用来挑模板
    return ReasonStep(..., confidence=...)     # ← verdict 没写进去

`ReasonStep` 当初**没有 verdict 字段**。于是聚合阶段
（`_aggregate_verdict` / `_generate_summary`）拿不到它，
只能退回 `_step_verdict_key()`，而那个函数是**在 reasoning 文本里
找关键词**硬猜的：

    if "矛盾" in r or "不符" in r or "未找到" in r: return "fail"

`FactIssue.message` 不保证含这些词。

# 实测（修复前，父会话亲跑）

    喂进两条，逐条**显式给了 verdict**：
      {type: citation_format, severity: error,   verdict: "fail",      message: "[error] 引用编号 [7] 缺失"}
      {type: url_malformed,  severity: warning, verdict: "uncertain", message: "[warning] URL 格式可能不对"}

    输出却是：
      **判定**: ✅ 通过
      共执行 2 项检查（citation_format×1, url_malformed×1）。 所有检查均通过。

⇒ 一条 `fail` 被渲染成「✅ 通过」。**这是假绿**，而且比「没接线」更坏：
用户看到的是一份格式完整、语气笃定的「所有检查均通过」。

# 修法

`ReasonStep` 增加 `verdict: Optional[str]`，`_build_step` 如实记下来，
`_step_verdict_key` 改成「有权威判定就用它，没有才猜」。

# 本文件守什么

① 显式 `verdict="fail"` ⇒ 整体必须 `fail`（**不许**被关键词猜成 pass）
② `uncertain` 同理（不许被猜成 pass）
③ 关键词兜底**不能被删掉**：不传 verdict 时仍按文本推断
   （这是给既有调用方留的退路，删了就变成「没给就是 pass」）
④ 反向守卫：全 pass 时**不许**被判成 fail
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from agents.explainer import CheckExplainer, ReasonStep  # noqa: E402


def _verdict_line(md: str) -> str:
    m = re.search(r"\*\*判定\*\*:\s*(.+)", md)
    assert m, "输出里没有「判定」行，格式变了：\n%s" % md[:200]
    return m.group(1).strip()


def _summary_line(md: str) -> str:
    return [l.strip() for l in md.splitlines() if "共执行" in l][-1]


# ═════════════ ① 显式 fail 不得被猜成 pass ═════════════

def test_显式fail必须判不通过():
    md = CheckExplainer().explain_simple([
        {"claim": "引用核查", "type": "citation_format", "severity": "error",
         "verdict": "fail", "message": "[error] 引用编号 [7] 缺失",
         "evidence": ["位置: line 3"]},
        {"claim": "引用核查", "type": "url_malformed", "severity": "warning",
         "verdict": "uncertain", "message": "[warning] URL 格式可能不对"},
    ])
    v = _verdict_line(md)
    assert "通过" not in v or "不通过" in v, \
        "整体判定=%r —— 一条 error 级 fail 被判成通过了" % v
    assert "所有检查均通过" not in _summary_line(md), \
        "总结行说「所有检查均通过」，而其中一条是 fail：\n%s" % _summary_line(md)


def test_只有一条fail时也必须判不通过():
    """单条 —— 聚合最容易在这里走「全过」分支。"""
    md = CheckExplainer().explain_simple([
        {"claim": "c", "type": "number_inconsistency", "severity": "error",
         "verdict": "fail", "message": "数字前后不一致"},
    ])
    assert "不通过" in _verdict_line(md), \
        "单条 fail 判成了 %r" % _verdict_line(md)


# ═════════════ ② uncertain 不得被猜成 pass ═════════════

def test_显式uncertain必须判不确定():
    md = CheckExplainer().explain_simple([
        {"claim": "c", "type": "url_malformed", "severity": "warning",
         "verdict": "uncertain", "message": "[warning] URL 格式可疑"},
    ])
    assert "不确定" in _verdict_line(md), \
        "显式 uncertain 判成了 %r" % _verdict_line(md)


# ═════════════ ③ 关键词那条路对正常调用方已不可达 ═════════════

def test_调用方没给判定时如实报不确定而不是去猜():
    """⚠ 这一条与「关键词兜底仍然有效」是**相反**的期望，别搞混。

    修复前我以为「不传 verdict → 关键词兜底生效」。实测不是：
    `_result_verdict` 认不到任何东西时返回的是 `uncertain`（它文档化的
    默认值），而它**永不返回 None** ⇒ 关键词那条分支对 `explain()` 建的
    step 根本到不了。

    ⇒ 「不知道」就如实说不知道。这是本模块该有的诚实答案；
      拿文本关键词猜一个更像样的结论，正是这次假绿的成因。
    """
    md = CheckExplainer().explain_simple([
        {"claim": "c", "type": "t", "message": "这里存在矛盾，需要人工复核"},
    ])
    assert "不确定" in _verdict_line(md), \
        "调用方没给判定时判成了 %r —— 那说明它拿文本关键词去猜了结论" % _verdict_line(md)


def test_手工构造ReasonStep时关键词兜底仍在():
    """关键词分支不是死代码：手工构造 `ReasonStep(verdict=None)` 时它仍生效。

    少了这一条，一个「把整个关键词分支删掉」的改法也能让上一条变绿 ——
    而那会改变现存 20 条测试里手工构造 step 的行为。
    """
    from agents.explainer import CheckExplanation, Verdict  # noqa: F401
    ex = CheckExplainer()
    step = ReasonStep(step=1, reasoning="这里存在矛盾", rule_applied="t")
    assert step.verdict is None, "前提变了：默认值不再是 None"
    assert ex._step_verdict_key(step) == "fail", \
        "手工构造的 step 不再走关键词兜底了：%r" % ex._step_verdict_key(step)


def test_ReasonStep默认verdict是None而不是pass():
    s = ReasonStep(step=1, reasoning="随便什么")
    assert s.verdict is None, \
        "默认值是 %r —— 那意味着「没给判定」会被当成通过" % (s.verdict,)


# ═════════════ ④ 反向：全 pass 不许被判 fail ═════════════

def test_全pass时判通过():
    md = CheckExplainer().explain_simple([
        {"claim": "c", "type": "t", "verdict": "pass", "message": "没有发现问题"},
        {"claim": "c", "type": "t2", "verdict": "pass", "message": "格式规范"},
    ])
    assert "通过" in _verdict_line(md) and "不通过" not in _verdict_line(md), \
        "两条都 pass 却判成 %r" % _verdict_line(md)
    assert "所有检查均通过" in _summary_line(md), \
        "总结行不是「所有检查均通过」：%r" % _summary_line(md)
