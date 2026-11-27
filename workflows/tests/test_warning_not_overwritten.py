#!/usr/bin/env python3
# workflows/tests/test_warning_not_overwritten.py
#
# 被测对象：workflows/engine.py 的两处
#        ① skill 步判 partial 时用 `sr.warning =` 覆盖掉别的信号
#        ② prompt 步模型一个字都没吐时仍记 ok
#
# 两条都是同一族的病：**同一步骤上的多个独立信号只留得下一个**，
# 于是「没干成」被说成了「干成了但有点小问题」。
"""同一步骤的多个独立信号，一个都不能被另一个覆盖掉。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import run_workflow  # noqa: E402


class _Reg:
    """返回一个「有产出但带错误信号」的结果 → 引擎判 partial。"""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def call(self, name, **kw):
        self.calls.append((name, kw))
        return self.result


class _LLM:
    def __init__(self, text):
        self.text = text

    def chat(self, *a, **k):
        return self.text


def _wf(tmp_path, body, name="w"):
    p = tmp_path / f"{name}.yaml"
    p.write_text(body, encoding="utf-8")
    return str(p)


# ────────── ① 模板变量未解析不能被 partial 覆盖 ──────────

_PARTIAL_SKILL = (
    "name: p6\nsteps:\n"
    "  - id: a\n    skill: upstream\n"
    "  - id: b\n    depends_on: [a]\n    skill: downstream\n"
    "    params:\n      q: '${steps.a.missing_key}'\n"
)


def test_两个信号都必须留下(tmp_path):
    """旧代码 `sr.warning = message` 把「变量未解析」整条冲掉了。

    实测：skill 步 params 引用了上游不存在的键（信号①），
    返回值又判 partial（信号②）——最后只剩②，
    「你传的参数引用了一个不存在的字段」**彻底消失**。
    """
    reg = _Reg({"papers": [{"title": "DPR"}],
                "error": "部分来源限流，只拿到 1/5"})
    run = run_workflow(_wf(tmp_path, _PARTIAL_SKILL), registry=reg,
                       outputs_dir="")
    w = run.step("b").warning or ""
    assert "未解析" in w, "信号①（模板变量未解析）被覆盖了：%r" % w
    assert "限流" in w, "信号②（partial 原因）丢了：%r" % w


def test_两个信号都在时步骤仍是ok(tmp_path):
    """追加 warning 不该改变状态判定 —— 产出确实存在。"""
    reg = _Reg({"papers": [{"title": "DPR"}], "error": "部分来源限流"})
    run = run_workflow(_wf(tmp_path, _PARTIAL_SKILL), registry=reg,
                       outputs_dir="")
    assert run.step("b").status == "ok"
    assert run.status == "partial"


def test_只有一个信号时不要凭空多出别的(tmp_path):
    """反向自证：没有未解析时，warning 就只有 partial 那一条。"""
    body = ("name: p6b\nsteps:\n"
            "  - id: b\n    skill: downstream\n    params:\n      q: '正常'\n")
    reg = _Reg({"papers": [{"title": "DPR"}], "error": "部分来源限流"})
    run = run_workflow(_wf(tmp_path, body), registry=reg, outputs_dir="")
    w = run.step("b").warning or ""
    assert "限流" in w and "未解析" not in w, "凭空多出了信号：%r" % w


# ────────── ② 模型没吐任何东西不许记 ok ──────────

_EMPTY_PROMPT = "name: p7\nsteps:\n  - id: d\n    type: prompt\n    prompt: '写综述骨架'\n"


@pytest.mark.parametrize("text", ["", "   \n\t  ", None])
def test_空产出必须判失败(tmp_path, text):
    """空串 / 纯空白 / None 三种以前全记 ok，run 也报 ok，warning 为空。

    真正的危害在下游：`${steps.x.result}` 拿到的是**空字符串且零提示**，
    下一个步骤拿着「什么都没有」继续生成。
    """
    run = run_workflow(_wf(tmp_path, _EMPTY_PROMPT), llm=_LLM(text),
                       outputs_dir=str(tmp_path / "out"))
    s = run.step("d")
    assert s.status == "failed", "空产出却判成了 %s" % s.status
    assert run.status == "failed"
    assert "没有返回任何内容" in (s.error or ""), "没说清：%r" % s.error
    assert s.result is None


def test_空产出不落盘(tmp_path):
    run = run_workflow(_wf(tmp_path, _EMPTY_PROMPT), llm=_LLM(""),
                       outputs_dir=str(tmp_path / "out"))
    assert not list((tmp_path / "out").rglob("*.md")), "落了一个空 .md"


def test_被截断到零字时保留更具体的信息(tmp_path):
    """`chat_full` 返回 truncated 却没给 text —— 是真实场景：
    提示词一上来就撞满 max_tokens，一个字都没吐出来。

    这时候更具体的真相是「被 max_tokens 截断」，不能被改写成
    「模型没有返回任何内容」—— 那会丢掉更有用的信息。
    """
    class _NoText:
        def chat_full(self, system=None, user=None):
            return {"truncated": True, "output_tokens": 2048, "max_tokens": 2048}

    run = run_workflow(_wf(tmp_path, _EMPTY_PROMPT), llm=_NoText(),
                       outputs_dir=str(tmp_path / "out"))
    s = run.step("d")
    assert s.status == "ok", "截断场景被误判成 failed：%s / %s" % (s.status, s.error)
    assert "被 max_tokens 截断" in (s.warning or ""), "截断信号丢了：%r" % s.warning


def test_正常产出不受影响(tmp_path):
    out = tmp_path / "out"
    run = run_workflow(_wf(tmp_path, _EMPTY_PROMPT), llm=_LLM("这是综述骨架正文"),
                       outputs_dir=str(out))
    s = run.step("d")
    assert s.status == "ok" and run.status == "ok"
    assert not s.warning
    assert s.output_path and Path(s.output_path).exists()


def test_on_error_skip时空产出降级成skipped(tmp_path):
    """6 个真实模板的 prompt 步骤都写了 on_error: skip，
    它们的降级路径要仍然成立。"""
    body = ("name: p7b\nsteps:\n"
            "  - id: d\n    type: prompt\n    on_error: skip\n"
            "    prompt: '写综述骨架'\n")
    run = run_workflow(_wf(tmp_path, body), llm=_LLM(""), outputs_dir=str(tmp_path / "o"))
    assert run.step("d").status == "skipped"
    assert run.status == "partial", "run 不该整体失败：%s" % run.status
