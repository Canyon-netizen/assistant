#!/usr/bin/env python3
# tests/skills/test_citation_check_not_checked.py
#
# 被测对象：skills/research/citation_check.py 的输入守卫 + _not_checked
#
# 为什么钉：2026-10-01 真机跑 citation_audit 工作流，truth 步骤
# （semantic_scholar）被限流跳过后，模板把 ${steps.truth.result.title}
# 插成了字符串 "None"，citation_check 收到的是：
#     "标题：None\n摘要：None\n年份：None\n作者：None"
#
# 它返回 valid=True / issues=[] / stats.total=0 —— **核查了 0 个项目、
# 0 个问题**，被下游 report 当成「引用核查通过」。
#
# 「零个问题」和「没问题」是两回事。前者是**没查**，后者才是通过。
# 一个核查工具对着一段没有内容的东西说「通过」，比直接报错糟糕得多：
# 它让整份核查报告凭空多出一个正面结论。
"""核查工具对「没东西可查」绝不能说通过。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research.citation_check import run  # noqa: E402


# ────────── 没东西可查 ──────────

@pytest.mark.parametrize("text", [
    "",
    "   ",
    "\n\n\t",
])
def test_空文本不是通过(text):
    r = run(text=text)
    assert r["valid"] is False, "空文本报通过 = 凭空造一个正面结论"
    assert r["verdict"] == "not_checked"


def test_truth步骤挂掉后的None占位_不能报通过():
    """2026-10-01 真机复现的那一份输入。"""
    r = run(text="标题：None\n摘要：None\n年份：None\n作者：None")
    assert r["valid"] is False
    assert r["verdict"] == "not_checked"
    assert "上游" in (r.get("error") or ""), \
        "原因要指向真正的修法（上游失败），而不是「文本为空」"


@pytest.mark.parametrize("placeholder", ["None", "null", "{}", "[]", "''", '""'])
def test_各种空占位写法都要挡住(placeholder):
    r = run(text="标题：%s\n摘要：%s" % (placeholder, placeholder))
    assert r["valid"] is False
    assert r["verdict"] == "not_checked"


def test_not_checked_形状完整():
    """下游模板和前端都读这几个键，缺一个就变成另一种坏法。"""
    r = run(text="")
    for k in ("valid", "verdict", "checks_run", "issues", "stats", "error"):
        assert k in r, "缺 %s" % k
    assert r["stats"]["total"] == 0
    assert r["issues"] == []


# ────────── 反向钉：有内容就必须真查 ──────────
#
# 修上面的守卫时我差点把 citation_check 整个废掉：第一版顺手加了
# 「stats.total == 0 → not_checked」，而 total 恒等于 len(issues)
# （是**问题数**，不是**检查项数**）—— 于是每一段干净文本都被
# 误判成没核查。判据和事实正好相反，比不判更糟。

def test_有内容的干净文本_仍然是通过():
    """干净文本（有可核查项、且都没问题）必须仍然是「通过」。

    ⚠ 2026-10-01 改：第二行断言原来是 `r.get("verdict") is None`。
    它要守的东西是「真通过不该被标成 not_checked」—— 这条目的现在由
    `verdict == "passed"` 直接表达了，比断言「没有这个键」更准。

    为什么要从「没有键」改成「有正确的值」：`_not_checked` 的 docstring
    早就写明 verdict 有**三个**取值（passed / failed / not_checked），
    还写着「真正的通过由 verdict=passed 表达」—— 但成功路径从来只返回
    `valid=True` + **没有 verdict 键**，文档承诺的两个取值一个都没兑现。
    于是调用方只能靠 `valid` 猜，而那正是「0 项 = 通过」那个 bug 的由来。

    换句话说：原来这条断言钉的正是「文档承诺没兑现」这个状态。
    """
    r = run(text="本文由 Smith et al. (2019) 提出，代码见 https://github.com/foo/bar")
    assert r["valid"] is True, "干净文本被误判成「没核查」= 把守卫做过头了"
    assert r.get("verdict") == "passed", \
        "真通过必须是 verdict=passed，实际 %r" % r.get("verdict")
    assert r.get("items_checked", 0) >= 1, \
        "查了东西就该说清查了几项：%r" % r.get("items_checked")


def test_真有问题的引用_必须报出来():
    r = run(text="见 arxiv:9999.99999 与 https://not-a-url")
    assert r["valid"] is False
    assert r["issues"], "真有问题却没报出来 = 核查器坏了"


def test_total不是检查项数_不要拿它当判据():
    """锁住那个把我坑了的语义：total = 问题数。

    注释里必须写明，否则下一个人还会拿它当「检查了多少项」。
    """
    src = (ROOT / "agents" / "fact_checker.py").read_text(encoding="utf-8")
    assert '"total": len(self.issues)' in src
    i = src.find('"total": len(self.issues)')
    段 = src[max(0, i - 400):i]
    assert "问题数" in 段, "total 的注释必须点明它是问题数不是检查项数"
    assert "issues_found" in src, "需要一个无歧义的别名"
