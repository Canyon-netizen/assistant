#!/usr/bin/env python3
# tests/core/test_chunk_quality_heading.py
#
# 被测对象：core/chunk_quality.py
#           · looks_like_heading_fragment（整块标题碎片的**精确**判据）
#           · is_unquotable（聊天腿「没有可引正文」的闸门）
#           · classify_chunk（**先剥抽取痕迹再分类**）
#           · strip_extraction_marks
#
# ## 为什么要有这一份（2026-10-21，D14 的实测结论）
#
# ⚖ 账本 D13 说：「能直接读下去、能直接引用」那道闸**只有面板腿有**，
#   而聊天腿**没剔**「短块 / 标题碎片 / 公式区标记」。
#   ⇒ D13 的前置是 D14：**那 5 条「公式区标记」到底该不该剔？**
#
# ⚖⚠ **D14 答完了，答案推翻了旧口径**（真库 1,091,555 块，服务器实测，
#   `papers_orig.db` 与本地真库 **md5 逐字节相同**）：
#
#     以 `\x00` 开头的块            407   （与账本记的 407 **逐位对上**）
#     其中闭标记 `\x01` 在**下一块**   6   （1.5%）
#     ⇒ ⇒ 账本当时假设的「**公式区被切开**」**不成立**（401/407 不成立）
#     剥掉标记后读起来是**正常散文**  401  （98.5%）
#     剥掉标记后是公式/符号堆          6
#
#   例（实测样本）：
#     `\x00{CbE (k)}b, {CuH (k)}u\n\n\x01 defined in (34)–(35). With Ci(θk) ≜…`
#     ⇒ 剥掉标记后是一段**通顺的正文**。
#
# ⚖⚠ **所以「见到 C0 控制字符就算公式区 ⇒ 不可读」是误杀正文**：
#   全库含 C0 的块有 **87,049（7.97%）**，而它们**剥掉标记就是好内容**。
#   ⇒ 正确处置是**剥掉标记再判 / 再显示**，不是剔块。
#   ⚖ 账本里早就写着「MATHMARK = 好内容，只是带了抽取痕迹」——
#     **是产品没跟上那个更正**（`classify_chunk` 还在按标记的有无判「不可读」）。
#
# ## 本文件钉住的
#
# ① 剥标记后仍是正文的块 ⇒ **不是**不可读（不得回退成旧口径）
# ② 整块只有标记的块 ⇒ 才是「公式区残片」
# ③ 「整块就是一行小节标题」判得准（真标题认得出、图形残留认不出、
#    **带正文的块不算**、短的真句子不算）
# ④ 混块（正文 + 引文尾巴）**不可**被当成不可引用（真库 842 块 / 70.8 万字正文）
#
# ## 尺子住在产品之外？
#
# ⚖ 这里**故意调产品自己的判据** —— 因为问的是「产品**现在**认为哪些块可读」
#   （与 `scripts/probes/probe_readable_exposure.py` 同一个口径）。
#   ⇒ 结论要这么读：「按产品自己的判据，N 块不可引用」。
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚠⚠ 只在**模块级**导入**改动之前就存在**的那些符号
#   （`is_unquotable` / `looks_like_heading_fragment` / `strip_extraction_marks`
#   是 2026-10-21 新加的 ⇒ 用惰性导入，见 `_new_api`）。
from core.chunk_quality import (  # noqa: E402
    KIND_BODY, KIND_DEBRIS, KIND_EMPTY, KIND_MATH, KIND_REFERENCE,
    classify_chunk)


