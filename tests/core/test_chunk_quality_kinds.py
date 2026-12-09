"""「面板命中块那一档」的**分档契约**（2026-10-22 · 第三十二轮 · **D16**）。

## 这一份在钉什么

⚖ 账本 **D16**：面板命中块那一档的**标签贴错了** ——
「整块就是一行小节标题」与「太短（< 40 字）」**挤在同一档** ⇒ ⇒ 前端一律译成
「标题碎片」⇒ ⇒ 于是一张**表格残片**、一行**公式残骸**、一个**模板占位**，
都被说成「标题碎片」⇒ ⇒ **用户看到的分类是假的**。

⚖ 本轮把它拆成两档（**标签**改，**判决**一个字不动）：

| 档 | 是什么 | 前端标签 | 判决 |
|---|---|---|---|
| `heading` | **整块就是一行小节标题** | 标题碎片 | 不可引用（碎片里没有正文可引） |
| `debris` | **太短（< 40 字）但不是一行标题** | 残片 | ⚖ **仍按老尺子判**（见下） |

## ⚖⚠ 为什么**没有**「短句」这一档

⚖ 账本 D16 的处方说「拆成三档（**短句** / 标题碎片 / 残片）」。
⚖ **本轮实测：那第三档是空的。**

- 全库短档 **53,193** 块 ⇒ 「整块就是一行标题」**39,175**（73.6%）
  ⇒ 「太短但不是一行标题」**14,018**（26.3%）
- 那 14,018 里 **13,950 块是多行**（表格/公式/模板残渣）⇒ **单行的只有 68 块**（0.5%）
- 那 68 块**逐条读过**：全是**真标题**（`I. INTRODUCTION` / `Main Contributions` /
  `MANIPULATION BENCHMARK`）或**数字公式残片**（`23` / `predictor g`）
  ⇒ ⇒ **没有一条是「通顺的短句」** ⇒ ⇒ 「短句」档**建了也没有东西可放**
  ⇒ ⇒ 开一档只会在界面上多一个**永远不出现**的标签。

⚖ 复核入口：`scripts/probes/probe_short_label.py`（**入仓** ⇒ 别人能重算）。

## ⚖⚠ 为什么**判决**一个字都没动

⚖ 判决走 `is_unquotable`，分类走 `classify_chunk`，**两者共用**
`looks_like_heading_fragment` ⇒ ⇒ 动那个函数就会**连判决一起动**
⇒ ⇒ 本轮**原样复用**它 ⇒ ⇒ **判决结果逐条不变**（本文件钉住）。

⚖ 拆档**只动展示** ⇒ 「哪些块是正文」**一个都不许变**
⇒ ⇒ 面板那条「非正文命中 ⇒ 给就近正文」的闸门行为不变（它判的是 `kind != KIND_BODY`）。

⚖ 另有一层：**同一把尺子不许分家** ⇒ 若为了抓那 68 条真标题而**放宽**标题判据，
分类侧与判决侧就会对同一块给出相反结论 ⇒ ⇒ 那是 D16 里记着的**第二例病**
（`math` 档说「不是正文段」、`is_unquotable` 说「可引用」）⇒ ⇒ **不做**。
"""
from __future__ import annotations

from core.chunk_quality import (
    KIND_BODY,
    KIND_DEBRIS,
    KIND_EMPTY,
    KIND_HEADING,
    KIND_MATH,
    KIND_REFERENCE,
    classify_chunk,
    is_readable,
    is_unquotable,
    looks_like_heading_fragment,
)

#: **档名集合就是接口**（面板把 `kind` 直接翻成中文标签）⇒ 少一档就掉进「未标注」
已知档名 = frozenset({
    KIND_BODY, KIND_MATH, KIND_HEADING, KIND_DEBRIS, KIND_REFERENCE, KIND_EMPTY,
})

