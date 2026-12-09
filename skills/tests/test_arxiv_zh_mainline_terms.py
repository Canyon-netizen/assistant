"""中文→英文检索桥接：主线术语必须能翻译（2026-10-06）。

**病根**：`_ZH_EN_TERMS` 缺词时，`_rewrite_zh_to_en` 把它们当「残留中文」
判掉并返回 `('', hits)` —— 整条查询作废。症状是「搜不到」，
而库里其实有几百篇相关的英文论文。

**实测症状**（补表前）：
    '用激活向量控制大模型行为' → ('', ['大模型'])
    '激活向量'                  → ('', [])

用户按自己的研究方向提问，检索式却整个消失 —— 而这类查询**本来就是
检索式**，不是自然语言句子。

**收录标准（沿用本文件既有的"只加无歧义的"）**：每个词翻译后在
4000 篇真实标题上量命中占比，≤0.9% 才收。裸词一律不收（实测裸
`control` 2.2% ��— 会把控制理论文献捞回来）。
"""
import pytest

from skills.research.arxiv_search import _rewrite_zh_to_en


# —— 主线：LLM 激活向量控制 ——

@pytest.mark.parametrize("zh,en", [
    ("激活向量", "activation steering"),
    ("表征学习", "representation learning"),
    ("检索增强", "retrieval-augmented"),
    ("世界模型", "world model"),
    ("奖励模型", "reward model"),
    ("测试时扩展", "test-time scaling"),
    ("长程任务", "long-horizon"),
    ("价值观", "value-based alignment"),
    ("可控性", "controllability"),
    ("行为控制", "behavior control"),
])
def test_mainline_terms_translate(zh, en):
    q, hits = _rewrite_zh_to_en(zh)
    assert q, f"「{zh}」翻译成空 ⇒ 整条查询作废（实测症状：搜不到）"
    assert en in q, f"「{zh}」→ {q!r}，不含 {en!r}"
    assert zh in hits, f"「{zh}」应记为命中术语，实得 {hits}"


def test_bare_control_is_deliberately_not_translated():
    """⚠ 刻意**不加**裸「控制」。

    实测 4000 篇真实标题里裸 `control` 命中 89 篇（2.2%）——
    会把控制理论 / 电机控制 / 机器人控制的文献一起捞回来。
    这与「注意力」不加是同一条标准：裸词语义太散，是噪音不是桥接。
    """
    q, _ = _rewrite_zh_to_en("控制")
    assert q == "", "裸「控制」不该被翻译（实测 2.2% 污染）"


def test_activation_function_not_broken_by_activation_vector():
    """⚠ 「激活函数 → relu」已在表里；加「激活向量」不得吃掉它。

    替换按长词优先，两个词长度相同（4 字），
    排序稳定性决定谁先 —— 判据钉住「都还在」。
    """
    q1, h1 = _rewrite_zh_to_en("激活函数")
    assert q1 == "relu", f"激活函数映射被破坏：{q1!r}"
    q2, h2 = _rewrite_zh_to_en("激活向量")
    assert q2 == "activation steering", f"激活向量映射错误：{q2!r}"


def test_negation_guard_still_holds():
    """⚠ 扩表不得破坏否定句守卫（2026-10-02 踩过：是非监督学习 → supervised learning）。"""
    q, hits = _rewrite_zh_to_en("是非监督学习的方法")
    assert q == "", f"否定句被误判成肯定：{q!r}"
    assert "监督学习" not in hits, f"否定处的术语不该计入命中：{hits}"


def test_no_adjacent_duplicate_words():
    """⚠ 两个不同的中文词可能映射到含同一英文词的短语 ⇒ 拼出重复。

    实测：`价值观对齐` → 价值观→value-based alignment、对齐→alignment
    ⇒ "value-based alignment alignment"。多数引擎能容忍，但它是
    查询串里的噪音，且会稀释 k-NN 检索的向量。
    """
    q, _ = _rewrite_zh_to_en("价值观对齐")
    words = q.split()
    for i in range(len(words) - 1):
        assert words[i] != words[i + 1], f"相邻重复词：{q!r}"


def test_natural_language_still_rejected():
    """⚠ 加了词不代表放宽闸门：自然语言句子仍必须退回 0 条。

    「可控性分析」里的「分析」是残留中文 ⇒ 整条拒绝 ——
    宁可 0 条，也不给语义残缺的检索式（那是在骗用户）。
    """
    q, hits = _rewrite_zh_to_en("可控性分析")
    assert q == "", f"含残留中文的句子不该被改写：{q!r}"
    assert "可控性" in hits, "但仍应报告它认出了哪个术语"