def _new_api():
    """取产品**新增**的那几个判据（2026-10-21 加）。

    ## ⚠⚠ 为什么用**惰性导入**而不是模块级导入

    ⚖ 模块级导入会让本文件在**改动之前**的代码上**收集期就 ImportError**
      ⇒ 那只能证明「新函数不存在」，**证不了「旧行为是错的」**
      ⇒ 而「旧行为是错的」才是这一份存在的理由。
    ⚖⇒ 这里惰性导入 ⇒ 改动前的代码上，本文件**能正常收集**，
      那些**只用旧 API**（`classify_chunk`）的断言会以
      **断言失败**变红（而不是收集期报错）⇒ 这才是「先红后绿」的证据。
    """
    from core.chunk_quality import (is_unquotable, looks_like_heading_fragment,
                                    strip_extraction_marks)
    return is_unquotable, looks_like_heading_fragment, strip_extraction_marks


# ── ① 剥标记后仍是正文的块：**不得**被判成不可读 ──────────────────

#: 真库里那一批块的**原样**（实测样本，含成对标记）
MARKED_PROSE = (
    "\x00{CbE (k)}b, {CuH (k)}u\n\n\x01 defined in (34)–(35). "
    "With Ci(θk) ≜\n\nE[Ci(k)] denoting the expected violation of "
    "constraint i under the policy θk deployed in episode k, the "
    "Lagrangian is\n\nL(θ, μ) = J(θ) − μ⊤C(θ), (40) where J(θ) = "
    "Eπθ [PT −1\n\n> t=0\n\nrt] is the expected return under the adopted "
    "per-slot reward."
)


def test_带标记的正文_分类仍是公式区():
    """⚠⚠ **「分类」与「能不能被引用」是两件事** —— 这一条钉住前者。

    ⚖ `classify_chunk` 回答「这个块**是什么**」⇒ 块里**含公式区**就标 `math`
      （面板腿据此说「命中在公式区」并**另给一段可读正文**
      —— `tests/app/backend/test_papers_hit_blocks.py` 钉着这一条）。
    ⚖⚠ 曾试过把它改成「先剥标记再判」⇒ ⛔ **那是错的**：
      面板腿的 `_hit_contexts` 用的正是 `classify_chunk(...) != KIND_BODY`
      ⇒ 改了之后那批块被当不可读而丢掉（**8% 的块**）。

    ⚖ 真正要改的是**能不能被引用** ⇒ 见下一条（`is_unquotable`）。
    ⚖ 这条**只用旧 API** ⇒ 它是**回归守卫**（改动前后都绿）。
    """
    assert classify_chunk(MARKED_PROSE) == KIND_MATH, (
        "带抽取标记的块应标成「公式区」（它**含**公式区）⇒ 分类与"
        "「能不能被引用」是**两件事**，别混")


def test_带标记的正文_不是不可引用():
    """⚠⚠⚠ **D14 的落点**：判「能不能被引用」要**按剥完的内容判**。

    ⚖ D14 实测（真库 1,091,555 块）：以 `\x00` 开头的 **407** 块里，
      **401 块（98.5%）剥掉标记后是正常散文**（闭标记在**同一块**里）
      ⇒ 「见到标记就判不可引用」是**误杀正文**。
    ⚖ 剔了等于扔掉 7.97% 的块里的大部分**好内容**。
    """
    is_unquotable, _hlf, _sem = _new_api()
    assert not is_unquotable(MARKED_PROSE), (
        "带标记但剥完是正常正文的块被判成不可引用 ⇒ 会误杀好内容")


def test_剥标记不丢内容():
    """⚖ 剥掉的**只是标记**，内容一个字不少。"""
    _iu, _hlf, strip_extraction_marks = _new_api()
    stripped = strip_extraction_marks(MARKED_PROSE)
    assert "\x00" not in stripped and "\x01" not in stripped
    assert "defined in (34)–(35)" in stripped
    assert "L(θ, μ) = J(θ)" in stripped
    # 幂等：剥两次与剥一次一样
    assert strip_extraction_marks(stripped) == stripped


