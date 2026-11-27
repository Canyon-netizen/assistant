#!/usr/bin/env python3
# workflows/tests/test_run_halt_visible.py
#
# 被测对象：workflows/engine.py 失败中断后的**运行记录**（run_workflow 主循环）
#
# 为什么钉：2026-10-01 实测 —— 模板四步（a 失败 → b 依赖 a → c 依赖 b →
# d 完全独立），a 失败之后：
#
#     run.status = failed
#     a  failed     error='RuntimeError: 这一步真的炸了'
#     b  pending    error=''  warning=''
#     c  pending    error=''  warning=''
#     d  pending    error=''  warning=''     ← d 不依赖 a，本可以跑
#
# 三个问题叠在一起：
#   ① `pending` 是**预登记**时就写好的初始值，带走的时候什么都没留下。
#      模型读到这份运行记录分不清「还没轮到」和「永远不会轮到」。
#   ② 连**独立步骤** d 也停在 pending —— 它本来完全有资格跑。
#   ③ 主循环里那个 `blocked` 分支是**死代码**：依赖失败会在同一次迭代
#      末尾 break，下一轮永远进不去。分支里写的处理逻辑从未执行过。
#
# 修法：失败后**不再执行**任何步骤（执行语义一个字没改），
# 但循环走到底，让每一步都有说得清的终态 + 原因。
"""失败中断后，剩余步骤必须有终态和原因。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import run_workflow  # noqa: E402


class _BoomReg:
    def call(self, name, **kw):
        raise RuntimeError("这一步真的炸了")


class _LLM:
    model = "stub"

    def __init__(self, text="产出"):
        self.text = text
        self.prompts = []

    def chat(self, *args, **kwargs):
        self.prompts.append(kwargs.get("user") or (args[0] if args else ""))
        return self.text


def _wf(tmp_path, body, name="halt"):
    p = tmp_path / f"{name}.yaml"
    p.write_text(body, encoding="utf-8")
    return str(p)


_CHAIN = (
    "name: halt\nsteps:\n"
    "  - id: a\n    skill: boom\n"
    "  - id: b\n    depends_on: [a]\n    type: prompt\n    prompt: 'b'\n"
    "  - id: c\n    depends_on: [b]\n    type: prompt\n    prompt: 'c'\n"
    "  - id: d\n    type: prompt\n    prompt: 'd 独立步骤'\n"
)


# ────────── 剩余步骤不能停在 pending ──────────

def test_失败后没有任何步骤停在pending(tmp_path):
    """`pending` 是预登记时的初始值，带走时什么都没留下。"""
    run = run_workflow(_wf(tmp_path, _CHAIN), registry=_BoomReg(),
                       llm=_LLM(), outputs_dir="")
    stuck = [s.id for s in run.steps if s.status == "pending"]
    assert not stuck, "这些步骤永远停在 pending：%s" % stuck


def test_剩余步骤要说清是谁让run停的(tmp_path):
    run = run_workflow(_wf(tmp_path, _CHAIN), registry=_BoomReg(),
                       llm=_LLM(), outputs_dir="")
    for sid in ("b", "c", "d"):
        sr = run.step(sid)
        assert sr.status == "skipped", "%s 状态是 %s" % (sid, sr.status)
        assert "a" in sr.error, "%s 没说清是哪个步骤让 run 停的：%r" % (sid, sr.error)


def test_独立步骤也要有解释(tmp_path):
    """d 不依赖 a，它本来完全有资格跑。

    但 run 已经因为 a 失败而中止了 —— 这一点必须写出来，
    不能让它看起来像「引擎漏掉了它」。
    """
    run = run_workflow(_wf(tmp_path, _CHAIN), registry=_BoomReg(),
                       llm=_LLM(), outputs_dir="")
    assert run.step("d").status == "skipped"
    assert run.step("d").error


# ────────── 执行语义一个字没改 ──────────

def test_失败后不执行任何后续步骤(tmp_path):
    """这是本用例**真正要守**的东西：halt 之后一步都不该跑。

    如果哪天有人把「继续跑独立步骤」当优化做进来，
    产出可能用到上游失败后的半成品数据 —— 那比信息缺失更危险。
    """
    llm = _LLM()
    run = run_workflow(_wf(tmp_path, _CHAIN), registry=_BoomReg(),
                       llm=llm, outputs_dir="")
    assert llm.prompts == [], "halt 之后还调了 LLM：%d 次" % len(llm.prompts)


def test_run状态仍是failed(tmp_path):
    run = run_workflow(_wf(tmp_path, _CHAIN), registry=_BoomReg(),
                       llm=_LLM(), outputs_dir="")
    assert run.status == "failed"
    assert run.step("a").status == "failed"
    assert "炸了" in run.step("a").error


# ────────── 反向：不能把正常路径误伤 ──────────

def test_全部成功时没有步骤被标skipped(tmp_path):
    wf = _wf(tmp_path,
             "name: ok\nsteps:\n"
             "  - id: x\n    type: prompt\n    prompt: 'x'\n"
             "  - id: y\n    depends_on: [x]\n    type: prompt\n    prompt: 'y'\n",
             name="okcase")
    run = run_workflow(wf, llm=_LLM(), outputs_dir="")
    assert run.status == "ok"
    assert [(s.id, s.status, s.error) for s in run.steps] == [
        ("x", "ok", ""), ("y", "ok", "")]


def test_on_error_skip的步骤仍然是skipped_且原因不同(tmp_path):
    """两种 skipped 必须能区分：策略跳过 vs run 已被迫停止。"""
    wf = _wf(tmp_path,
             "name: policy\nsteps:\n"
             "  - id: a\n    skill: boom\n    on_error: skip\n"
             "  - id: b\n    skill: fine\n",
             name="policy")
    class Reg:
        def call(self, name, **kw):
            if name == "boom":
                raise RuntimeError("炸了")
            return {"ok": True}
    run = run_workflow(wf, registry=Reg(), llm=_LLM(), outputs_dir="")
    a = run.step("a")
    assert a.status == "skipped"
    assert "失败后已停止" not in a.error, "策略跳过被误标成 run 停止：%r" % a.error
    # b 能跑：on_error: skip 让 a 不再是 failed
    assert run.step("b").status == "ok"
