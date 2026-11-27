#!/usr/bin/env python3
# workflows/tests/test_fact_checker_scope.py
#
# 被测对象：workflows/agent_runner.py 的 fact_checker 分支
#
# 为什么钉：2026-10-01 真机跑 method_contrast 实测发现，
# verify 步骤（模板注释写的是「数字幻觉兜底」）返回的是
# `fact check passed`，模型据此告诉用户「数字是真实抓到的，
# 指标表本身可信」。
#
# 真相（agents/fact_checker.py:139/142）：check_numbers 和
# check_meta 都以 `context` 为前提，而工作流引擎**从不传 context**，
# 于是这两项从来没跑过。裸构造的 FactChecker 还让 self.known 为空，
# citations 里的 arXiv 引用校验也被整段跳过。
# 实测 checks_run == ['citations', 'urls']，两条正则，一个数字没查。
#
# 「没查」本身不算 bug —— 工作流确实没有数字出处的参照。
# bug 的是**它说通过了**：只报跑过的项而不点名没跑的，
# 等于宣称全部通过，模板注释和模型转述都会跟着说假话。
#
# 运行：python3 -m pytest workflows/tests/test_fact_checker_scope.py -q
"""fact_checker 必须如实报告核查范围。"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from workflows.agent_runner import _FACT_CHECK_SKIP_REASONS  # noqa: E402
from workflows.agent_runner import run_agent  # noqa: E402


def test_未发现问题_不得只回一句_passed():
    """最关键的一条：旧的 'fact check passed' 会让模型宣称全过。"""
    out = run_agent("fact_checker", "BM25 32.4%，BM25F 28.1%。见 [1][2]。", {})
    assert out != "fact check passed"
    assert "fact check:" in out
    # 「未核查」必须点名，否则等于默认全查了
    assert "未核查" in out


def test_点名了具体没跑的项():
    out = run_agent("fact_checker", "一段没有任何引用的普通文字。", {})
    # context 从不传 → numbers / metadata_consistency 必然没跑
    assert "numbers" in out
    assert "metadata_consistency" in out


def test_每项未核查都带自己的原因():
    """不同项的门槛不同，原因不能写成一句通用话。"""
    out = run_agent("fact_checker", "普通文字。", {})
    for key, reason in _FACT_CHECK_SKIP_REASONS.items():
        if key in out:
            # 该项出现时，它自己的原因片段也要在
            assert reason in out, "缺少 %s 的原因：%s" % (key, reason)


def test_有真实问题时仍要报问题():
    out = run_agent("fact_checker", "链接是 http://bad url 坏掉了", {})
    assert "found 1 issues" in out
    # 报问题也不代表全查了 —— 两件事要同时说
    assert "未核查" in out


def test_核查范围里只出现真正跑过的项():
    out = run_agent("fact_checker", "普通文字。", {})
    # 「已核查」这一段不能把没跑的项算进去
    head = out.split("；**未核查**")[0]
    assert "citation_graph" not in head
    assert "hallucination_detection" not in head


def test_未知_claim_不能由未核查项反推():
    """反向防护：如果哪天有人把 numbers 跑上了，未核查清单要跟着变短。"""
    out = run_agent("fact_checker", "普通文字。", {})
    # “已核查 N 项规则（a、b）” 里取括号内的规则名
    scope = out.split("已核查 ")[1].split("）")[0]
    assert "项规则（" in scope
    ran = scope.split("（")[1]
    assert "citations" in ran
    assert "urls" in ran