#: (文本, 期望档, 说明) —— 全部**取自真库**（块 id 见说明）
样本 = [
    # ── 标题碎片：整块就是一行标题 ──
    ("3. Method", KIND_HEADING, "真库 591041 · 编号小节标题"),
    ("## 2 Preliminary", KIND_HEADING, "真库 · markdown 标题"),
    ("Abstract", KIND_HEADING, "真库 · 裸小节名"),
    ("1 Introduction", KIND_HEADING, "真库 · 编号 + 标题名"),
    # ── 残片：太短但不是一行标题 ──
    ("9.0 kbps\n9\n900\n92.64±3.83\nEncodec", KIND_DEBRIS, "真库 971534 · 表格/数值残片"),
    ("2 log\nPD(ℓ)\n+,j(xj)\nPD(ℓ)\n−,j(xj)\n+\n1", KIND_DEBRIS, "真库 853489 · 公式残骸"),
    ("### Instruction:\n{instruction}", KIND_DEBRIS, "真库 261258 · 模板占位"),
    ("# Global Scene\nConfiguration\n…..", KIND_DEBRIS, "真库 73090 · 标题 + 残渣"),
    ("tiny", KIND_DEBRIS, "真库 · 单字"),
    ("We reach 76.1% on ImageNet.", KIND_DEBRIS, "真库 · **短真句子**（不是标题）"),
]


# ═════════════ ① 分类：两档各自的形状 ═════════════


def test_整块一行标题_判标题碎片():
    """⚖ 「标题碎片」**只**给整块就是一行标题的块。"""
    for text, 说明 in (
        ("3. Method", "编号小节标题"),
        ("## 2 Preliminary", "markdown 标题"),
        ("Abstract", "裸小节名"),
        ("1 Introduction", "编号 + 标题名"),
    ):
        assert classify_chunk(text) == KIND_HEADING, "%s：%r" % (说明, text)
        assert looks_like_heading_fragment(text.strip()), (
            "⚖ 判决侧用的那个判据说它**不是**标题碎片 ⇒ ⇒ 分类与判决分家了：%r" % text)


def test_太短但不是一行标题_判残片():
    """⚖ 「残片」给**太短（< 40 字）**且**不是**一行标题的块。

    ⚖⚠ 真实形状（真库）：表格残片 / 公式残骸 / 模板占位 / 标题+残渣。
    """
    for text, 说明 in (
        ("9.0 kbps\n9\n900\n92.64±3.83\nEncodec", "表格/数值残片"),
        ("2 log\nPD(ℓ)\n+,j(xj)\nPD(ℓ)\n−,j(xj)\n+\n1", "公式残骸"),
        ("### Instruction:\n{instruction}", "模板占位"),
        ("# Global Scene\nConfiguration\n…..", "标题 + 残渣"),
        ("tiny", "单字"),
    ):
        assert classify_chunk(text) == KIND_DEBRIS, "%s：%r" % (说明, text)
        assert not looks_like_heading_fragment(text.strip()), (
            "⚖ 判决侧用的那个判据说它**是**标题碎片 ⇒ ⇒ 分类与判决分家了：%r" % text)


def test_短真句子_判残片_但仍可引用():
    """⚖⚠ **同一块，两把事实**（面板要把它们分开显示）：

    · **分类**（是什么）⇒ 残片（它是「太短」那一档，**不是**标题碎片）
    · **判决**（能不能引）⇒ ⚖ **仍按老尺子** ⇒ **可引用**

    ⚖ 账本第十二轮就定下这条：**「太短」不作为「不可引用」的理由**
    ⇒ ⇒ 拆档**不许**把它变成理由 ⇒ ⇒ 这条钉住。
    """
    t = "We reach 76.1% on ImageNet."
    assert classify_chunk(t) == KIND_DEBRIS, t
    assert not is_unquotable(t), (
        "拆档把「太短」变成了「不可引用」的理由 ⇒ ⇒ 与第十二轮定的口径相反")
    assert is_readable(t) is False, "残片不是正文段 ⇒ 不该算「能直接读」"


# ═════════════ ② 不变式：拆档只动展示 ═════════════


