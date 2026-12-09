"""引用编号与参考文献表的判据。

## 它守的是一个**误判**

此前文档里记着：「没有 `.bbl` ⇒ `\\cite{}` 变 `[?]`、参考文献表丢失」。
**那条是错的**，2026-10-06 实测复核：

- 参考文献**本来就没丢** —— 21 条全在产物里；
- `[?]` 也不是「解不出编号」，而是 **`commonmark_x` 根本不支持 citation**：
  pandoc 的 LaTeX reader 遇到 `\\cite{b1}` 只吐原样 raw LaTeX
  `` `\\cite{b1}`{=latex} ``（`\\citep` / `\\citet` 同理）。

⇒ 「换个能支持 citation 的 writer」这条路在本项目不成立，
必须自己按 `\\bibitem` 出现次序解编号，且要在**进 pandoc 之前**做。

## 三条不能省的语义

1. **解不出的 key 落成 `[?]`，不许静默丢引用** ——
   删掉之后句子读起来像「原文本来就没引过」，那是误导。
2. 文献表要有**标题和编号**，且编号口径与正文引用**同一个次序来源**
   （`\\bibitem` 出现次序），否则两边对不上，参考文献表等于不可用。
3. **只拆死锚点（`#` 开头）**，真外链必须留着。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.papers.extract_latex_source import (  # noqa: E402
    _format_bibliography,
    postprocess_md,
)
from scripts.papers.latex_preprocess import _resolve_citations, preprocess  # noqa: E402

BIB = (r"\begin{thebibliography}{00}" "\n"
       r"\bibitem{b1}" "\n" "Lighthill 1955." "\n"
       r"\bibitem{b2}" "\n" "Lee 2006." "\n"
       r"\bibitem{b3}" "\n" "Xiao 2010." "\n"
       r"\end{thebibliography}" "\n")


# ─────────────────────────── 引用解析 ───────────────────────────

class TestResolveCitations:
    def test_单key(self):
        out, ok, miss = _resolve_citations(BIB + r"a \cite{b1} b")
        assert out.endswith("a [1] b")
        assert (ok, miss) == (1, 0)

    def test_多key按顺序编号(self):
        out, ok, _ = _resolve_citations(BIB + r"a \cite{b1,b3} b")
        assert out.endswith("a [1, 3] b"), out
        assert ok == 2

    def test_带可选参数(self):
        out, _, _ = _resolve_citations(BIB + r"a \cite[see][p.~5]{b2} b")
        assert out.endswith("a [2] b"), out

    def test_citep_citet(self):
        out, ok, _ = _resolve_citations(BIB + r"a \citep{b1} and \citet{b2} b")
        assert out.endswith("a [1] and [2] b"), out
        assert ok == 2

    def test_未知key落成问号_不许静默丢(self):
        """删掉引用会让句子读起来像「原文没引过」—— 那是误导。"""
        out, ok, miss = _resolve_citations(BIB + r"a \cite{zzz} b")
        assert out.endswith("a [?] b"), out
        assert (ok, miss) == (0, 1)

    def test_空cite被清掉(self):
        out, _, _ = _resolve_citations(BIB + r"a \cite{} b")
        assert out.endswith("a  b"), out

    def test_没有bibitem就原样返回(self):
        src = r"no bibliography here \cite{b1}"
        out, ok, miss = _resolve_citations(src)
        assert out == src
        assert (ok, miss) == (0, 0)

    def test_重复key取第一次(self):
        src = (r"\bibitem{b1}" "\n" "A." "\n" r"\bibitem{b1}" "\n" "B." "\n"
               + r"x \cite{b1}")
        out, _, _ = _resolve_citations(src)
        assert out.endswith("x [1]"), out

    def test_不进pandoc就已解掉(self):
        """防线在 preprocess 里，不在 pandoc 之后 —— 所以这里查 preprocess。"""
        src = BIB + r"Body \cite{b1} here."
        pre, _n = preprocess(src)
        assert r"\cite" not in pre, pre
        assert "[1]" in pre


# ─────────────────────────── 文献表 ───────────────────────────

PANDOC_BIB = (
    "::: {.thebibliography}\n00\n\n"
    "Lighthill, Michael James, and Gerald Beresford Whitham. On kinematic waves.\n\n"
    "Lee, Chris. Evaluation of variable speed limits.\n\n"
    "Xiao, Lingyun. A comprehensive review.\n"
    ":::\n")


class TestBibliography:
    def test_有标题有编号(self):
        out = _format_bibliography(PANDOC_BIB)
        assert "## References" in out, out
        assert re.search(r"(?m)^\[1\] Lighthill", out), out
        assert re.search(r"(?m)^\[3\] Xiao", out), out

    def test_宽度参数不残留(self):
        out = _format_bibliography(PANDOC_BIB)
        assert not re.search(r"(?m)^\s*00\s*$", out), out

    def test_围栏被换成正文(self):
        out = _format_bibliography(PANDOC_BIB)
        assert ":::" not in out, out
        assert ".thebibliography" not in out, out

    def test_空文献段不产空标题(self):
        assert _format_bibliography("::: {.thebibliography}\n00\n:::\n").strip() == ""


class TestDeadAnchors:
    def test_拆掉章节交叉引用(self):
        md = "As shown in Section [2](#Introduction), it holds."
        out = postprocess_md(md)
        assert "](#" not in out, out
        assert "Section 2," in out, out

    def test_标签带转义方括号也要拆(self):
        """`\\ref` 指向算法名时 pandoc 会吐 `\\[…\\]` —— 漏了这一类。"""
        md = r"see Algorithm [\[GNN-Augmented MARL\]](#GNN-Augmented-MARL)."
        out = postprocess_md(md)
        assert "](#" not in out, out

    def test_属性袋被剥掉(self):
        md = ('see [2](#Introduction){reference-type="ref" reference="Introduction"}')
        out = postprocess_md(md)
        assert "reference-type" not in out, out

    def test_真外链必须留着(self):
        md = "see [arxiv](https://arxiv.org/abs/2607.23792) please."
        out = postprocess_md(md)
        assert "https://arxiv.org/abs/2607.23792" in out, out


class TestEndToEnd:
    def test_综合一遍不留任何残留(self):
        # ⚠ 夹具必须是**真 LaTeX**：`\label` 与 `\ref` 成对出现。
        #   第一版在 .tex 里手写了 markdown 链接 `[\ref{sec}](#sec)` ——
        #   那不是任何真实论文的写法，测的是夹具不是管线。
        src = (BIB +
               "\\section{Intro}\\label{sec:intro}\n"
               "Body with a citation \\cite{b2} and math $x^2$.\n"
               "As shown in Section \\ref{sec:intro}, it holds.\n")
        pre, _ = preprocess(src)
        assert r"\cite" not in pre
        assert r"\label" in pre and r"\ref" in pre

        import pypandoc
        raw = pypandoc.convert_text(
            pre, to="commonmark_x", format="latex",
            extra_args=["--wrap=none", "--markdown-headings=atx"])
        md = postprocess_md(raw)
        assert "[?]" not in md
        assert "reference-type" not in md
        assert "](#" not in md
        assert "{=latex}" not in md
        assert "## References" in md
        assert re.search(r"Section \d+", md), md

    def test_ref找不到label也要拆干净(self):
        """真实会发生的形态：`\\ref` 没有配对的 `\\label`，
        pandoc 吐的是 `\\[\\[sec\\]\\](#sec)` —— 标签是**转义**的。"""
        import pypandoc
        raw = pypandoc.convert_text(
            "See Section \\ref{sec}.\n", to="commonmark_x", format="latex",
            extra_args=["--wrap=none"])
        md = postprocess_md(raw)
        assert "](#" not in md, repr(md)
        assert "reference-type" not in md, repr(md)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))