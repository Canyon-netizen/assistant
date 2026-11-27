# -*- coding: utf-8 -*-
"""测试函数名里不许有全角标点 —— 它们**不是合法标识符**。

## 为什么要有这个（2026-10-15 一个会话里踩了 3 次）

项目约定「函数名用中文没问题」，但中文**词**可以进标识符，
**中文标点不行**。这一条连着踩了三次：

    def test_T13_...会打出「观测字段缺失」(tmp_path):
                                ^^^^^^^^ SyntaxError: invalid character '「' (U+300C)

括号也一样（U+FF08 是 Ps 类，不是 XID_Start）：

    def test_J10_...而不是「没跑」(tmp_path, ...):

⚠⚠ **症状其实已经很响**：pytest 收不到用例，直接报
`errors during collection`，一眼就能看出坏了。
⇒ 那这道守卫的价值是**把「SyntaxError at line 792」变成
「这个函数名里有全角标点，改成这样」**，而不是等它响。

⚠⚠⚠ **同族的坑（同一个会话里也踩了）**：非法字符一律进**函数名**，
于是**一个文件名判不出来** —— 报错只说「文件解析失败」，
不说是哪个函数、哪个字符。守卫要能把这两样都点出来。

## 判读纪律

* 只查 `def` 行上的**名字**，不查注释/字符串/文档 ——
  那里出现全角标点是完全正常的（本文件自己就有）；
* ⛔ 只在**解析失败**时才报 —— 能解析出来的函数名按定义都是合法标识符，
  ⚗ 写一条「扫合法文件里有没有 `def test_` 含全角标点」的规则只会恒绿。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

#: 中文/全角里**不是** XID 字符的那些标点。用来在出错行里点名。
FULLWIDTH_PUNCT = "（）「」【】《》、，。：；？！—–·×÷“”‘’"
#: 只扫测试代码：函数名问题只发生在那里
SCAN_ROOT = ROOT / "tests"
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__",
             "dist", "build", ".cache", ".runtime"}


def _iter_test_files():
    for p in sorted(SCAN_ROOT.rglob("*.py")):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        yield p


def _offenders_in_line(line: str) -> list[str]:
    """把一行里那些「不是合法标识符字符」的标点单独点出来。"""
    return sorted({c for c in line if c in FULLWIDTH_PUNCT})


def _check_source(path: Path, src: str) -> str:
    """返回违规说明；没有就返回空串。"""
    try:
        ast.parse(src)
    except SyntaxError as e:
        lines = src.splitlines()
        lineno = e.lineno or 0
        line = lines[lineno - 1] if 0 < lineno <= len(lines) else ""
        bad = _offenders_in_line(line)
        if not bad:
            # 不是标点的错（真语法错）⇒ 不归这条判据说，但要把行号带出去，
            # ⚗ 静默吞掉会让「判据坏了」和「代码坏了」分不清。
            return "" if "invalid character" not in str(e.msg) else (
                "%s:%d 语法错：%s（那一行里没有全角标点，可能是别的问题）\n    %s"
                % (path, lineno, e.msg, line.strip()))
        return ("%s:%d  函数名里有不能进标识符的全角标点 %s\n    %s\n"
                "    ⇒ 去掉它们（中文**词**可以留在函数名里，中文标点不行）："
                "%s"
                % (path, lineno, "".join(bad), line.strip(),
                   line.strip().replace("".join(bad), "")))
    return ""


def test_测试文件里的def名不含全角标点():
    bad = [msg for msg in
           (_check_source(p, p.read_text(encoding="utf-8", errors="replace"))
            for p in _iter_test_files()) if msg]
    assert not bad, (
        "这些测试文件解析不过 —— 症状是 pytest 收不到用例（collection error），"
        "但报错只说「line X 有 SyntaxError」，不说哪个函数、哪个字符。\n"
        + "\n".join(bad))


def test_检测器本身能抓到全角标点_不是恒绿():
    """负控：把本轮真踩过的那两种坏串喂进去，检测器必须点出那个字符。"""
    ok = _check_source(Path("X.py"), "def test_a_「坏名」(tmp_path):\n    pass\n")
    assert ok, "检测器没抓到带「的函数名"
    assert "「" in ok and "X.py:1" in ok, ok

    ok2 = _check_source(Path("Y.py"), "def test_b_括号（坏名）(x):\n    pass\n")
    assert ok2, "检测器没抓到带（的函数名"
    assert "（" in ok2, ok2

    # ⚠ 反向：干净的源码必须判**绿**，否则这条守卫会把全仓判红。
    assert not _check_source(Path("Z.py"), "def test_c_干净的函数名(tmp_path):\n    pass\n")


def test_全角标点可以出现在注释和字符串里():
    """⚠ 这条守卫**只管函数名**。

    ⛔ 若顺手把注释/文档里的全角标点也判红，这个文件自己就红
    （它的 docstring 里全是「」（））。
    """
    src = 'def test_d_正常名():\n    """注释里有（）「」—— 完全合法。"""\n    pass\n'
    assert not _check_source(Path("W.py"), src)
    assert re.search(r"[（）「」]", src), "这条负控的前提是源码里真有全角标点"
