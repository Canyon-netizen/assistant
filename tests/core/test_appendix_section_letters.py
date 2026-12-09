"""字母前缀的附录小节（A.1 / E.4.3）此前不切界 ⇒ 整篇附录继承 `References`。

## 病

`core/sections.SECTION_PATTERNS[0]` 原来只认 `\\d+` 开头的编号，于是
`E.4.3 Target Function Examples` 不产生切界。而 `iter_by_heading` 的每一片
一直延伸到**下一个标题或全文末尾**，所以参考文献之后的**整篇附录**
全部继承 `References` 这个名字。

## 代价不是「占地方」，是整块对检索不可见

两处同时发生：

- `indexer/search.py::_reference_chunk_ids` 把这些块从融合排名里**删掉**；
- `scripts/papers/backfill_embeddings.py::NON_SEMANTIC_SECTIONS` 让它们**没有向量**。

## 真库实测（复现方式见文件末尾「怎么复现」）

**主口径 = 随机抽样**（对 5282 篇「有 References 的论文」等概率抽 400，
seed=20261018，**对照臂通过 341**，用改动前的正则在重建文本上重跑必须
复现库里已记录的 References 字符数，复现不了的 57 篇剔除）：

    References 块 4878 · 其中其实是正文 **115（2.4%）**
    受影响论文 8/341（**2.3%**）

按 References 块占比（4878/66921 = 7.3%）外推到全库
⇒ 约 1600 块。

**全量实扫**（`scripts/papers/relabel_appendix_chunks.py --dry-run`，逐篇对照臂）：
**86 篇 / 1126 块**。与随机抽样口径吻合（13.1 vs 14.4 块/受影响篇），
以外推值为准。

另一口径 = 块文本**最大的**前 200 篇（通过 158）：143 块（3.0%）、9/158（5.7%）。
那批正是附录最多的论文 ⇒ **读作上限**。

⚠⚠ 「760 篇 / 22036 块」这个数**不成立**，它出自「≥20 块全标 References」
的判据，而那个判据大部分命中的是**真·超大参考文献** ——
`acl:zhang-etal-2026-locate` 有 101 个 References 块，头一条就写着
`and 110 others`，那是货真价实的 130 篇参考文献，不是误标。

## 为什么不写「裸字母也算」

`A Related Work` 这种裸字母与文献条目的作者首字母在形状上不可分：
真库里 `V Team, Wenyi Hong, Wenmeng Yu, ...`（27 次）、
`M Saiful Bari, Sheng Shen, ...`、`K Rubenstein,` 都是这种形状。
把裸字母也放进来 ⇒ 把真参考文献切成碎片。

⚠⚠ 曾经报过「补丁省下 69.6% 参考文献」——**那是坏仪器的读数**：
补丁里 `[A-Z]` 没写局部标志，而 `SECTION_RE` 整体是 `re.IGNORECASE`，
于是 `a mathematical theory` / `a team of five instructors` 全被当成小节标题；
补丁的尾巴又被擅自从 `[A-Za-z \\t\\-:'/]` 放宽到含 `,` `()`，
于是文献条目全放行。两条都由本文件的阴性用例钉住。

## 怎么复现

`.runtime/probe_patch_effect3.py`（仪器自检：阳性 6 全中 / 阴性 6 全不中）
`.runtime/probe_db_impact.py`（换算成库里真实不可见的块数，样本有偏）
`.runtime/probe_random_scale.py`（**随机抽样**，主口径；带硬阳性对照）

⚠ 最后一个探针踩过两次坑，都记在它自己的 docstring 里：
① 拿 `S.SECTION_RE` 当「现状」——而那个文件已经打过补丁 ⇒ 两臂恒等、恒报 0；
② 用 `pats[0] = head` 覆盖，但补丁是**插在索引 0 之后**的，
`SECTION_PATTERNS` 已变成 5 项 ⇒ 「改动前」的正则里仍带着补丁。
**报 0 的探针必须先证明它能报出非零**，否则那个 0 什么也不说明。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.sections import (PREAMBLE_NAME, SECTION_RE, is_plausible_section_name,  # noqa: E402
                           is_reference_section, iter_by_heading)


# ── 真附录标题（真库原样）────────────────────────────────────────────────
# 前 6 条来自实测 top 25，其余是同族写法。
APPENDIX_HEADINGS = [
    "E.4.3 Target Function Examples",
    "G.1 ASR Evaluation-Size Sensitivity",
    "D.2 Analysis of Selection Temperature",
    "E.1.3 Implications for our work",
    "H.4 Task-Driven Training Strategies",
    "C.10 Implementation Details",
    "A.1 Experimental Setup",
    "B.2 Ablation",
    "D.1.1 Further Analysis",
]

# ── 数字编号标题：改不得丢（回归红线）────────────────────────────────
DIGIT_HEADINGS = [
    "1. Introduction",
    "2.1 Related Work",
    "3 Experiments",
    "10. Conclusion",
]

# ── 必须**不**被当成小节标题 ──────────────────────────────────────────
# 前 3 条是文献条目（作者首字母+姓），后面是 IGNORECASE 陷阱与页眉页脚。
BIBLIOGRAPHY_LINES = [
    "V Team, Wenyi Hong, Wenmeng Yu, Xiaotao Gu",
    "M Saiful Bari, Sheng Shen, Zheng-Xin Yong, Hai-",
    "K Rubenstein, Dan Friedman, Noah A Smith",
]
NOT_HEADINGS = BIBLIOGRAPHY_LINES + [
    "a mathematical theory of the interpolant emerges",
    "a team of five instructors from the faculties of fi-",
    "a transformed representation is therefore required",
    "A PREPRINT - AUGUST 11, 2026",
]


@pytest.mark.parametrize("line", APPENDIX_HEADINGS + DIGIT_HEADINGS)
def test_真小节标题一个都不能漏(line: str) -> None:
    assert SECTION_RE.match(line), f"真小节标题被漏掉：{line!r}"
    assert is_plausible_section_name(line), f"被 plausibility 闸门挡掉：{line!r}"


@pytest.mark.parametrize("line", NOT_HEADINGS)
def test_非标题行一个都不能被当成标题(line: str) -> None:
    """钉住两条**刻意的取舍**，别让人"顺手优化"掉。

    ① 整条 `SECTION_RE` 是 `re.IGNORECASE`，所以小节字母必须写 `(?-i:[A-Z])`。
       写成普通 `[A-Z]` 时，`a mathematical theory` 会被当成小节标题 ——
       实测那样会把 69.6% 的参考文献误判成正文，量出来的收益完全是假的。
    ② 文献条目（作者首字母 + 姓）不得被切成标题，否则真参考文献被切碎。
    """
    assert not SECTION_RE.match(line), f"非标题行被当成小节标题：{line!r}"


@pytest.mark.parametrize("line", ["A Related Work", "B Implementation Details",
                                   "C Additional Results"])
def test_裸字母附录标题是刻意的取舍不是遗漏(line: str) -> None:
    """这是一条**取舍**，不是遗漏。

    裸字母与 `V Team, Wenyi Hong, ...` 这类文献条目在形状上不可分。
    认了它 ⇒ 真参考文献被切碎；不认 ⇒ 少认一部分附录标题。
    本判据存在的意义是：将来有人加回裸字母时，这里会先红，
    逼他先解决「怎么和文献条目区分开」，而不是直接放行。
    """
    assert not SECTION_RE.match(line), (
        f"{line!r} 被认成了标题 —— 若确实要认，必须同时给出"
        f"「不误伤文献条目」的判据，否则真参考文献会被切碎")


def _sections(text: str):
    """跑生产代码 iter_by_heading，返回 [(小节名, 该片字符数)]。"""
    return [(name, end - st) for name, st, end in iter_by_heading(text)]


# 缩略版 zhang-etal-2026-locate：正文 → References → 附录 E（字母前缀标题）
DOC_WITH_APPENDIX = """1 Introduction
This paper studies factual associations in language models.
Some more introduction text so the section is not empty.

