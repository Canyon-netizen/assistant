#!/usr/bin/env python3
# workflows/tests/test_degraded_llm_not_fake_output.py
#
# 被测对象：workflows/engine.py 对「占位 llm」的鸭子类型协议
#        + app/backend/workflows_api.py 的 _DegradableLLM
#
# 为什么钉：2026-10-01 实测（父会话跑的）—— 没配 LLM 时，chat 链路用
# `_DegradableLLM` 顶替（`llm=_llm() or _DegradableLLM("未配置可用的 LLM")`）。
# 它的 chat() 返回一段降级话术**当作模型输出**，于是：
#
#     run.status  = ok          ← 整条 run 全绿
#     step.status = ok          ← 步骤也全绿
#     step.warning = ''         ← 一个字没提示
#     outline.md  = "⚠️ 本步骤没有 LLM 可用，跳过总结。原因：…"   ← 交付物文件
#
# 也就是说：**真正的产出一步都没做，而用户在界面上看到的是一片绿。**
# 更糟的是那段话会被下游 `${steps.x.result}` 当成综述骨架继续加工。
#
# 修法两边都要：
#   ① 替身 `chat()` 返回空串 —— 不伪造正文，杜绝被落盘/被下游当数据；
#   ② 替身设 `degraded = True`，引擎读到就把该步骤判**失败并写明原因**。
#      6 个真实模板的 prompt 步骤都写了 on_error: skip，
#      所以它们优雅降级成 skipped + run 落 partial。
"""没有 LLM 时不许伪造出「看起来像产出的东西」。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import run_workflow  # noqa: E402


class _Stub:
    """没配 LLM 时 chat 链路用的那个替身（真类，从 app 层 import）。"""

    @staticmethod
    def make(reason="未配置可用的 LLM（provider/base_url/api_key）"):
        from app.backend.workflows_api import _DegradableLLM
        return _DegradableLLM(reason)


class _RealLLM:
    """正常 llm：没有 degraded 标记，行为一个字都不能变。"""

    model = "real"

    def __init__(self, text="这是真正的综述骨架"):
        self.text = text
        self.calls = []

    def chat(self, *args, **kwargs):
        self.calls.append(kwargs.get("user") or (args[0] if args else ""))
        return self.text


class _Reg:
    def call(self, name, **kw):
        return {"papers": [{"title": "DPR"}]}


def _wf(tmp_path, on_error, name="deg"):
    p = tmp_path / f"{name}.yaml"
    p.write_text(
        "name: %s\nsteps:\n"
        "  - id: a\n    skill: upstream\n"
        "  - id: outline\n    depends_on: [a]\n    type: prompt\n"
        "    on_error: %s\n"
        "    prompt: '基于 ${steps.a.result} 写综述骨架'\n" % (name, on_error),
        encoding="utf-8")
    return str(p)


# ────────── 替身本身：不再伪造正文 ──────────

def test_替身不返回任何说明文字():
    """非空字符串会被引擎当成模型输出 → 落盘成交付物、传给下游。"""
    assert _Stub.make().chat() == "", "替身还在伪造正文"


def test_替身声明了degraded标记():
    """引擎读这个鸭子类型标记（而不是 isinstance 某个 app 层的类）。"""
    assert _Stub.make().degraded is True
    assert getattr(_RealLLM(), "degraded", False) is False


# ────────── 端到端：run / step 不许全绿 ──────────

def test_没有LLM时步骤不能报ok(tmp_path):
    run = run_workflow(_wf(tmp_path, "skip"), registry=_Reg(),
                       llm=_Stub.make(), outputs_dir=str(tmp_path / "out"))
    s = run.step("outline")
    assert s.status == "skipped", "没 LLM 却判成了 %s" % s.status
    assert run.status != "ok", "整条 run 全绿"


def test_没有LLM时不许落盘假交付物(tmp_path):
    """旧实现把降级话术写进了 outline.md。"""
    out = tmp_path / "out"
    run = run_workflow(_wf(tmp_path, "skip"), registry=_Reg(),
                       llm=_Stub.make(), outputs_dir=str(out))
    assert run.step("outline").result is None
    assert list(out.rglob("*.md")) == [], \
        "落盘了假交付物：%s" % [p.name for p in out.rglob("*.md")]


def test_没有LLM时要说明原因(tmp_path):
    run = run_workflow(_wf(tmp_path, "skip"), registry=_Reg(),
                       llm=_Stub.make("未配置 provider"),
                       outputs_dir=str(tmp_path / "out"))
    msg = run.step("outline").error or run.step("outline").warning
    assert "LLM" in msg and "provider" in msg, "没说清为什么：%r" % msg


def test_on_error_fail时整条run失败(tmp_path):
    run = run_workflow(_wf(tmp_path, "fail"), registry=_Reg(),
                       llm=_Stub.make(), outputs_dir=str(tmp_path / "out"))
    assert run.step("outline").status == "failed"
    assert run.status == "failed"


def test_检索结果那一半仍然保留(tmp_path):
    """降级的初衷是对的：LLM 挂了不该让「检索到 5 篇论文」一起丢。"""
    run = run_workflow(_wf(tmp_path, "skip"), registry=_Reg(),
                       llm=_Stub.make(), outputs_dir=str(tmp_path / "out"))
    assert run.step("a").status == "ok"
    assert run.step("a").result == {"papers": [{"title": "DPR"}]}


# ────────── 反向：真 llm 行为一个字都不能变 ──────────

def test_真llm照常产出并落盘(tmp_path):
    out = tmp_path / "out"
    llm = _RealLLM()
    run = run_workflow(_wf(tmp_path, "fail"), registry=_Reg(), llm=llm,
                       outputs_dir=str(out))
    s = run.step("outline")
    assert s.status == "ok", "真 llm 被误伤了：%s / %s" % (s.status, s.error)
    assert s.result == "这是真正的综述骨架"
    assert run.status == "ok"
    assert s.output_path and Path(s.output_path).exists()
    assert llm.calls, "真 llm 没被调用"


def test_真llm_empty返回不该被当成degraded(tmp_path):
    """模型真的返回空串时，**不该**套用 degraded 的语义 ——
    那是另一回事（模型拒答/空回复），不是「没有 LLM」。"""
    run = run_workflow(_wf(tmp_path, "fail"), registry=_Reg(),
                       llm=_RealLLM(text=""), outputs_dir=str(tmp_path / "out"))
    s = run.step("outline")
    assert "没有可用的 LLM" not in (s.error or ""), \
        "把模型空回复误报成没有 LLM：%r" % s.error