def test_整块只有标记_才是公式区残片():
    """⚖ 整块剥完**什么都不剩** ⇒ 那才是真的「只剩公式区标记」。"""
    is_unquotable, _hlf, _sem = _new_api()
    only_marks = "\x00\x01\x02\x03"
    assert classify_chunk(only_marks) == KIND_MATH
    assert is_unquotable(only_marks)


def test_空块是空的():
    is_unquotable, _hlf, _sem = _new_api()
    assert classify_chunk("   ") == KIND_EMPTY
    assert is_unquotable("")
    assert is_unquotable("   ")


# ── ② 「整块就是一行小节标题」判得准 ───────────────────────────────


def test_编号标题_认得出():
    _iu, looks_like_heading_fragment, _sem = _new_api()
    for t in ("2. Related Work", "3. Method", "4.1. Experimental Setup",
              "1 Introduction", "5. Results"):
        assert looks_like_heading_fragment(t), "%r 应当认成标题碎片" % t


def test_具名小节_认得出():
    _iu, looks_like_heading_fragment, _sem = _new_api()
    for t in ("Method", "Introduction", "Abstract", "Related Work",
              "References", "摘要", "引言", "结论"):
        assert looks_like_heading_fragment(t), "%r 应当认成标题碎片" % t


def test_markdown标题_认得出():
    _iu, looks_like_heading_fragment, _sem = _new_api()
    for t in ("## 2 Preliminary", "# References", "### Method"):
        assert looks_like_heading_fragment(t), "%r 应当认成标题碎片" % t


def test_带句点的真标题_认得出():
    """⚠⚠ 这一条钉住 `SECTION_RE` 的一个**已知缺口**。

    ⚖ `SECTION_RE` 的标题尾巴字符类 `[A-Za-z \\t\\-:'/]{2,60}` **不含 `.`**
      ⇒ 「B.3 Inverse Context Reconstruction.」**匹配不上**
      ⇒ 而真库里这种带句点的真标题**确实存在**（实测抽样里就有）
      ⇒ 所以判据必须**先 rstrip 掉句尾标点**再匹配。
    """
    _iu, looks_like_heading_fragment, _sem = _new_api()
    assert looks_like_heading_fragment("B.3 Inverse Context Reconstruction.")
    assert looks_like_heading_fragment("Conclusion.")


def test_图形残留_不认成标题():
    """⚖ 脏名闸（`is_plausible_section_name`）必须挡住图形残留。

    ⚖ 真库实测的脏名：`'0,'` 104 块 / `'100%'` 37 块 / `'∑'` 202 块。
    ⇒ 这些块**不是**标题（是坐标刻度/表格残留）⇒ 不该被「标题碎片」这一档
      单独处理（它们的处置是另一档）。
    """
    _iu, looks_like_heading_fragment, _sem = _new_api()
    for t in ("0,", "100%", "∑", "+", "1 −"):
        assert not looks_like_heading_fragment(t), "%r 不该认成标题碎片" % t


def test_带正文的块_不是标题碎片():
    """⚖ 「以标题开头的正文段」**是正文**，不是碎片。"""
    _iu, looks_like_heading_fragment, _sem = _new_api()
    t = "3. Method\n\nWe propose a routing mechanism for sparse retrieval."
    assert not looks_like_heading_fragment(t)
    assert classify_chunk(t) == KIND_BODY


