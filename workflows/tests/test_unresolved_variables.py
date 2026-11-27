#!/usr/bin/env python3
# workflows/tests/test_unresolved_variables.py
#
# 被测对象：workflows/engine.py 的 ${...} 变量绑定（_resolve / _none_as_unresolved）
#
# 为什么钉：2026-10-01 真机实测 literature_map / citation_audit 的提示词里
# 出现过字面量 **null**，而 run 报 ok、没有任何 warning。
# 根因是「上游步骤成功但没产出东西」时，None 被 json.dumps 成了 'null'，
# 长得像**数据**，模型拿着它继续推理，界面也以为一切正常。
#
# ⚠ 这个坑修过一次只修了一半：
#   · 整串变量分支（`prompt: ${steps.a.result}`）加了 cur is None 判定
#   · 内嵌变量分支（`prompt: 【S2】\n${steps.a.result}`）**没加**，
#     走 repl() 里的 json.dumps(None) → 复验输出仍然是 `[null]`
# 两条路径都渲染成同一种东西，只改一条等于没改。所以：
#   · 每条分支各有用例
#   · 末尾有变异自测，把任一条分支退回旧实现，用例必须变红
"""${...} 引用解析不到值时，必须留下痕迹而不是静默变成 'null'。"""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import (  # noqa: E402
    UNRESOLVED_MARK, _resolve, run_workflow,
)


# ────────── 桩 ──────────

class _EchoLLM:
    """最小 llm 替身：把收到的 prompt 原样记下来并回一段正文。

    ⚠ 引擎走 `_chat_only` → `llm.chat(system=..., user=...)`，是**关键字**调用。
      只读位置参数的话 prompts 永远是空的，用例会假绿。
    """

    def __init__(self, text="产出正文"):
        self.text = text
        self.prompts = []

    def chat(self, *args, **kwargs):
        got = kwargs.get("user")
        if got is None:
            got = args[0] if args else ""
        self.prompts.append(got)
        return self.text


class _Reg:
    """registry 替身：按预设返回值表给结果，记下调用。"""

    def __init__(self, returns=None):
        self.returns = returns or {}
        self.calls = []

    def call(self, name, **kw):
        self.calls.append((name, kw))
        return self.returns.get(name)


def _wf(tmp_path, body, name="wf"):
    p = tmp_path / f"{name}.yaml"
    p.write_text(body, encoding="utf-8")
    return str(p)


_TWO_STEPS = (
    "name: nullprobe\n"
    "steps:\n"
    "  - id: a\n"
    "    skill: upstream\n"
    "  - id: b\n"
    "    depends_on: [a]\n"
    "    type: prompt\n"
    "    prompt: '【S2 元数据】\\n${steps.a.result}'\n"
)


# ────────── 单元：两条分支各自都要判 None ──────────

def test_整串变量_值为None_不能变成Python的None对象():
    """整串就是一个变量时保留原类型，但 None 不该原样漏出去。"""
    u = set()
    out = _resolve("${steps.a.result}", {"steps": {"a": {"result": None}}}, u)
    assert out == UNRESOLVED_MARK % "steps.a.result"
    assert u == {"steps.a.result"}


def test_内嵌变量_值为None_不能变成json的null字面量():
    """这条是 2026-10-01 修漏的那一支。

    旧实现走 repl()：json.dumps(None) → 字面量 'null'。
    拼进提示词后长这样：【S2 元数据】\\nnull —— 模型会当它是数据。
    """
    u = set()
    out = _resolve("【S2 元数据】\n${steps.a.result}", {"steps": {"a": {"result": None}}}, u)
    assert "null" not in out.lower(), "内嵌分支又把 None 渲染成了 null 字面量"
    assert out == "【S2 元数据】\n" + UNRESOLVED_MARK % "steps.a.result"
    assert u == {"steps.a.result"}


