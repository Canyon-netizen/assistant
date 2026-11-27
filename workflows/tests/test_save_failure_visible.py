#!/usr/bin/env python3
# workflows/tests/test_save_failure_visible.py
#
# 被测对象：workflows/engine.py 的产出落盘失败路径
#        （_save_step_output / _save_failure_warning / run_workflow 的落盘分支）
#
# 为什么钉：prompt 步骤的产出是研究者**真正要的交付物**
# （综述骨架 / 四维拆解 / 方法对比），不是聊天里的一句回复。
# 2026-10-01 实测缺陷：只读目录 + 一个正常跑完的 prompt 步骤 →
#   run.status=ok / step.status=ok / warning='' / output_path=''
# 产出在内存里好好的，界面全绿，而用户**永远拿不到这个文件**。
#
# 根因两层：
#   ① `_save_step_output` 的 `except Exception: return ""` 把失败原因整个丢掉
#   ② 调用方只有 `if path: sr.output_path = path`，失败时什么都不记
#      （docstring 明写「由调用方记 warning」，调用方从来没记）
#
# 「写盘失败不能让整条工作流失败」这条原则**不变** ——
# 产出没存下来是遗憾，但工作流本身可能已经跑出了宝贵结果。
# 所以 run 仍然可以成功，只是**必须**把这件事说出来。
"""产出没写出来时，必须说清没写到哪、为什么、以及正文还在。"""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import (  # noqa: E402
    _save_step_output, _save_failure_warning, run_workflow,
)


class _LLM:
    model = "stub"

    def __init__(self, text="这是综述骨架正文"):
        self.text = text
        self.prompts = []

    def chat(self, *args, **kwargs):
        # 引擎走 _chat_only → llm.chat(system=..., user=...)，是关键字调用
        self.prompts.append(kwargs.get("user") or (args[0] if args else ""))
        return self.text


def _wf(tmp_path, name="p5"):
    p = tmp_path / f"{name}.yaml"
    p.write_text("name: %s\nsteps:\n  - id: draft\n    type: prompt\n"
                 "    prompt: '写点什么'\n" % name, encoding="utf-8")
    return str(p)


@pytest.fixture
def readonly_dir(tmp_path, monkeypatch):
    """一个真的写不进去的目录。

    macOS/Linux 上 0o500 = r-x：可读可进，不可写。

    ⚠ 2026-10-03：位置搬进**产出基准目录内**。
    `outputs_dir` 已收敛到 `data_root()/workflow_runs`（原来接受任意路径，
    那是任意写路径的口子），而「界面上查看产出」那个端点只读那儿。
    原来这个 fixture 放在 `tmp_path/"ro"`，那个 override 早就被拒了 ⇒
    落盘**根本没失败** ⇒ 这三条「落盘失败必须挂 warning」的判据
    悄悄变成了「落盘成功时有没有 warning」，测不到它们声称要守的东西。
    """
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    from core.paths import data_path
    root = Path(data_path("workflow_runs"))
    root.mkdir(parents=True, exist_ok=True)
    d = root / "ro"
    d.mkdir()
    os.chmod(d, 0o500)
    try:
        yield d
    finally:
        os.chmod(d, 0o700)


# ────────── 单函数：返回形状 ──────────

def test_成功时返回路径且原因为空(tmp_path):
    p, err = _save_step_output("lit", "outline", "① 正文", {}, tmp_path)
    assert err == ""
    assert Path(p).exists() and "① 正文" in Path(p).read_text(encoding="utf-8")


def test_失败时返回空路径_但必须带原因(readonly_dir):
    """旧实现是 `return ""`，原因被整个丢掉 —— 调用方无从记 warning。"""
    p, err = _save_step_output("lit", "outline", "x", {}, readonly_dir)
    assert p == ""
    assert err, "失败原因被丢掉了"


def test_失败原因里有目标文件名(readonly_dir):
    """光说「没写出来」不够，用户得知道本来想写到哪。"""
    _p, err = _save_step_output("lit", "outline", "x", {}, readonly_dir)
    assert "outline.md" in err, "原因里没有目标路径：%r" % err


def test_写盘失败不抛异常(readonly_dir):
    """原则不变：写盘失败是遗憾，不能让整条工作流崩掉。"""
    try:
        _save_step_output("lit", "outline", "x", {}, readonly_dir)
    except Exception as e:                       # pragma: no cover
        pytest.fail("写盘失败抛了异常：%s" % e)


def test_目录被文件占住也要给原因(tmp_path):
    """另一种失败形态：路径存在但不是目录。"""
    blocker = tmp_path / "blocked"
    blocker.write_text("I am a file, not a dir", encoding="utf-8")
    p, err = _save_step_output("lit", "outline", "x", {}, blocker)
    assert p == "" and err


# ────────── 端到端：这才是真正要守的地方 ──────────
#
# 单元测试只能证明 _save_step_output 对，证不了 run 把 warning 挂到了 step 上。

def test_端到端_落盘失败_必须挂在step上(tmp_path, readonly_dir):
    llm = _LLM()
    run = run_workflow(_wf(tmp_path), llm=llm, outputs_dir="ro")
    sr = run.step("draft")

    assert sr.warning, "落盘失败却没有 warning —— 用户永远拿不到文件"
    assert "落盘" in sr.warning
    assert sr.output_path == ""
    # 产出本身没丢，正文还在结果里
    assert "综述骨架正文" in sr.result
    assert llm.prompts, "桩没收到 prompt —— 调用形状和桩不一致"


def test_端到端_落盘失败_不能报纯ok(tmp_path, readonly_dir):
    """run 仍可以成功（工作流本身跑出了结果），但至少要落 partial。

    报纯 ok 等于告诉用户「一切正常，文件在那儿」—— 而它不在。
    """
    run = run_workflow(_wf(tmp_path), llm=_LLM(), outputs_dir="ro")
    assert run.status != "ok", "落盘全失败却报 ok：%s" % run.status


def test_端到端_落盘失败_要告诉用户正文还在(tmp_path, readonly_dir):
    """研究者可能想手动把正文存下来。

    只说「没落盘」而不说「正文还在结果里」，他会以为这轮算力白花了。
    """
    run = run_workflow(_wf(tmp_path), llm=_LLM(), outputs_dir="ro")
    w = run.step("draft").warning
    assert "还在" in w and "手动" in w, "warning 没提正文还在：%r" % w


def test_端到端_落盘正常时不报警(tmp_path):
    """反向自证：守卫不能变成永远报警。"""
    run = run_workflow(_wf(tmp_path, "ok"), llm=_LLM(),
                       outputs_dir="out")
    sr = run.step("draft")
    assert not sr.warning
    assert sr.output_path and Path(sr.output_path).exists()
    assert run.status == "ok"


def test_warning文案三件事都齐():
    w = _save_failure_warning("本该写到 /x/y.md —— PermissionError: xxx")
    assert "没写出来" in w or "没写成" in w      # 事实
    assert "/x/y.md" in w                        # 想写到哪
    assert "还在" in w and "手动" in w            # 内容没丢
