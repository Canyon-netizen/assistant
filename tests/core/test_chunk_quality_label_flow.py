# -*- coding: utf-8 -*-
"""**图内标签流**的判据：剥得掉、且**只剥该剥的**。

## 它是什么（2026-10-22 实测，真库 1,091,555 块）

⚖ PDF 抽取时**图里的文字**也会进正文层，在 markdown 里是 blockquote（`>` 开头）：

    > 0.0
    > 0.2
    > 0.4
    > Eval Success Rate

⚖ 那是**坐标轴刻度**和**图例** ⇒ **读不下去、更不能引**。
⚖⚠ 实测 chunk 60087（真库）**在两条内容查询里都排第 1** ⇒ 它会**占住第一席位**。

## 为什么是「剥」不是「剔」（实测逼出来的）

⚖ 全库含 `>` 的 96,354 块里，标签流命中 **8,234** 块（不要求连续）
⇒ ⇒ 其中 **87% 是正文占多数** ⇒ ⇒ 整块剔掉会扔掉大量好内容
⇒ ⇒ 跟 D14 的教训一样（C0 公式区标记）：**剥，不是剔**。

## 这份判据钉的四条

① 标签流**剥得掉**；
② ⚠ **只剥该剥的** —— 图注、散文**一个字不动**（反向臂）；
③ ⚠ **带 C0 抽取标记的行永远不剥** —— 那是「公式被切开」的**诊断信号**
   （与 `tests/app/backend/test_chat_snippet_keeps_marks.py` 同一件事）；
④ **阈值是机制不是巧合** ⇒ 少于三行**不剥**（避免把散文误伤）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.chunk_quality import (has_label_flow, is_label_line,
                                label_flow_lines, strip_label_flow_lines)

#: 真库实测样本（chunk 60087 的形状）：一坨图内标签 ＋ 一段**真图注**
SAMPLE = (
    "> arXiv:2607.00083v1 [cs.CL] 30 Jun 2026 h1\n"
    "> ...\n"
    "> x1\n"
    "> x2\n"
    "> h2\n"
    "> x3\n"
    "> Z\n"
    "> zz... zK12+++\n"
    "\n"
    "Figure 2: Here we show how the steering vector can be injected into a "
    "transformer-based language model. The steering vector is applied at "
    "every decoding step to shift the hidden states."
)


def test_标签流被剥掉而图注留着():
    """⚖ **主角**：一坨图内标签 ＋ 一段真图注 ⇒ 标签走、图注留。

    ⚖⚠ **图注必须留**：它是**可读可引**的散文 ——
    整段删掉等于把好内容一起扔了（第一版就是这么错的：
    它把「Fig. 4. Learning curves across four simulated navigation tasks…」
    整行一起删了 ⇒ ⇒ 改成**只删标签行**）。
    """
    后 = strip_label_flow_lines(SAMPLE)
    assert not has_label_flow(后), (
        "剥完还有标签流：\n%s" % 后)
    assert "Figure 2: Here we show how the steering vector" in 后, (
        "**图注被一起删了** ⇒ 那是可读可引的散文，不该跟着标签没：\n%s" % 后)
    assert "x1" not in 后 and "zz... zK12+++" not in 后, (
        "标签行没剥干净：\n%s" % 后)


def test_普通正文一个字都不动():
    """⚠⚠ **反向臂**：正常段落**必须原样返回**。

    ⚖ 没有这一条，判据会退化成「把所有带 `>` 的文本都削一遍」
    ⇒ ⇒ 那是**另一种**数据损坏。
    """
    正文 = (
        "Neural network language models have evolved from small, unreliable "
        "text generators to very large models capable of solving complex "
        "reasoning tasks."
    )
    assert strip_label_flow_lines(正文) == 正文, "普通正文被改了"
    assert not label_flow_lines(正文)


def test_带长词的行不算标签行():
    """⚖ `> 1Note that steering vectors need not correspond to an exact sequence`
    那种**有散文**的行**不许**被当成标签行删掉。

    ⚖ 这是「只剥该剥的」的关键一刀：**没有它，图注与脚注都会被误删**。
    """
    行 = "> 1Note that steering vectors need not correspond to an exact sequence"
    assert not is_label_line(行), "有长词的行被判成标签行了"
    文本 = "\n".join([行, "> x1", "> x2", "> x3"])
    后 = strip_label_flow_lines(文本)
    assert 行 in 后, "有长词的行被误删了：\n%s" % 后
    assert "> x1" not in 后, "标签行没剥：\n%s" % 后


def test_带C0抽取标记的行永远不剥():
    """⚠⚠ **与「片段必须保留 C0 标记」那条规矩不打架**。

    ⚖ `tests/app/backend/test_chat_snippet_keeps_marks.py` 钉着
    「**来源片段必须保留控制字符**」—— 那是「公式被切开 / 原式残缺」的
    **诊断信号** ⇒ ⇒ 剥掉它 = 把诊断信号一起剥掉。
    ⚖ ⇒ ⇒ 一行若**带 C0 标记**，就**永远不算**标签行。
    """
    行 = "> \x00 x1 \x01"
    assert not is_label_line(行), "带 C0 标记的行被判成标签行了"
    文本 = "\n".join([行, "> x2", "> x3", "> x4"])
    后 = strip_label_flow_lines(文本)
    assert "\x00" in 后, "C0 标记被剥掉了 ⇒ 公式残缺诊断没依据了：\n%r" % 后


def test_少于三行不剥():
    """⚖ **阈值是机制不是巧合**：只两行的 `>` 块**不动**。

    ⚖⚠ 为什么：**两行**的 `>` 可能是正常的引用块（blockquote）
    ⇒ ⇒ 阈值定得太松就会削掉真散文。
    ⚖⚠ 而这个阈值**不是拍出来的**：全库实测敏感度是
    「≥2 行 ⇒ 3,091 块 / ≥3 行 ⇒ 2,022 块 / ≥5 行 ⇒ 1,610 块」
    ⇒ ⇒ 量级差在**千块**级别 ⇒ ⇒ 判据只能钉「三行这个机制」，
    钉不了「2,022 这个数」（库一变那个数就变）。
    """
    文本 = "> x1\n> x2"
    assert strip_label_flow_lines(文本) == 文本, "两行的标签块被剥了"
    assert not label_flow_lines(文本)


def test_剥完没有标签流残留():
    """⚖ **闭合性**：剥一次之后**不该再有**标签流（判据能自证）。

    ⚖ 这条同时钉住「规则没有漏网的形状」——
    若某处改动让判据变松/变紧，这条会红。
    """
    后 = strip_label_flow_lines(SAMPLE)
    assert not has_label_flow(后)
    assert not label_flow_lines(后)


def test_纯标签流的文本剥完是空():
    """⚖ **调用方要能知道「剥空了」** ⇒ 返回空串（不是 None、不是原文）。

    ⚖ 全库实测：剥完后**完全没剩内容**的只有 **2 块**
    ⇒ ⇒ 那两段既读不下去也不能引 ⇒ ⇒ 端到端那层要把它们**不端给用户**。
    """
    纯 = "\n".join("> x%d" % i for i in range(1, 9))
    assert strip_label_flow_lines(纯).strip() == "", "纯标签流剥完不为空"


def test_空输入与无标签输入都原样返回():
    """⚖⚠ 边界：空串、`None`、**没有 `>` 的文本** ⇒ 都不许出事。"""
    assert strip_label_flow_lines("") == ""
    assert strip_label_flow_lines(None) == ""
    assert strip_label_flow_lines("plain text") == "plain text"
    assert not has_label_flow("")
    assert not has_label_flow(None)