def test_短的真句子_不是标题碎片():
    """⚖ 「太短」那一档**故意不**进 `is_unquotable` ⇒ 短句子仍能引用。

    ⚖ 账本实测：`<40 字`（非标题）的 15,043 块里有 1,588（10.6%）
      读起来像完整句子 ⇒ 一刀切会误伤它们。

    ⚠⚠ **样例必须真的短于 `SHORT_CHARS`（40）**：
      拿一句 40 字以上的句子来测 ⇒ 「把太短那一档塞进闸门」的变异
      **咬不到它**（那句话本来就不短）⇒ 那条变异会**假装有牙口**。
      ⇒ 这里用 29 字的那句，变异 M6 就能真的把它抓红。
    """
    is_unquotable, looks_like_heading_fragment, _sem = _new_api()
    t = "We reach 76.1% on ImageNet."          # 29 字 ⇒ 短，但**是句子**
    assert len(t) < 40, "样例必须短于 SHORT_CHARS，否则变异 M6 咬不到它"
    assert not looks_like_heading_fragment(t)
    assert not is_unquotable(t), "短的真句子被当成不可引用 ⇒ 误伤正文"
    # ⚖ 长的那一句也一样能引用（两条都钉住，别只钉短的）
    t2 = "We evaluate on ImageNet and reach 76.1% on the sparserouting benchmark."
    assert not is_unquotable(t2), "完整句子被当成不可引用 ⇒ 误伤正文"


def test_多行块_不是标题碎片():
    _iu, looks_like_heading_fragment, _sem = _new_api()
    t = "2. Related Work\n\nSeveral prior studies explore this setting."
    assert not looks_like_heading_fragment(t)


# ── ③ 混块（正文 + 引文尾巴）**不可**被当成不可引用 ─────────────────

#: 真库那种「前面是正文、后面接一条引文」的混块（真库 842 块 / 70.8 万字正文）
MIXED_BLOCK = (
    "We follow the standard protocol and report the mean over five seeds. "
    "Prior work has explored this setting extensively.\n\n"
    "Zhang, Q. and Li, M. Robust routing for sparse retrievers. In Proceedings "
    "of NeurIPS, 2020.\n\nWang, L. and Chen, H. Sparse attention revisited. "
    "In Proceedings of ICML, 2021."
)


def test_混块_不是不可引用():
    """⚖⚠ 这条钉住「不误杀 70.8 万字正文」。

    ⚖ `is_readable(混块)` = **False**（分类是 reference）——
      那是**分类**，面板腿用它挑「可读的 context」。
    ⚖ `is_unquotable(混块)` = **False**（它有正文）——
      聊天腿的闸门**只**剔「没有正文可引」的块。
    ⇒ 两者对混块给出**相反**的答案，**不能混用**。
    """
    is_unquotable, _hlf, _sem = _new_api()
    assert classify_chunk(MIXED_BLOCK) == KIND_REFERENCE
    assert not is_unquotable(MIXED_BLOCK), (
        "混块被判成不可引用 ⇒ 聊天腿会剔掉它里面的正文")


def test_纯引文块_不归这一档管():
    """⚖ 参考文献由 `dropped_refs` / `dropped_cites` 两档管。

    ⚖ 纯引文块**不是**「没有可引正文」那一档（它在引文那一档）
      ⇒ 混在一起会让三档计数互相污染。
    """
    is_unquotable, _hlf, _sem = _new_api()
    pure = ("Zhang, Q. and Li, M. Robust routing for sparse retrievers. "
            "In Proceedings of NeurIPS, 2020.\n\n"
            "Wang, L. and Chen, H. Sparse attention revisited. "
            "In Proceedings of ICML, 2021.")
    assert classify_chunk(pure) == KIND_REFERENCE
    assert not is_unquotable(pure), (
        "纯引文块被算进「不可引用」⇒ 与引文那两档的计数重叠了")


# ── ④ 短块的分类没被改坏 ───────────────────────────────────────────


def test_短块仍然判残片():
    """⚖⚠ **2026-10-22 第三十二轮（D16）**：老的 `short` 一档**拆成两档**
    ⇒ 「整块就是一行标题」是 `heading`，「太短但不是一行标题」是 `debris`。

    ⚖ `tiny`（4 字、单行、**不是**标题）⇒ **残片**。
    ⚖ 拆分**只动展示**（前端标签）⇒ 「哪些块是正文」**一个都没变**
    ⇒ 详细的不变式在 `tests/core/test_chunk_quality_kinds.py`。
    """
    t = "tiny"
    assert classify_chunk(t) == KIND_DEBRIS
