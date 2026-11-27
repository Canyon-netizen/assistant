#!/usr/bin/env python3
# tests/app/test_wf_context_brief.py
#
# 被测对象：app/backend/chat.py 的 _workflow_steps_brief / _truncate_middle
#
# 为什么钉：2026-10-01 真机跑 literature_map（5 步）实测发现
# `workflow_result` 报「5/5 ok」，但模型拿到上下文后：
#   - 编出了 cluster / synthesize 两个**根本不存在**的步骤名
#   - 声称「我没有跑过该工作流」
#   - 请用户「把后续步骤的输出贴给我」
#
# 根因是 WORKFLOW_CONTEXT_CHARS=4000 的尾部硬截断：
# 第一步检索结果一家吃光预算，后 4 步一个字都进不去，
# 而给模型的上下文里**没有步骤清单**，模型无从知道到底跑了几步。
#
# 这组用例锁三件事：
#   1. 步骤清单永远在最前面，且写明「清单之外不存在其他步骤」
#   2. 预算是按步骤均分的，后面的步骤不会被前面的饿死
#   3. 截断掐中间，头尾都留
"""工作流结果注入上下文的保真性测试。"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.chat import _truncate_middle, _workflow_steps_brief  # noqa: E402
from app.backend.chat import WORKFLOW_CONTEXT_CHARS  # noqa: E402


class _Step:
    """最小 step 替身：只提供 _workflow_steps_brief 真正读的那几个属性。"""

    def __init__(self, id, status="ok", result=None, error="", warning="",
                 output_path=""):
        self.id = id
        self.status = status
        self.result = result
        self.error = error
        # 与 StepRun 字段对齐：原始替身没有这两个，
        # _workflow_steps_brief 对它们用 getattr 带默认值读，所以旧用例不受影响。
        self.warning = warning
        self.output_path = output_path


class _Run:
    def __init__(self, steps):
        self.steps = steps
        self.status = "ok"


# ────────── 步骤清单 ──────────

def test_步骤清单_列出每一步真实状态():
    run = _Run([
        _Step("search", result={"n": 3}),
        _Step("merge", result="merged"),
        _Step("notify", status="skipped", error="没有可用平台"),
    ])
    brief = _workflow_steps_brief(run)
    assert "search：已成功" in brief
    assert "merge：已成功" in brief
    assert "notify：**skipped**" in brief
    assert "没有可用平台" in brief


def test_清单必须声明之外没有别的步骤():
    """这是治幻觉的那一句：模型没见过清单就只能靠编。"""
    run = _Run([_Step("outline", result="结论")])
    brief = _workflow_steps_brief(run)
    assert "清单之外不存在其他步骤" in brief
    assert "绝不要臆造步骤名" in brief


def test_清单里不出现编造的步骤名():
    """cluster / synthesize 是 2026-10-01 实测中模型凭空造出来的。"""
    run = _Run([_Step("search_classic", result="x"),
                _Step("outline", result="y")])
    brief = _workflow_steps_brief(run)
    for ghost in ("cluster", "synthesize"):
        assert ghost not in brief, f"步骤清单里不该出现 {ghost}"


def test_没有任何步骤时也要给模型一个交代():
    brief = _workflow_steps_brief(_Run([]))
    assert "没有记录到任何步骤" in brief
    assert "清单之外不存在其他步骤" in brief


# ────────── 预算均分：后面的步骤不能被饿死 ──────────

def test_预算均分_后面的步骤不被前面的饿死():
    """这是本次修复的核心：原来第一步就吃光 4000 字。"""
    steps = [_Step("s1", result="A" * 20000),
             _Step("s2", result="B" * 20000),
             _Step("s3", result="C" * 20000),
             _Step("s4", result="D" * 20000),
             _Step("s5", result="最后一步的综合结论：研究脉络综述骨架")]
    brief = _workflow_steps_brief(_Run(steps))
    assert "最后一步的综合结论" in brief, "最后一步被前面的饿死"
    assert "[s5 完成]" in brief


def test_总长受预算约束():
    steps = [_Step("s%d" % i, result="X" * 30000) for i in range(1, 7)]
    brief = _workflow_steps_brief(_Run(steps))
    # 允许少量缓冲，但不能是数量级超标
    assert len(brief) <= WORKFLOW_CONTEXT_CHARS * 1.15, \
        "简报 %d 字，严重超预算 %d" % (len(brief), WORKFLOW_CONTEXT_CHARS)


def test_超预算时优先保住步骤清单():
    """步骤太多时清单本身就可能撑爆预算，砍内容也不能砍清单。"""
    steps = [_Step("step_%02d" % i, result="Y" * 5000) for i in range(40)]
    brief = _workflow_steps_brief(_Run(steps))
    assert "【本次工作流实际执行的步骤】" in brief, "清单被砍掉了"
    assert "step_39" in brief, "清单不完整"


# ────────── 「成功但没产出」必须显式说出来 ──────────

@pytest.mark.parametrize("empty", [None, {}, [], "", "null"])
def test_成功但没内容_不能和跑出了东西长得一样(empty):
    brief = _workflow_steps_brief(_Run([_Step("outline", result=empty)]))
    assert "没有产出内容" in brief, \
        "空结果被当成正常产出上报，模型会照着编（实测踩过）"


def test_有内容时不该出现_没有产出内容():
    brief = _workflow_steps_brief(_Run([_Step("outline", result="有结论")]))
    assert "没有产出内容" not in brief


# ────────── 失败步骤要能说清为什么 ──────────

def test_失败步骤_带错误信息且不给内容():
    run = _Run([_Step("synthesis", status="failed", result=None,
                       error="LLM 超时")])
    brief = _workflow_steps_brief(run)
    assert "[synthesis failed] LLM 超时" in brief


def test_失败但没有错误信息时_也要有交代():
    run = _Run([_Step("synthesis", status="failed", result=None, error="")])
    brief = _workflow_steps_brief(run)
    assert "（无错误信息）" in brief


# ────────── 截断策略 ──────────

def test_掐中间_头尾都留():
    text = "HEAD_MARKER" + ("x" * 500) + "TAIL_MARKER"
    out = _truncate_middle(text, 100)
    assert "HEAD_MARKER" in out, "开头是「检索到哪几篇」，最不该丢"
    assert "TAIL_MARKER" in out, "结尾是「综合结论」，丢了模型只能自己编"
    assert "省略" in out
    assert len(out) <= 120


def test_不超长时原样返回():
    text = "短文本"
    assert _truncate_middle(text, 4000) == text


@pytest.mark.parametrize("limit", [0, -1])
def test_非正预算时原样返回(limit):
    """limit<=0 不该吞掉内容 —— 那会让结果凭空消失。"""
    assert _truncate_middle("内容", limit) == "内容"


# ─── 成功但有问题（partial）不能被读成「干脆的成功」 ───
#
# 为什么另立一组：2026-10-01 真机跑 citation_audit 实测，
# rule_check 返回 {"valid": false, "verdict": "not_checked", "checks_run": []}
# （S2 全程 429，一项都没查），但 engine 记的是 status=ok。
# 清单只看 status，因此写着「rule_check：已成功」——
# 模型只是因为偶然从 result JSON 里看出了 not_checked 才得出正确结论。
# 一旦结果被中间截断，模型就会把「一项都没查」转述成「已通过」。


def test_成功但有warning_清单里必须看得见():
    run = _Run(steps=[
        _Step("rule_check", status="ok",
              result={"valid": False, "verdict": "not_checked", "checks_run": []},
              warning="步骤自报 status='no_comparable_tables'：没有可比的表"),
    ])
    out = _workflow_steps_brief(run)
    assert "但有问题" in out
    assert "no_comparable_tables" in out
    # 清单那一行本身就必须带 warning，不是只靠产出段提醒
    assert re.search(r"rule_check：已成功，\*\*但有问题：[^\n]*no_comparable_tables",
                     out)


def test_成功但有warning_产出段也要提醒():
    run = _Run(steps=[
        _Step("outline", status="ok", result="一大段文字",
              warning="被 max_tokens=2048 截断，内容不完整"),
    ])
    out = _workflow_steps_brief(run)
    # 清单里有一份，产出段里也要有（产出段可能被 per_step 截断）
    assert out.count("但有问题") >= 2
    assert "max_tokens" in out


def test_步骤没有warning_不能多出_warning_字样():
    run = _Run(steps=[_Step("search", status="ok", result="[论文]")])
    out = _workflow_steps_brief(run)
    assert "但有问题" not in out


def test_旧替身没有warning属性_不得报错():
    """"兼容旧代码"的防护：没有 warning 属性的对象不应该爆。"""
    class _OldStep:
        id = "search"
        status = "ok"
        result = "[论文]"
        error = ""

    run = _Run(steps=[_OldStep()])
    out = _workflow_steps_brief(run)
    assert "search：已成功" in out


def test_warning过长_被截断到可读长度():
    run = _Run(steps=[
        _Step("x", status="ok", result="ok", warning="轠" * 5000),
    ])
    out = _workflow_steps_brief(run)
    assert len(out) <= WORKFLOW_CONTEXT_CHARS
    assert "但有问题" in out
