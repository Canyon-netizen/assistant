"""中文小节名提问——实测 88% 零命中，全部退回开篇。

## 起因

读论文时最常问的就是「它的实验设置是什么」「相关工作讲了什么」。
实测（2026-10-03，只读真库）8 篇有 `Experimental Setup` 的论文 ×
6 个中文提问，**48 次里 42 次（88%）零命中**：

    它的实验设置是什么 → 〔开篇〕      它的局限性在哪   → 〔开篇〕
    实验是怎么做的     → 〔开篇〕      结论是什么     → 〔开篇〕
    相关工作讲了什么   → 〔开篇〕      用了什么数据集   → 〔开篇〕

零命中 ⇒ `scoped_fallback` 退回开篇 ⇒ 界面给的是 Abstract/Introduction，
用户问实验设置、拿到的是标题和引言。

根因与「引用��工作拿不到」同型：术语表里只有**技术术语**
（注意力机制、强化学习…），**没有一个「小节名」**。
而真库里小节名是高度规整的（实测 11115 个不同小节名）：

    References 4086   Introduction 2392   Conclusion 1578
    Related Work 1152  Experiments 1113   Method 775
    Experimental Setup 316   Limitations 153

**数据在、载荷对、投递缺** —— 与本项目这一串缺陷同一族。

## 为什么按精度上限收，而不是「都加上试试」

同一批候选的实测（14 篇 × top-4 精度）：

    实验        12/14 命中，精度 0.48   ← 收
    相关工作     13/14 命中，精度 0.48   ← 收
    实验设置     10/14 命中，精度 0.41   ← 收
    结论        12/14 命中，精度 0.27   ← 不收
    结果         5/14 命中，精度 0.14   ← 不收
    方法         4/14 命中，精度 0.12   ← 不收
    局限性/数据集/贡献/基线/消融实验/讨论
               0~2 命中，精度 ≤0.04      ← 不收

「方法」「贡献」在中文提问里出现频率最高，精度却是 0.12 / 0.00 ——
桥过去等于把整篇论文的段落随机塞进答案。用户拿到的回答会
「看起来有依据」而实际答非所问，**那比老实退回开篇坏得多**。

所以本文件同时守两件事：达标的**必须能问出口**，
不达标的**必须仍然拒绝**（不要为了命中率牺牲精度）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research import arxiv_search as A  # noqa: E402


# ── 1. 达标的必须能问出口 ─────────────────────────────────────────

@pytest.mark.parametrize("q,en", [
    ("它的实验设置是什么", "experimental setup"),
    ("实验是怎么做的", "experiment"),
    ("相关工作讲了什么", "related work"),
    ("这篇的相关工作呢", "related work"),
    ("这篇的实验", "experiment"),
    ("实验部分", "experiment"),
])
def test_达标的小节名能桥出去(q, en):
    got = A._rewrite_zh_to_en(q)[0]
    assert got == en, f"{q!r} → {got!r}，应为 {en!r}"


# ── 2. 不达标的**必须仍然拒绝** ───────────────────────────────────
# 这一半比上一半更重要。上一轮「基线」1/12 命中、精度 0.02 就没收；
# 这次「方法」「贡献」在提问里出现频率最高、精度却是 0.12 / 0.00 ——
# 它们最容易被「顺手加上试试」骗进去。

@pytest.mark.parametrize("q", [
    "它的局限性在哪", "结论是什么", "作者用了什么方法",
    "这项工作的贡献是什么", "用了什么数据集", "有哪些 baseline",
    "这篇有哪些消融实验", "怎么做的",
])
def test_不达标的小节名不许桥(q):
    """桥过去等于随机塞段落 —— 答非所问但「看起来有依据」，比不回答更坏。"""
    assert A._rewrite_zh_to_en(q)[0] == "", (
        f"{q!r} 被桥到了 {A._rewrite_zh_to_en(q)[0]!r}，"
        f"但实测精度 ≤0.12 —— 别为了命中率牺牲精度")


# ── 3. 既有桥接不许被这轮改动带坏 ─────────────────────────────────

@pytest.mark.parametrize("q,en", [
    ("注意力机制", "attention mechanism"),
    ("帮我找几篇关于注意力机制的论文", "attention mechanism"),
    ("注意力机制怎么实现的", "attention mechanism"),
    ("强化学习", "reinforcement learning"),
    ("图神经网络", "graph neural network"),
    ("检索增强生成", "retrieval-augmented generation"),
    ("这篇引用了哪些工作", "references"),
    ("它的参考文献有哪些", "references"),
])
def test_既有桥接不变(q, en):
    assert A._rewrite_zh_to_en(q)[0] == en, f"{q!r} 的桥接被改坏了"


@pytest.mark.parametrize("q", [
    "可控生成", "大模型的可控生成", "帮我找几篇可控生成的论文",
])
def test_未识别语义仍然拒绝改写(q):
    """「宁可查不到也不要查错」这条不能被这轮放宽。"""
    assert A._rewrite_zh_to_en(q)[0] == "", f"{q!r} 不该被改写"


# ── 4. 词汇表的结构约束 ───────────────────────────────────────────

def test_语义词保护集合仍由术语表导出():
    """手写清单的话，加了词就得多改一处，改漏了那个词
    会「在表里却永远剥成空」——症状是整句返回空串，很难定位。"""
    assert A._ZH_SEMANTIC_KEEP == frozenset(A._ZH_EN_TERMS)


@pytest.mark.parametrize("w", ["这", "这篇", "那篇", "它", "该", "其", "此",
                                "别人", "讲", "说", "部分", "怎么", "如何"])
def test_虚词族都在filler表里(w):
    """剥完留下一个孤零零的虚词 ⇒ 被当成未识别检索语义 ⇒ **整句拒绝改写**。

    这一族原先整族都不在表里，而症状极隐蔽：术语替换是正确发生的，
    剩 `这篇 ` 交给残留检查，剥成「这」⇒ 空串。看起来像术语表的问题，
    其实洞在 filler。
    """
    assert w in A._ZH_FILLER, f"「{w}」不在 filler 表里 —— 整句会被它否掉"


def test_术语表没有为提高命中率而膨胀():
    """守住「只收实测达标」的纪律。

    `_ZH_EN_TERMS` 每一条都应当是**用户会问的检索概念**，
    而不是「碰巧能提高某个命中率」的词。这条不是洁癖 ——
    实测里 `方法` 4/14 命中、`贡献` 0/13，它们是提问里出现频率最高的词，
    正是最容易被顺手加进去的。
    """
    for w in ("方法", "贡献", "局限性", "结论", "结果", "讨论", "基线"):
        assert w not in A._ZH_EN_TERMS, (
            f"「{w}」在术语表里但实测精度 ≤0.27 —— 它会把无关段落塞进答案")


# ── 5. 真实库规模（只做记录，不做判据）────────────────────────────

def test_真库小节名确实是规整的():
    """⚠ 只读真库、只断言「有这些小节」，不写任何东西。

    这一条的作用是让「为什么不加『方法』」有据可查：
    小节名是有的（Method 775 篇），但提问桥不过去反而更糟。
    """
    import sqlite3
    from pathlib import Path as P
    db = ROOT / "memory_store" / "papers.db"
    if not db.is_file():
        pytest.skip("真库不在，跳过")
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        names = {r[0] for r in conn.execute(
            "SELECT DISTINCT section FROM chunks "
            "WHERE section IS NOT NULL AND section <> ''")}
    finally:
        conn.close()
    low = {n.strip().lower() for n in names}
    for want in ("references", "related work", "experimental setup",
                 "experiments", "conclusion", "method"):
        assert any(want in n for n in low), f"真库里没有「{want}」小节"
