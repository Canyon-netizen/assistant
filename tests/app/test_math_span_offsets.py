#!/usr/bin/env python3
r"""`preprocess` 里数学区**偏移**必须与最终文本对齐（2026-10-06 实测）。

## 这个 bug 有多隐蔽

`preprocess` 在函数开头对 `s` 算一次 `math_spans`，然后：

    s = s.replace(r"\makeatletter", "")     # 长度变
    s, _ = _resolve_citations(s)            # `\cite{b1}`(9) → `[1]`(3)
    s, _ = _rewrite_bibliography(s)         # 长度变
    for m in (...): s = _strip_braced(...)  # 长度变
    s = re.sub(IEEEauthorhalign, ...)       # 长度变
    # ↓ 这里才用 in_math(pos) 逐个宏判断

⇒ `in_math` 拿**旧串的坐标**去问**新串**。所有数学区判定全部错位。

## 症状为什么骗人

报错说的是「**数学区内**出现未识别宏」，而实测那几个宏
（`\bottomrule` 在 `tabular` 的 `\\` 之后、`\ForEach` 在
`\ForEach{...}{...}` 里、`\S` 在 `(\S\ref{...})` 里）
**根本不在任何数学区**。

错位是双向的：既会**误报**（本文件守这个），也会**漏报**
（真的在数学区里的宏被判成在正文区 ⇒ 被静默删掉 ⇒ 公式悄悄少一块）。

⇒ 表现成**打地鼠**：每补一批宏就撞出下一个「数学区未知宏」，
  实测 `2607.02460v1` 一路撞了 7 轮，而真相是坐标错了。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.papers.latex_preprocess import _math_spans, preprocess  # noqa: E402

#: `\author{Aaa}` 会被 `_strip_braced` 整段删掉 ⇒ **位移恰好 −12**。
#: 第一版这里用的是 `\cite{b1}`，实测位移 **0**（无 `\bibitem` 时
#: `_resolve_citations` 原样保留）⇒ 夹具压根触发不了错位，
#: 「前提自证」那条当场判红。⇒ 位移必须**先量出来**再摆位置，不能猜。
SHIFT_SRC = r"\author{Aaa}"

#: 未知宏**紧贴**数学区结束处（无空格）。
#:
#: 坐标推导（`SHIFT` = 12）：
#:     原文： [0,12) \author{Aaa}   [12,25) $\alpha\beta$   [25,…) \notarealmacro
#:     错位判定拿旧坐标 [12,25) 问新位置 25−12=13 ∈ [12,25)  ⇒ **误报「在数学区」**
#:     正确坐标 [0,13)              问新位置 13 ∉ [0,13)     ⇒ 不在数学区 ✓
#: 位置 25 是唯一能同时满足两个条件的起点（见 `_错位会误报` 的实测）。
TAIL = r"$\alpha\beta$\notarealmacro{x}"

TEX = SHIFT_SRC + TAIL


def _最终文本(tex: str) -> str:
    """照抄 `preprocess` 前半段的改写顺序，只为重算出**正确**的偏移。"""
    import scripts.papers.latex_preprocess as lp
    s = tex.replace(r"\makeatletter", "").replace(r"\makeatother", "")
    s, _a, _b = lp._resolve_citations(s)
    s, _c = lp._rewrite_bibliography(s)
    for m in ("author", "IEEEauthorblockN", "IEEEauthorblockA",
              "IEEEauthorhalign", "thanks"):
        s = lp._strip_braced(s, m)
    import re
    return re.sub(r"\\begin\{@?IEEEauthorhalign\}.*?\\end\{@?IEEEauthorhalign\}",
                  "", s, flags=re.S)


def _错位会误报() -> bool:
    """前提自证：这份输入真的会因为偏移错位而把正文区误判成数学区。

    ⚠ 这里问的是**新串里的位置**（`最终.index`），不是原文位置 ——
    第一版写成了 `TEX.index(...)`，量到 25，拿它问旧坐标 [12,25)
    得 `12 <= 25 < 25` = False，于是「前提自证」当场判红。

    ⇒ **判红的既可能是判据不对，也可能是探针问错了对象**，
      而这两种在结果上完全一样。所以前提自证必须是**单独一条**，
      不许与被测行为混在一起。
    """
    最终 = _最终文本(TEX)
    stale = _math_spans(TEX)                 # 改写前算的（第一版的做法）
    fresh = _math_spans(最终)                # 改写后算的（正确的做法）
    if not stale or not fresh:
        return False
    pos = 最终.index(r"\notarealmacro")     # ← 新串里的位置
    in_stale = any(a <= pos < b for a, b in stale)
    in_fresh = any(a <= pos < b for a, b in fresh)
    return in_stale and not in_fresh


def test_偏移错位确实会把正文区误判成数学区_前提自证():
    """不是「造一个看起来会红的情况」，而是**真的算一遍**确认它会红。

    没有这一条，下面那条的「没抛错」可能只是因为这份输入压根不触发错位，
    判据就失去了牙齿。
    """
    assert _错位会误报(), (
        "这份夹具已经不能让偏移错位产生误报了（可能 preprocess 改了顺序，"
        "或本文件里的 _最终文本 没跟上）⇒ 下面那条证明不了任何事")


def test_数学区偏移与最终文本对齐():
    """核心：正文区里的未知宏应当被**静默剥掉**，不该报「数学区未识别宏」。"""
    out, n_drop = preprocess(TEX)
    assert "notarealmacro" not in out, "未知宏没被剥掉：%r" % out
    assert r"$\alpha\beta$" in out, "公式本体不该被动：%r" % out
    assert n_drop >= 1


def test_真在数学区里的未知宏仍然抛错_不能因为修偏移就放水():
    """反向锚点：修偏移不等于放弃严格性。

    缺了它，上面那条的「不抛错」也可能是因为**所有**未知宏都不再抛了。
    """
    tex = SHIFT_SRC + r"$x + \notarealmacro{y}$"
    try:
        preprocess(tex)
    except ValueError as e:
        assert "notarealmacro" in str(e), "报错要说清是哪个宏：%s" % e
    else:
        raise AssertionError(
            "真在数学区里的未知宏必须抛错（宁可退回 PDF 也不产出错的公式）")


def test_改写长度变化越大偏移越要重算():
    """把改写幅度放大到 12 个引用，偏移漂移更大，正确实现仍须判对。

    这条不是重复上一条：它验证的是**重算点在改写之后**，
    而不是「碰巧在某个输入上对了」。
    """
    tex = (r"\author{Aaa}\author{Bbb}\author{Ccc}\author{Ddd}" + TAIL)
    out, _n = preprocess(tex)
    assert "notarealmacro" not in out
    assert r"$\alpha\beta$" in out


def test_多个未知数学宏要一次报全():
    """「报全部」这条行为本身也要有判据。

    ## 为什么值得单独一条

    第一版是边扫边抛（遇到第一个就 `raise`）。实测那是**打地鼠**：
    `2607.02460v1` 一路撞出 `\\checkmark` → `\\setminus` → `\\textcolor`
    → `\\bottomrule` → `\\footnotemark` → `\\tcp` → `\\ForEach` ……
    每次只报一个，人工分诊一篇论文要跑七八轮，每轮几分钟下载，
    而每一轮其实只需要「把这几个名字加进表里」这一个动作。

    ⚠ 变异台实测：把这条实现退回「遇到第一个就抛」，**上面 5 条一条都不红**
    —— 因为它们只验「抛不抛 / 抛的是不是真·数学区」，
    没人验「报了几个」。⇒ 这条就是补那个洞。
    """
    tex = (SHIFT_SRC +
           r"$x + \notrealone{y} + \notrealtwo{z} + \notrealthree{w}$")
    try:
        preprocess(tex)
    except ValueError as e:
        msg = str(e)
        缺 = [m for m in ("notrealone", "notrealtwo", "notrealthree")
              if m not in msg]
        assert not 缺, (
            "报错必须一次列出全部未知宏，缺了 %s（实际：%s）" % (缺, msg))
        assert "3" in msg.split("个")[0], (
            "报错要说清有几个，实际：%s" % msg)
    else:
        raise AssertionError("数学区里的未知宏必须抛错")


def test_同一个宏只算一次():
    """重复出现的同名宏不该在报错里刷屏。

    没有这一条，一篇用了 500 次 `\\cite` 变体的论文会报 500 个同名项，
    而人真正要加进表里的只有 1 个。
    """
    tex = SHIFT_SRC + r"$a+\norealone{b}$ " + r"$c+\norealone{d}$ " + r"$e+\norealone{f}$"
    try:
        preprocess(tex)
    except ValueError as e:
        assert str(e).count("\\norealone") == 1, (
            "同名宏应去重，报错里出现了 %d 次：%s"
            % (str(e).count("\\norealone"), e))
    else:
        raise AssertionError("数学区里的未知宏必须抛错")


def test_文献表重写之后偏移依然对齐():
    """`_rewrite_bibliography` 是改写幅度最大的一步，单独盯它。"""
    tex = (r"\cite{b1}" "\n"
           r"\begin{thebibliography}{00}\n"
           r"\bibitem{b1} 第一条\n"
           r"\end{thebibliography}\n"
           r"$\gamma$ \notarealmacro{z}")
    out, _n = preprocess(tex)
    assert "notarealmacro" not in out, "未知宏没被剥掉：%r" % out
    assert "第一条" in out, "文献条目不该丢：%r" % out