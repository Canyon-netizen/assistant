#!/usr/bin/env python3
# workflows/tests/test_on_error_unimplemented.py
#
# 被测对象：workflows/engine.py 的 on_error 策略处理（主循环 except 分支）
#
# 为什么钉：2026-10-01 实测 `on_error: fallback:<id>` 是个**假成功**：
#
#     策略                 run.status  step a   a.result
#     fallback: rescue     ok          ok       {'fallback': ' rescue'}
#     fallback: ghost      ok          ok       {'fallback': ' ghost'}    ← 目标不存在
#     retry: 3             failed      failed   None                      ← 静默
#
# 三处问题：
#   ① 失败步被报成 **ok**，`result` 塞一个 `{"fallback": <id>}` 的空壳。
#   ② 目标步骤**从没被执行过**；目标存不存在也**从不校验**
#      —— 引擎不调 workflows/schema.py 的那套校验，而「兜底步骤」本来
#      就会按正常顺序跑，于是这个「兜底」纯属装饰。
#   ③ 下游拿到的 `${steps.a.result}` 就是那个空壳，会被当数据接着算。
#
# 而 workflows/schema.py:18 白纸黑字声明了四种策略（fail/skip/retry:N/
# fallback:<step_id>），:88 还校验了 fallback 目标存在。
# **声明 + 校验都做了，执行侧两样都没实现。**
#
# 现在改成响亮失败而不是顺手实现，是因为实现它们是设计决策：
#   · fallback 要决定兜底步骤的参数从哪来、它自己的 depends_on 怎么排、
#     跑完后 `${steps.a.result}` 该指向谁
#   · retry 要决定哪些错误可重试（业务失败重试有意义吗）、退避、多久重发 LLM
# 在没人拍板之前，一个响亮的失败远好过一个假成功。
"""声明了但没实现的 on_error 策略，必须诚实失败而不是报成功。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import run_workflow  # noqa: E402


class _Boom:
    def call(self, name, **kw):
        raise RuntimeError("这一步真的炸了")


class _LLM:
    """模板里有 prompt 步骤（rescue / b），不给 llm 它们会抛
    「prompt 步骤需要 llm」，run 就会因**别的原因** failed ——
    那样断言 run.status 就变成在测桩，不是测 on_error 了。"""
    model = "stub"

    def chat(self, *args, **kwargs):
        return "产出"


def _wf(tmp_path, policy, name="oe"):
    p = tmp_path / f"{name}.yaml"
    # YAML 里带冒号的值必须加引号，否则 scanner 直接报错
    p.write_text(
        "name: %s\nsteps:\n"
        "  - id: a\n    skill: boom\n    on_error: \"%s\"\n"
        "  - id: rescue\n    type: prompt\n    prompt: '兜底内容'\n"
        "  - id: b\n    depends_on: [a]\n    type: prompt\n    prompt: '下游'\n"
        % (name, policy), encoding="utf-8")
    return str(p)


# ────────── fallback：以前报 ok，现在必须 failed ──────────

@pytest.mark.parametrize("policy", [
    "fallback: rescue",     # 目标存在
    "fallback: ghost",      # 目标不存在
    "fallback:ghost",      # 没空格
    "fallback: 不存在的步骤",
])
def test_fallback不许报成功(tmp_path, policy):
    """失败步被标成 ok 是这轮最严重的一条。"""
    run = run_workflow(_wf(tmp_path, policy), registry=_Boom(),
                       llm=None, outputs_dir="")
    a = run.step("a")
    assert a.status == "failed", "on_error=%r 却判成了 %s" % (policy, a.status)
    assert run.status == "failed"


def test_fallback不许留下假的result(tmp_path):
    """下游会拿 ${steps.a.result} 当数据接着算。"""
    run = run_workflow(_wf(tmp_path, "fallback: rescue"), registry=_Boom(),
                       llm=None, outputs_dir="")
    a = run.step("a")
    assert a.result is None, "留了个假 result：%r" % (a.result,)


def test_fallback的错误消息要说明未实现(tmp_path):
    run = run_workflow(_wf(tmp_path, "fallback: rescue"), registry=_Boom(),
                       llm=None, outputs_dir="")
    err = run.step("a").error
    assert "尚未实现" in err, "没说清策略没实现：%r" % err
    assert "真的炸了" in err, "把原始失败原因丢了：%r" % err
    assert "rescue" in err, "没提声明的兜底步骤：%r" % err


def test_兜底步骤不会被当成已执行(tmp_path):
    """「兜底」只是声明，没有任何东西真的跑了它。

    rescue 会按正常顺序跑（它不依赖 a），但那与 fallback 无关。
    """
    run = run_workflow(_wf(tmp_path, "fallback: rescue"), registry=_Boom(),
                       llm=None, outputs_dir="")
    a = run.step("a")
    assert "不会被执行" in a.error


# ────────── retry：以前静默失败，现在要说清没实现 ──────────

@pytest.mark.parametrize("policy", ["retry: 3", "retry:2", "retry:5"])
def test_retry失败时要点名策略没实现(tmp_path, policy):
    """以前它落到 else 分支判 failed —— 结果安全，但模板作者以为重试了。"""
    run = run_workflow(_wf(tmp_path, policy), registry=_Boom(),
                       llm=None, outputs_dir="")
    err = run.step("a").error
    assert "尚未实现" in err, "retry 静默失败了：%r" % err
    assert "重试" in err, "没说清是重试次数的问题：%r" % err


def test_retry的次数不会被当成步骤名(tmp_path):
    """冒号后面对 retry 是次数、对 fallback 是步骤名，混了就会写出鬼话。"""
    run = run_workflow(_wf(tmp_path, "retry: 3"), registry=_Boom(),
                       llm=None, outputs_dir="")
    err = run.step("a").error
    assert "兜底步骤「3」" not in err, "把重试次数当成了步骤名：%r" % err


# ────────── 反向：真正支持的策略一个字都不能动 ──────────

def test_skip仍然跳过并让下游继续(tmp_path):
    run = run_workflow(_wf(tmp_path, "skip"), registry=_Boom(),
                       llm=_LLM(), outputs_dir="")
    a = run.step("a")
    assert a.status == "skipped"
    # a 被跳过但 rescue / b 照常跑完 —— 整条 run 是 partial，不是 failed
    assert run.step("b").status == "ok"
    assert run.status == "partial", "skipped 的 run 不该报 ok，也不该 failed"
    assert "尚未实现" not in a.error


def test_fail仍是普通失败且不添额外说明(tmp_path):
    run = run_workflow(_wf(tmp_path, "fail"), registry=_Boom(),
                       llm=None, outputs_dir="")
    a = run.step("a")
    assert a.status == "failed" and run.status == "failed"
    assert "尚未实现" not in a.error, "给已支持的策略也加了噪音：%r" % a.error
    assert "真的炸了" in a.error


# ────────── 模板契约：schema 声明了，执行侧现在只支持两种 ──────────

def test_schema声明的策略与引擎实际支持的对不上_这件事要说清():
    """这不是用例，是给下一个人的路标。

    workflows/schema.py:18 声明了 fail / skip / retry:N / fallback:<step_id>
    四种，:88 还校验 fallback 目标存在；而引擎只支持前两种。
    补齐后请同步改 schema.py 的注释与本文件。
    """
    src = (ROOT / "workflows" / "schema.py").read_text(encoding="utf-8")
    assert "retry:N" in src and "fallback:" in src, "schema 的声明变了"
    assert "只支持 fail / skip" in (
        ROOT / "workflows" / "engine.py").read_text(encoding="utf-8"), \
        "引擎的支持范围变了，请同步更新本文件与 commit 说明"
