#!/usr/bin/env python3
# workflows/tests/test_prompt_truncation.py
#
# 被测对象：workflows/engine.py 的 prompt 分支对 **max_tokens 截断** 的处理
#        （_llm_prompt / _truncation_warning / _truncation_notice / _append_warning）
#
# 为什么钉：2026-10-01 真机实测的假绿灯。6 个工作流模板里有 3 个的 prompt
# 步骤产出被 max_tokens 硬截断（literature_map.outline 结尾停在
# "...RICE 与 Sachan et al. 显示 L"、method_contrast.contrast 结尾停在
# "5. **定义型 /"），可 run.status=ok、无 warning、残篇已经落盘成 .md，
# 模型还在最终回复里说"已成功"并给出 .md 路径。
#
# 断链的位置在第 2 环：skills/router.py 的 AnthropicClient.chat_full 明明算出了
#     r["truncated"] = (stop_reason == "max_tokens")
# 而 chat() 直接 `return self.chat_full(...)["text"]` 把它扔了，
# engine 的 prompt 分支调的正是 chat()。
"""prompt 步骤：产出被 max_tokens 截断时的告警、落盘说明与向后兼容。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import (  # noqa: E402
    _save_step_output, run_workflow,
)

TRUNC_TAIL = "5. **定义型 /"   # 实测的截断位置：砍在半个词上


# ────────── 假 LLM ──────────

class _FullLLM:
    """带 chat_full 的 llm：模拟 skills/router.py 的 AnthropicClient 形状。"""

    def __init__(self, text="完整产出", truncated=False,
                 output_tokens=512, max_tokens=4096):
        self.text = text
        self.truncated = truncated
        self.output_tokens = output_tokens
        self.max_tokens = max_tokens
        self.chat_calls = []
        self.chat_full_calls = []

    def chat_full(self, system=None, user=None, temperature=0.0):
        self.chat_full_calls.append((system, user))
        return {
            "text": self.text,
            "thinking": "",
            "stop_reason": "max_tokens" if self.truncated else "end_turn",
            "truncated": self.truncated,
            "output_tokens": self.output_tokens,
            "max_tokens": self.max_tokens,
        }

    def chat(self, system=None, user=None, temperature=0.0):
        # 真机上的 router 就是这么把 truncated 丢掉的；这里保留同款漏斗，
        # 用来证明引擎已经不再走这条路径。
        self.chat_calls.append((system, user))
        return self.chat_full(system, user)["text"]


class _ChatOnlyLLM:
    """只有 chat() 的 llm：FakeLLM / duck-typed stub / 别的 provider 客户端。"""

    def __init__(self, text="正文"):
        self.text = text
        self.calls = []

    def chat(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.text


def _wf(tmp_path, prompt="写点什么", name="wf"):
    p = tmp_path / f"{name}.yaml"
    p.write_text(
        "name: %s\n"
        "steps:\n"
        "  - id: outline\n"
        "    prompt: '%s'\n" % (name, prompt),
        encoding="utf-8",
    )
    return p


# ────────── 截断：warning + partial ──────────

def test_截断的产出_记下截断事实(tmp_path):
    llm = _FullLLM(text="① 问题定义 " + TRUNC_TAIL, truncated=True,
                   output_tokens=2048, max_tokens=2048)
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    step = run.step("outline")
    assert "被 max_tokens 截断" in step.warning, step.warning
    assert "2048" in step.warning, step.warning


def test_截断不等于失败_是_partial(tmp_path):
    """产出确实存在，只是残缺 → 步骤 ok，run partial（前端别画成全绿）。"""
    llm = _FullLLM(text="① 正文 " + TRUNC_TAIL, truncated=True)
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    assert run.step("outline").status == "ok"
    assert run.status == "partial", run.status


def test_截断信号_优先走_chat_full_而不是_chat(tmp_path):
    """断链的第 2 环就是 chat() 吞掉 truncated —— 引擎不能再走那条路。"""
    llm = _FullLLM(truncated=True)
    run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    assert llm.chat_full_calls, "引擎没走 chat_full，拿不到截断信号"
    assert not llm.chat_calls, "走 chat() 就等于把 truncated 信号扔了"


def test_截断_不污染_sr_result(tmp_path):
    """下游步骤要引用 ${steps.x.result}，告警混进去会流到下一份交付物。"""
    llm = _FullLLM(text="① 正文 " + TRUNC_TAIL, truncated=True)
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    result = run.step("outline").result
    assert result == "① 正文 " + TRUNC_TAIL
    assert "⚠" not in result and "截断" not in result


# ────────── 截断：落盘文件自带说明 ──────────

def test_落盘文件顶部有截断告警行(tmp_path):
    """用户是直接打开 .md 的，界面上的 warning 他看不见。"""
    llm = _FullLLM(text="① 正文 " + TRUNC_TAIL, truncated=True,
                   output_tokens=2048, max_tokens=2048)
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    path = run.step("outline").output_path
    assert path, "截断了却没落盘，等于产出丢了"
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    banner = [ln for ln in lines[:6] if "⚠" in ln]
    assert banner, lines[:8]
    assert "被 max_tokens 截断" in banner[0]
    assert "2048" in banner[0]
    # 告警行要在正文之前
    assert lines.index(banner[0]) < lines.index("① 正文 " + TRUNC_TAIL)


def test_落盘_正文仍然是原文(tmp_path):
    llm = _FullLLM(text="① 正文 " + TRUNC_TAIL, truncated=True)
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    text = Path(run.step("outline").output_path).read_text(encoding="utf-8")
    assert "① 正文 " + TRUNC_TAIL in text


def test_summary_带出_warning_和_output_path(tmp_path):
    """前端是拿 summary() 渲染的，不带出去等于没做。"""
    llm = _FullLLM(truncated=True)
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    step = run.summary()["steps"][0]
    assert "被 max_tokens 截断" in (step["warning"] or "")
    assert step["output_path"]


# ────────── 没截断：一行都不许多 ──────────

def test_没截断_没有告警行_warning为空(tmp_path):
    llm = _FullLLM(text="① 完整正文", truncated=False)
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    step = run.step("outline")
    assert step.warning == "", step.warning
    assert run.status == "ok", run.status
    text = Path(step.output_path).read_text(encoding="utf-8")
    assert "⚠" not in text, text
    assert "截断" not in text


# ────────── 向后兼容：只有 chat() 的 llm ──────────

def test_只有_chat_的_llm_行为不变(tmp_path):
    llm = _ChatOnlyLLM("① 问题定义 ② 主流范式")
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    step = run.step("outline")
    assert step.status == "ok"
    assert step.warning == "", step.warning
    assert run.status == "ok", run.status
    assert step.result == "① 问题定义 ② 主流范式"
    assert step.output_path
    text = Path(step.output_path).read_text(encoding="utf-8")
    assert "① 问题定义 ② 主流范式" in text
    assert "⚠" not in text
    # 关键字优先、位置参数兜底的旧契约保持不变
    assert llm.calls[0][1] == {"system": "你是工作流执行器。", "user": "写点什么"}


def test_只有_chat_且不收关键字_退到位置参数(tmp_path):
    class _PosOnly:
        def __init__(self):
            self.calls = []

        def chat(self, prompt):
            self.calls.append(prompt)
            return "正文"

    llm = _PosOnly()
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    assert run.step("outline").result == "正文"
    assert llm.calls == ["写点什么"]


# ────────── 防御性：chat_full 的各种歪形状 ──────────

def test_chat_full_签名不匹配_回退到_chat(tmp_path):
    """有 chat_full 但不接 system/user 的 stub 不该被当成截断源。"""
    class _OddFull:
        def __init__(self):
            self.used = []

        def chat_full(self):
            self.used.append(1)
            return {"text": "不该被用", "truncated": True}

        def chat(self, *args, **kwargs):
            return "来自 chat()"

    llm = _OddFull()
    run = run_workflow(str(_wf(tmp_path)), llm=llm, outputs_dir=str(tmp_path / "out"))
    assert not llm.used
    assert run.step("outline").result == "来自 chat()"
    assert run.step("outline").warning == ""


def test_chat_full_返回不是_dict_不当成截断(tmp_path):
    class _StrFull:
        def chat_full(self, system=None, user=None):
            return "裸字符串"

    run = run_workflow(str(_wf(tmp_path)), llm=_StrFull(),
                       outputs_dir=str(tmp_path / "out"))
    step = run.step("outline")
    assert step.result == "裸字符串"
    assert step.warning == "", step.warning


def test_chat_full_缺_text_键_不炸(tmp_path):
    """防御性：形状不对时不能让引擎自己崩，也不能编出内容。"""
    class _NoText:
        def chat_full(self, system=None, user=None):
            return {"truncated": True, "output_tokens": 2048, "max_tokens": 2048}

    run = run_workflow(str(_wf(tmp_path)), llm=_NoText(),
                       outputs_dir=str(tmp_path / "out"))
    step = run.step("outline")
    assert step.status == "ok"
    assert step.result == ""
    assert "被 max_tokens 截断" in step.warning
    assert step.output_path == "", "空产出不该落一个空 .md"


def test_chat_full_返回的_text_不是字符串_转成字符串(tmp_path):
    class _WeirdText:
        def chat_full(self, system=None, user=None):
            return {"text": ["①", "正文"], "truncated": False}

    run = run_workflow(str(_wf(tmp_path)), llm=_WeirdText(),
                       outputs_dir=str(tmp_path / "out"))
    assert run.step("outline").result == "['①', '正文']"
    assert run.step("outline").warning == ""


def test_chat_full_内部真_TypeError_不吞掉(tmp_path):
    """盲 except TypeError 会把 provider 的 bug 当成签名不匹配 → 又一个假绿灯。"""
    class _Buggy:
        def chat_full(self, system=None, user=None):
            raise TypeError("provider 内部炸了")

        def chat(self, *args, **kwargs):
            return "chat() 兜底"

    run = run_workflow(str(_wf(tmp_path)), llm=_Buggy(),
                       outputs_dir=str(tmp_path / "out"))
    step = run.step("outline")
    assert step.status == "failed", step.status
    assert "provider 内部炸了" in step.error, step.error
    assert run.status == "failed"


def test_探不出签名_才盲试(tmp_path):
    """签名探不出来（装饰器抹掉 __signature__）时才允许盲试一次。"""
    class _Opaque:
        @property
        def __signature__(self):
            raise ValueError("签名不可见")

        def __call__(self, system=None, user=None):
            return {"text": "① 正文", "truncated": True,
                    "output_tokens": 2048, "max_tokens": 2048}

    class _LLM:
        chat_full = _Opaque()

        def chat(self, *args, **kwargs):
            return "不该走"

    run = run_workflow(str(_wf(tmp_path)), llm=_LLM(),
                       outputs_dir=str(tmp_path / "out"))
    step = run.step("outline")
    assert step.result == "① 正文"
    assert "被 max_tokens 截断" in step.warning


# ────────── 两个信号同时发生：都要看得见 ──────────

def test_未解析变量_与_截断_两条warning都在(tmp_path):
    wf = tmp_path / "both.yaml"
    wf.write_text(
        "name: both\n"
        "steps:\n"
        "  - id: outline\n"
        "    prompt: '总结 ${steps.ghost.result}'\n",
        encoding="utf-8",
    )
    llm = _FullLLM(text="① 正文 " + TRUNC_TAIL, truncated=True)
    run = run_workflow(str(wf), llm=llm, outputs_dir=str(tmp_path / "out"))
    warning = run.step("outline").warning
    assert "模板变量未解析" in warning, warning
    assert "steps.ghost.result" in warning, warning
    assert "被 max_tokens 截断" in warning, warning
    # 「；」只用来分隔信号，不出现在单条文案内部
    assert warning.count("；") == 1, warning


# ────────── 落盘函数本身 ──────────

def test_save_step_output_带_notice(tmp_path):
    p, _err = _save_step_output("lit", "outline", "① 正文", {}, tmp_path,
                                notice="> ⚠ 本产出被 max_tokens=2048 截断，"
                                       "内容不完整")
    text = Path(p).read_text(encoding="utf-8")
    assert text.splitlines()[2] == "> ⚠ 本产出被 max_tokens=2048 截断，内容不完整"
    assert "① 正文" in text


def test_save_step_output_不带_notice_就不加行(tmp_path):
    p, _err = _save_step_output("lit", "outline", "① 正文", {}, tmp_path)
    text = Path(p).read_text(encoding="utf-8")
    assert "⚠" not in text
    assert text.splitlines()[1] == ""      # 头部结构与改动前一致
    assert text.splitlines()[2].startswith("- 生成时间")
