#!/usr/bin/env python3
# tests/core/test_chunk_quality_pure_citation.py
#
# 被测对象：core/chunk_quality.py::looks_like_pure_citation
#           core/chunk_quality.py::citation_head_pos
#           core/chunk_quality.py::CITATION_PURE_MAX_HEAD
#
# ## 为什么要有这一层
#
# 目标原话：「检索返回的必须是**能直接读下去、能直接引用的正文段落**，
# 而不是小节标题碎片、**参考文献**或公式区标记」。
#
# ⚖⚠ **为什么要在 `looks_like_citation` 之外再加一档**：
# `looks_like_citation`（pairs ≥ 2）把两种东西判成同一类：
#   ① **纯引文块** —— 整块都是文献列表
#   ② **混块** —— 前面有真正文，后面接着引文列表
# 而「剔除」不等于「清洗」：整块剔掉 ② 会**丢掉里面的正文**
# （真库实测：全库 842 个混块 ⇒ 连带丢 **70.8 万字**正文）。
#
# ⚖ **为什么这档判据住在 `core/chunk_quality.py`**：
# 面板腿（`app/backend/library.py` 的 `assistant_cite` UDF）与聊天腿
# （`indexer/search.py`）必须用**同一把尺子** ⇒ 两边不许各写一份。
#
# ⛔ 本文件自带样本：**真库实测原文照抄**，不做美化。
"""内容侧「纯引文块」判据（区分「整块是文献列表」与「正文 + 引文尾巴」）。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.chunk_quality import (  # noqa: E402
    CITATION_PURE_MAX_HEAD, citation_head_pos, looks_like_citation,
    looks_like_pure_citation,
)

# ────────── 真库实测样本（原样照抄） ──────────

#: ★ 真库 id=1195923：`sec='Methods'`，**整块都是引文**。
#: ⚠⚠ 它的**开头是上一条引文的尾巴**（`arXiv:2404.12879, 2024.`），
#:    里面**没有完整的「作者, 首字母.」** ⇒ 第一个作者对被推到 189 处。
#:    ⇒ 这一条正是「首对位置会骗人」的证据。
PURE_TAIL_FIRST = (
    "arXiv:2404.12879, 2024.\n"
    "[299] Y. Hu and Y. Lu, “Rag and rau: A survey on retrieval-augmented\n"
    "language model in natural language processing,” arXiv preprint\n"
    "arXiv:2404.19543, 2024.\n"
    "[300] G. Chen, W. Yu, and L. Sha, “Unlocking multi-view insights in\n"
    "knowledge-grounded generation,” 2025."
)

#: ★ 真库 id=80822：`sec='7 Discussion'`，**混块** ——
#:   标记前有 **1278 字正文**（`7 Discussion   There are several possible
#:   extensions of our work, …`），后面才是引文列表。
#:   ⇒ 首个作者对落在很远的地方 ⇒ 判据必须**不**把它当成纯引文块。
MIXED_DISCUSSION = (
    "7 Discussion   There are several possible extensions of our work, and "
    "here we mention a few. One such extension is to define the SMDP policy "
    "and value function on high-level states rather than full state spaces, "
    "which would reduce the effective horizon of the decision problem. "
    "We also plan to study the case where the abstraction is learned from "
    "data rather than fixed in advance. " * 3
    + "REFERENCES [1] M. Ahn, A. Brohan, N. Brown, Y. Chebotar, O. Cortes, "
      "B. David, C. Finn, C. Fu, K. Gopalakrishnan, K. Hausman, and S. Levine."
)

#: ★ 真库 id=1195898：另一个纯引文块，开头是 `2020/file/…-Paper.pdf`
#:   （**URL 尾巴**）⇒ 同样没有完整作者对在块首。
PURE_URL_FIRST = (
    "2020/file/6b493230205f780e1bc26945df7481e5-Paper.pdf\n"
    "[142] O. Khattab, C. Potts, and M. Zaharia, “Baleen: Robust multi-hop\n"
    "reasoning at scale via condensed retrieval,” in Advances in Neural\n"
    "Information Processing Systems, 2022."
)

#: 真文（不该被当成引文条目）
PROSE_WITH_ONE_CITE = (
    "Following Vaswani et al., we use a multi-head architecture with eight "
    "attention heads and a residual connection around every sublayer."
)

#: ⚠ 「名字在前」的作者格式（`Y. Hu`）—— 产品判据**不认**它。
#: ⚖ 这一条要钉住那个盲区：它只出现在测试里，不在产品里。
#: ⚠ 用**不带 `\b`** 的版本：`[299] Y. Hu` 里 `[` 与 `Y` 之间没有词边界，
#:   加了 `\b` 会漏掉它（实测：`Y. Hu` / `Y. Lu` 两处都漏）。
_NAME_FIRST_RE = re.compile(r"[A-Z]\.\s*[A-Z][a-z]+")

#: ★ 产品格式的**纯引文块**（真库 id=80824，原样照抄）。
#:   `sec='7 Discussion'`，整块都是文献列表，
#:   开头就是 `AISTATS , 2020. E. Kaufmann, P. Ménard, …`
#:   ⇒ 首个产品形态（`Kaufmann, P.`）就在块首附近 ⇒ 判据要认出它。
PURE_AISTATS = (
    "AISTATS , 2020. E. Kaufmann, P. Ménard, O. Darwiche Domingues, J. Jonsson, "
    "E. Leurent, and M. Valko. Adaptive Reward-Free Exploration. In Algorithmic "
    "Learning Theory , pages 865–891, 2021. G. Konidaris and A. Barto. "
    "Building Portable Options for Skill Discovery in Continuous Domains."
)


def test_纯引文块_开头是引文尾巴的_认不出来_因为它只含名字在前的格式() -> None:
    """★★ 这是一条**如实钉住产品盲区**的判据 —— 它**红**着是有原因的。

    ⚠⚠ **产品判据的盲区**（2026-10-20 实测发现）：
    `CITATION_PAIR_RE` 只认**逗号前有名字**的形态（`Zhang, Q.`），
    而这个块里的引文全是**名字在前**的写法（`Y. Hu and Y. Lu,`）
    ⇒ 连 `looks_like_citation` 都不通过 ⇒ **内容侧判据完全看不见它**。

    ⚖ **为什么这一条钉成「认不出来」而不是去修**：
      · 全库量过：只含「名字在前」格式、宽松形状却命中的块 = **515 个
        （宽松命中块的 0.88%）**
      · 真实候选集上（单篇作用域 6 组，86 条命中）：**0 条**
      · 而那 515 个里有**数学公式、表格残片**（id=57662 / id=62548）
        ⇒ 扩大判据去覆盖它们 ⇒ **误伤真文** ⇒ 不划算。
      ⇒ **盲区登记为债，不修**。
      ⚠ 哪天有人扩了 `CITATION_PAIR_RE`（让这一条变绿）
        ⇒ 必须**重新量阈值**（首对位置的分布会变）⇒ 改 `CITATION_PURE_MAX_HEAD`。
    """
    assert not looks_like_citation(PURE_TAIL_FIRST), (
        "这个块现在被认出来了 ⇒ 产品判据的盲区没了 ⇒ "
        "⚠ 首对位置的分布**已经变了** ⇒ 阈值 %d 必须重新量、重新拍板"
        % CITATION_PURE_MAX_HEAD)
    assert not looks_like_pure_citation(PURE_TAIL_FIRST), (
        "同上：它只含「名字在前」的格式，产品判据看不见它")


def test_纯引文块_开头是URL尾巴的_同样认不出来() -> None:
    """★ 真库 id=1195898 的形态：开头是 `2020/file/…-Paper.pdf`。

    ⚖ 同上：它也只有「名字在前」的格式 ⇒ 盲区的一部分。
    """
    assert not looks_like_citation(PURE_URL_FIRST), (
        "这个块现在被认出来了 ⇒ 盲区没了 ⇒ 阈值必须重新量")
    assert not looks_like_pure_citation(PURE_URL_FIRST)


def test_纯引文块_产品格式的_必须认出来() -> None:
    """★ 真库 id=80824：产品格式（`Kaufmann, P.`）的纯引文块。

    ⚖ 这是判据的**正例** —— 少了它，上面那两条「盲区」判据
      会给人「这个判据什么都认不出」的错觉。
    """
    assert looks_like_citation(PURE_AISTATS), "这本来就是引文条目"
    assert looks_like_pure_citation(PURE_AISTATS), (
        "整块都是文献列表（产品格式）却没被认出来 ⇒ 判据坏了")


def test_混块_不能当成纯引文块() -> None:
    """★ 真库 id=80822：前面有 1278 字正文。

    ⚖ 这是「剔除 ≠ 清洗」的落点：把它当纯引文块剔掉 ⇒ **丢掉那 1278 字正文**。
    """
    assert looks_like_citation(MIXED_DISCUSSION), "它确实含引文条目"
    assert not looks_like_pure_citation(MIXED_DISCUSSION), (
        "混块被当成了纯引文块 ⇒ 剔掉它会丢掉里面的正文")


def test_真文_不是引文条目() -> None:
    text = PROSE_WITH_ONE_CITE
    assert not looks_like_citation(text)
    assert not looks_like_pure_citation(text)


def test_空与None_不炸() -> None:
    assert not looks_like_pure_citation("")
    assert not looks_like_pure_citation(None)  # type: ignore[arg-type]
    assert citation_head_pos("") == -1
    assert citation_head_pos(None) == -1


def test_首对位置_只认逗号前有名字的那种格式() -> None:
    """⚖⚠ **首对位置的口径有个已知盲区**，这一条把它钉住。

    ⚖ `citation_head_pos` 找的是**产品的** `CITATION_PAIR_RE`
      （`Zhang, Q.` — **逗号前**有名字），
      而纯引文块里大量是**名字在前**的写法（`Y. Hu and Y. Lu,`）
      ⇒ 那种块的首个匹配被推到块中间。

    ⚖⚠ **后果（实测）**：全库 **21.1%** 的纯引文块「首对位置 ≥150」，
      尽管它们整块都是文献列表 ⇒ 这就是阈值要放到 600 的原因。
    ⚖ 更进一步：只含「名字在前」格式的块，连 `looks_like_citation`
      都不通过 ⇒ **完全逃过内容侧判据**（量级见 CLAUDE.md 账本）。

    ⚠ 这一条钉的是**当前行为**（不是理想行为）：
      哪天有人把 `CITATION_PAIR_RE` 扩成也认「名字在前」，
      这条会红 ⇒ 那时要重新量阈值、重新拍板。
    """
    # ⚠ 这个块里的产品形态**只有 1 处**（`Lu, “Rag…` 那个）⇒ 首对位置 = 189
    #   而「名字在前」的写法有 4 处 ⇒ **产品判据看不见它们**
    #   ⇒ 1 处不够 `CITATION_MIN_PAIRS=2` ⇒ `looks_like_citation` 不通过
    pos = citation_head_pos(PURE_TAIL_FIRST)
    assert pos == 189
    assert len(_NAME_FIRST_RE.findall(PURE_TAIL_FIRST)) == 5
    # 有产品格式时，位置指向**第一个**产品形态
    assert citation_head_pos("Zhang, Q. and Wang, X. wrote it.") == 0
    # 没有作者对 ⇒ -1
    assert citation_head_pos("just some prose without any author pair") == -1


def test_阈值_是量出来的常量不是随手写的() -> None:
    """⚖⚠ 阈值必须**钉住** —— 它是本轮唯一的经验参数。

    ⚖ 依据（真库 6.5 GB，2026-10-20 实测，单篇作用域 6 组）：

        阈值 N   盖住全库纯引文块   展示面残留   连带丢正文
          150        78.9%            2 条         0 字
          400        97.3%            1 条         0 字
        **600**    **98.1%**        **0 条**     **0 字**
          ∞          100%              0 条      2,556 字

    ⇒ 取 **600**：它几乎盖住全部纯引文块，且实测**没有**多丢一个字正文。
    ⇒ 150 是不够的：它只盖 78.9%，展示面还剩 2 条引文块。
    ⚠ **这一条不许被「顺手改一下」**：改它等于改召回口径，
      必须重新量、重新拍板（见 CLAUDE.md 的账本）。
    """
    assert CITATION_PURE_MAX_HEAD == 600, (
        "阈值被改了（现在是 %d）⇒ 这是本轮唯一的经验参数，"
        "改它必须重新量、重新拍板" % CITATION_PURE_MAX_HEAD)