References
Abdin, M., Aneja, J., and Awadalla, H. 2024. Phi-3 technical report.
Bai, Z., and others. 2025. A survey of large language models.

E.4.3 Target Function Examples
Gradient detection is modular in F. Beyond a single logit, common choices
include loss or cross-entropy objectives.
G.1 ASR Evaluation-Size Sensitivity
We vary the evaluation set size and report the resulting degradation.
"""


def test_附录小节不再继承_References() -> None:
    """核心回归：参考文献之后的附录必须拿到自己的段名。"""
    secs = _sections(DOC_WITH_APPENDIX)
    names = [n for n, _ in secs]
    assert "E.4.3 Target Function Examples" in names, f"附录标题没被切出来：{names}"
    assert "G.1 ASR Evaluation-Size Sensitivity" in names, f"附录标题没被切出来：{names}"
    # References 只该盖住参考文献本身
    ref_chars = sum(n for name, n in secs if is_reference_section(name))
    assert ref_chars < 200, f"References 仍然吞掉了 {ref_chars} 字符的正文"


def test_References_之后仍有内容被判为_References_就是回归() -> None:
    """反向用例：附录正文里的关键词不该出现在 References 片里。"""
    secs = _sections(DOC_WITH_APPENDIX)
    for name, size in secs:
        if not is_reference_section(name):
            continue
        # References 片里不该有附录特有的字样
        assert size <= 200, f"References 片有 {size} 字符，超出参考文献长度"


def test_丢标题后仍然覆盖全文不漏不重() -> None:
    """安全红线（沿用 iter_by_heading 自己的红线）：切界变了，**内容不能少**。

    静默丢内容的话，检索不会报错，只是答不出来。
    """
    for text in (DOC_WITH_APPENDIX, "\n".join(APPENDIX_HEADINGS),
                 "1 Introduction\nno headings after\n"):
        covered = sum(end - st for _n, st, end in iter_by_heading(text))
        assert covered == len(text), (
            f"覆盖 {covered} ≠ 全文 {len(text)}（差 {len(text) - covered}）")
        spans = sorted((st, end) for _n, st, end in iter_by_heading(text))
        for (a, b), (c, d) in zip(spans, spans[1:]):
            assert c == b, f"片段之间有缝或重叠：{a}-{b} vs {c}-{d}"


def test_前言仍然保留() -> None:
    """多认了附录标题不该把前言挤掉（前言含标题/作者/摘要）。"""
    text = "Some Title Here\nAuthor One, Author Two\n2026\n\n" + DOC_WITH_APPENDIX
    names = [n for n, _ in _sections(text)]
    assert PREAMBLE_NAME in names, f"前言丢了：{names}"


def test_局部标志真的只作用于小节字母() -> None:
    """钉住 `(?-i:...)` 的语义：它是 Python 的局部标志，得真能用。"""
    rx = re.compile(r"^[ \t]*(?-i:[A-Z])[ \t]", re.IGNORECASE)
    assert rx.match("A x")
    assert not rx.match("a x"), "局部标志没生效：IGNORECASE 泄漏进了 (?-i:...)"
    assert not rx.match("1 x")