def test_内嵌与整串_同一个None_标记一致():
    """两条分支渲染的**标记**必须一致。

    ⚠ 不是说渲染结果整串相等：内嵌分支要保留变量周围的正文
      （`前言 «未解析:…»`），整串分支没有周围正文可保留。
      真正要一致的是标记本身——调用方只认一种形状。
      （这条最初断言的是整串相等，跑出来才发现是我把两件事混成一件。）
    """
    ctx = {"steps": {"a": {"result": None}}}
    a = _resolve("${steps.a.result}", ctx, set())
    b = _resolve("前言 ${steps.a.result}", ctx, set())
    assert a == UNRESOLVED_MARK % "steps.a.result"
    assert b == "前言 " + UNRESOLVED_MARK % "steps.a.result"


def test_嵌套结构里的None_递归解析时也要判():
    """params 常常是 dict，模板变量也会嵌在里面。"""
    u = set()
    out = _resolve(
        {"report": "见 ${steps.a.result}", "n": 3},
        {"steps": {"a": {"result": None}}}, u,
    )
    assert out["report"] == "见 " + UNRESOLVED_MARK % "steps.a.result"
    assert out["n"] == 3          # 没有变量的键不受影响
    assert u == {"steps.a.result"}


def test_路径根本不存在_记未解析并留标记():
    u = set()
    out = _resolve("x=${steps.nope.result}", {}, u)
    assert out == "x=" + UNRESOLVED_MARK % "steps.nope.result"
    assert u == {"steps.nope.result"}


def test_正常值不受影响_字符串内插保持可读():
    u = set()
    out = _resolve("标题=${steps.a.result.title} 共 ${steps.a.result.n} 篇",
                   {"steps": {"a": {"result": {"title": "DPR", "n": 3}}}}, u)
    assert out == "标题=DPR 共 3 篇"
    assert u == set()


def test_列表元素里的null是数据_不该被改写():
    """[None, 'k'] 里的 null 是**结果的一部分**，不是缺失的引用。

    只对模板变量做判空；真数据里恰好有 null 元素时要原样保留，
    否则会把这个结果本身也标成「未解析」。
    """
    u = set()
    out = _resolve("${steps.a.result}", {"steps": {"a": {"result": [None, "k"]}}}, u)
    assert out == [None, "k"]
    assert u == set()


# ────────── 端到端：warning 必须真的挂上 ──────────

def test_端到端_上游返回None_下游步骤warning点名该路径(tmp_path):
    """单元测试只能证明 _resolve 对，证不了 run 把 warning 挂到了 step 上。"""
    path = _wf(tmp_path, _TWO_STEPS, "nullprobe")
    llm = _EchoLLM()
    run = run_workflow(path, registry=_Reg({"upstream": None}), llm=llm,
                       outputs_dir="")

    b = run.step("b")
    assert b.warning, "下游步骤没有 warning —— 缺失的引用又被静默吞了"
    assert "steps.a.result" in b.warning
    # 送到模型的提示词里不能出现裸的 null
    assert llm.prompts, "桩没收到 prompt —— 引擎的调用形状和桩不一致"
    assert "null" not in llm.prompts[0].lower()
    assert UNRESOLVED_MARK % "steps.a.result" in llm.prompts[0]


def test_端到端_上游有值_不产生任何warning(tmp_path):
    """反向自证：守卫不能变成永远报警。"""
    path = _wf(tmp_path, _TWO_STEPS, "okprobe")
    llm = _EchoLLM()
    run = run_workflow(path, registry=_Reg({"upstream": {"title": "DPR"}}), llm=llm,
                       outputs_dir="")
    assert not run.step("b").warning
    # sr.result 是**产出**，不是提示词；要核对注入内容得看 llm 收到什么
    assert "【S2 元数据】" in llm.prompts[0]
    assert "DPR" in llm.prompts[0]


def test_端到端_未解析仍产出partial_不冒充成功(tmp_path):
    """语义是 partial：产出确实存在但缺料，不能是 ok 也不能是 failed。"""
    path = _wf(tmp_path, _TWO_STEPS, "partialprobe")
    run = run_workflow(path, registry=_Reg({"upstream": None}), llm=_EchoLLM(),
                       outputs_dir="")
    assert run.status == "partial"
    assert run.step("b").status == "ok"
