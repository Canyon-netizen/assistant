#!/usr/bin/env python3
# tests/workflows/test_branching_annotations_real.py
#
# `workflows/branching.py` 的注解必须是真的能求值的。
#
# 起因（2026-10-02）：那个文件 import 了
#   `Any, Awaitable, Callable, Dict, Optional, Union`
# **唯独没有 `List`**，而下面两处真的用到了它：
#   self._branches: List[tuple] = []
#   def evaluate(..., candidate_steps: List[str]) -> Optional[str]:
#
# 它一直没炸**只是因为**文件头有 `from __future__ import annotations` ——
# 那让所有注解都变成不求值的字符串。实测把那行换掉再 exec：
#   File "branching.py", line 128, in <module>
#   NameError: name 'List' is not defined
#
# 也就是说这个模块**只靠 future import 才活着**。任何让它变成真注解的改动
# （去掉 future import 让类型检查器看见真类型、`typing.get_type_hints()`、
# 文档生成工具）都会当场炸。
#
# 为什么要有这条测试：普通功能测试**抓不到**这个 bug
# —— 去掉 `List` 导入后 `workflows/tests` 621 条全绿（实测）。
# 判据必须是「把注解真的求值一遍」，也就是把 future import 摘掉再 exec。
"""branching.py 的注解必须经得起真求值。"""

import ast
import sys
import typing
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

BRANCHING = _ROOT / "workflows" / "branching.py"
_已知的_typing_名字 = {
    "Any", "Awaitable", "Callable", "Dict", "List", "Optional",
    "Tuple", "Union", "Iterable", "Iterator", "Sequence", "Set",
}


def _摘掉_future_并执行():
    """去掉 `from __future__ import annotations` 后执行整个模块。"""
    src = BRANCHING.read_text(encoding="utf-8")
    锚 = "from __future__ import annotations"
    assert 锚 in src, (
        "这个文件已经没有 `from __future__ import annotations` 了 —— "
        "那本条测试的前提变了，请重新评估：注解本来就会被求值，"
        "这类 bug 会在 import 时直接炸，不需要再摘 future。")
    无_future = src.replace(锚, "# (本测试摘掉了 future import)", 1)
    ns = {}
    exec(compile(无_future, str(BRANCHING), "exec"), ns)   # NameError 会在这里抛
    return ns


def test_去掉future_import后模块仍能加载():
    """本文件的核心。NameError 就在这里抛。"""
    ns = _摘掉_future_并执行()
    assert "BranchCondition" in ns
    assert "BranchRouter" in ns
    assert "ConditionalNode" in ns


def test_get_type_hints也能过():
    """文档生成 / 类型检查器走的正是这条路。"""
    ns = _摘掉_future_并执行()
    for 名 in ("BranchCondition", "BranchRouter", "ConditionalNode"):
        cls = ns[名]
        for 属性名 in dir(cls):
            属 = getattr(cls, 属性名)
            if not callable(属) or 属性名.startswith("__"):
                continue
            try:
                typing.get_type_hints(属)
            except NameError as e:
                pytest.fail("%s.%s 的注解求值炸了: %s" % (名, 属性名, e))


def _注解里出现的名字(tree):
    """只收**注解位置**上的 Name。

    ⚠ 第一版用 `n.id[:1].isupper()` 粗筛，把 `BranchCondition` /
    `Exception` / `ValueError` 全当成 typing 名字捞进来了 ——
    判据扫的不是它声称在扫的东西。注解位置是明确的：
    `AnnAssign.annotation` / `arg.annotation` / `FunctionDef.returns`。
    """
    出 = set()

    def 收(节点):
        if 节点 is None:
            return
        for n in ast.walk(节点):
            if isinstance(n, ast.Name):
                出.add(n.id)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                # 字符串注解（`from __future__` 之外的显式写法）
                for 片 in n.value.replace("[", " ").replace("]", " ").split():
                    出.add(片.strip(",'\"()|."))

    for n in ast.walk(tree):
        if isinstance(n, ast.AnnAssign):
            收(n.annotation)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            收(n.returns)
            for a in list(n.args.args) + list(n.args.kwonlyargs) + list(n.args.posonlyargs):
                收(a.annotation)
    return 出


def test_源码里用到的每个typing名字都被import了():
    """结构判据：比逐个试更直接，也顺带覆盖将来新加的注解。"""
    src = BRANCHING.read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module == "typing":
            imported |= {a.name for a in n.names}
    注解里的 = _注解里出现的名字(tree) & _已知的_typing_名字
    缺 = sorted(注解里的 - imported)
    assert not 缺, (
        "注解里用到但没 import: %s —— 之所以没炸只是因为 "
        "`from __future__ import annotations` 让注解不求值" % 缺)


def test_List确实在注解里出现过_否则这条守卫是空转():
    """负控：确认判据本身不是空的。

    如果哪天有人把 `_branches` 那行的注解删了，本文件会变成恒真 ——
    那正是「造不出能区分的输入」的一类。
    """
    tree = ast.parse(BRANCHING.read_text(encoding="utf-8"))
    assert "List" in _注解里出现的名字(tree), \
        "注解里已经没有 List 了 —— 这条守卫测不到东西，请重新评估"



def test_不再import用不到的typing名字():
    """`Awaitable` / `Callable` 原来 import 了但全文没用。"""
    src = BRANCHING.read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module == "typing":
            imported |= {a.name for a in n.names}
    全体 = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    没用 = sorted(imported - 全体)
    assert not 没用, "import 了但没用到: %s" % 没用