def test_拆档不许改变哪些块是正文():
    """⚖⚠ **本轮最要紧的不变式**。

    ⚖ 拆档前：`is_readable(t)` ⟺ `len(t.strip()) ≥ 40` 且不是公式区、不是引文、不是标题碎片。
    ⚖ 拆档后：**必须逐条相同** ⇒ ⇒ 面板那条「非正文命中 ⇒ 给就近正文」的闸门行为不变。
    """
    正文样本 = [
        ("We propose a novel framework for multi-agent reinforcement learning. "
         "Experiments on three benchmarks show consistent gains over baselines.",
         "正常正文段"),
        ("2.2. Offline Reinforcement Learning\nStandard reinforcement learning "
         "(online) and offline variants differ in the data they consume.",
         "编号小节 + 正文"),
        ("## Adam Štafa, Santeri Heiskanen\n\nKeywords: Reinforcement learning.",
         "markdown 标题 + 作者 + 关键词"),
    ]
    非正文样本 = [
        ("3. Method", "整块标题碎片"),
        ("9.0 kbps\n9\n900\n92.64±3.83\nEncodec", "表格残片"),
        ("2 log\nPD(ℓ)\n+,j(xj)\nPD(ℓ)\n−,j(xj)\n+\n1", "公式残骸"),
        ("tiny", "单字"),
    ]
    for t, 说明 in 正文样本:
        assert is_readable(t) is True, "正文样本被判成不可读：%s（%r）" % (说明, t)
    for t, 说明 in 非正文样本:
        assert is_readable(t) is False, "非正文样本被判成可读：%s（%r）" % (说明, t)


def test_拆档不许改变判决():
    """⚖⚠ **判决侧一个字都不许动**。

    ⚖ `is_unquotable` 与 `classify_chunk` **共用** `looks_like_heading_fragment`
    ⇒ ⇒ 动那个函数就会连判决一起动 ⇒ ⇒ 本轮**原样复用**它
    ⇒ ⇒ 这里把判决结果**逐条钉住**。
    """
    # ⚖ 老尺子（第十二轮定下）：**空块**与**公式区标记**不可引用；
    # **整块就是一行标题**也**不可引用**（碎片里没有正文可引）
    assert is_unquotable("3. Method") is True, (
        "整块就是一行标题 ⇒ 碎片里没有正文可引 ⇒ 不可引用")
    assert is_unquotable("") is True
    # ⚖ **整块只有抽取标记** ⇒ 剥完没剩 ⇒ 不可引用
    assert is_unquotable("\x00\x01\x02\x03") is True
    # ⚖⚠ **D14 那条规矩**：带 C0 标记但**剥完是散文** ⇒ **可引用**
    #   （真库实测：407 块里 401 块剥完是正常散文 ⇒ 不许因为「块里有 \x00」就剔掉）
    assert is_unquotable("formulation:\nyt ∼softmax [(1 + α) logitθ (yt | v, x, y<t)\x00") is False
    # ⚖ 「太短」**不是**不可引用的理由（第十二轮定的口径）
    assert is_unquotable("We reach 76.1% on ImageNet.") is False
    # ⚖ 纯引文**不是**「不可引用」—— 它由另外两档管（`dropped_refs` / `dropped_cites`）
    assert is_unquotable("In Proceedings of NeurIPS, 2020.\n\n"
                         "Wang, L. and Chen, H. Sparse attention revisited. "
                         "In Proceedings of ICML, 2021.") is False


def test_分类结果永远落在已知档名里():
    """⚖ **档名集合就是接口** ⇒ 分类**不许**吐出前端不认识的档。"""
    for text, _期望, _说明 in 样本:
        kind = classify_chunk(text)
        assert kind in 已知档名, "吐出了未知档 %r（文本 %r）" % (kind, text)
    # ⚖ 边界：空块、纯引文、公式区
    assert classify_chunk("") in 已知档名
    assert classify_chunk("In Proceedings of NeurIPS, 2020.") in 已知档名
    assert classify_chunk("formulation:\nyt ∼softmax [(1 + α) logitθ (yt | v, x, y<t)") \
        in 已知档名


def test_档名集合里没有旧的_short():
    """⚖⚠ **改名必须被抓出来**：前端的中文标签表是**按档名**建的
    ⇒ ⇒ 旧的 `short` 若还在用 ⇒ 前端会掉进「未标注」⇒ ⇒ 用户看到没有分类。
    ⇒ ⇒ 这里钉住：**旧名不许复现**。
    """
    import core.chunk_quality as cq
    assert not hasattr(cq, "KIND_SHORT"), (
        "旧的 `KIND_SHORT` 还在 ⇒ 新旧两套档名并存 ⇒ 将来必然漂移")
    assert "short" not in {KIND_BODY, KIND_MATH, KIND_HEADING, KIND_DEBRIS,
                           KIND_REFERENCE, KIND_EMPTY}
