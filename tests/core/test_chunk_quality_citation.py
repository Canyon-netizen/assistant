"""②「搜到了什么」：**内容侧**的引文条目判据（core 层的单元判据）。

## 为什么要有这一层

⚠⚠ 2026-10-20 实测（真库 6.5 GB / 面板 3 查询 × 20 篇 = 60 条命中）：
**7 条（11.7%）的命中块正文其实是参考文献条目**，而产品把它们标成了 `body`
⇒ 用户在卡片上读到的是一条文献清单，不是能引用的正文段落。

⚖ 成因：面板的「只留正文」过滤**只按小节名**判
（`app/backend/library.py::_FTS_BODY_GUARD` → `assistant_ref_section(c.section)`），
⛔ **不看正文本身**。于是两种漏法都成立：

| 漏法 | 现象 | 真库实例 |
|---|---|---|
| ① References 标题没被认出来 | 整段文献列表**继承上一节的名字** | 小节名 `'7 Discussion'`，正文是 NeurIPS 2018 的一条引文 |
| ② 文献列表被切成「每条一个标题」 | 小节名是**被引论文的标题** | 小节名 `'exploration: A study of count-based exploration for'`，正文是 `Zhang, Q., Fang, X., …` |

⚖⚠ **2026-10-20 修正一笔自己的账**：上一笔提交（`cdc6de92`）的真库守卫写着
「命中里没有参考段」并且**全绿** ⇒ 那是**用产品自己的尺子量产品自己**
（`classify_chunk` 判 `KIND_REFERENCE` ⇒ 而它当时也只认小节名）
⇒ **看不见上面这两种漏法**。⇒ 这正是「尺子自证 ⇒ 测的是自洽不是正确」那条。

## 判据口径

⚖ **「这一块正文是引文条目」** = 块正文里出现 **≥ 2 处**「`大写词, 空格 大写字母.`」
的形状（`Zhang, Q.` / `Nachum, S.` / `Fujimoto, D.`）。
⚖ 这是**参考文献条目的签名形状**：作者姓 + 首字母。
⚖ **不依赖小节名** ⇒ 上面两种漏法都盖得住。

⚖⚠ **为什么阈值是 2 而不是 1**：正文里引一句先例
（`as shown by Vaswani et al., 2017`）也含一个这样的形状 ⇒ 只认 1 个会误杀真文。
⚖ 实测（真库 60 条命中）：判据命中 **7/7** 条真引文，**0** 条误伤正文。

⚖⚠ **误伤面（全库量过）**：全库 1,091,555 块里，本判据命中 58,055 块（5.3%），
其中 **55,923 块本来就在参考文献小节里**（过滤没变），
剩下 **2,132 块（0.20%）** 在非参考段里 —— 抽样逐条看过，**绝大多数是真引文**
（它们就是上面那两种漏法），**误伤真文是个位数**。
"""
from __future__ import annotations

import sys
from fnmatch import fnmatchcase
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.chunk_quality import (  # noqa: E402
    CITATION_PREFILTER_GLOB, KIND_BODY, KIND_REFERENCE, classify_chunk,
    looks_like_citation,
)

#: 真实命中块里那两条漏网（真库实测，原样照抄，不做美化）
LEAK_NEURIPS = (
    "Neural Information Processing Systems , 2018. O. Nachum, S. Gu, H. Lee, "
    "and S. Levine. Near-Optimal Representation Learning for Hierarchical "
    "Reinforcement Learning. In International Conference on Learning "
    "Representations, 2018."
)
LEAK_ZHANG = (
    "Zhang, Q., Fang, X., Xu, K., Zhao, W., Li, H., and Zhao, D.\n"
    "High-quality synthetic data is efficient for model-based\n"
    "offline reinforcement learning. In IJCNN, 2024."
)


def test_内容侧判据_认出真库那两条漏网() -> None:
    """⚠ 这两条是**真库实测**的原样文本 ⇒ 判据必须认出它们。"""
    assert looks_like_citation(LEAK_NEURIPS), "没认出 NeurIPS 那条引文"
    assert looks_like_citation(LEAK_ZHANG), "没认出 Zhang 那条引文"


def test_内容侧判据_正文引一句先例不算引文条目() -> None:
    """⚠ 阈值是 2 的理由：只引一句先例是**真文**，不能杀。"""
    text = ("A central component of transformer-based models (Vaswani et al., 2017) "
            "is the attention mechanism, which enables the modelling of long-range "
            "dependencies between sequences.")
    assert not looks_like_citation(text)
    assert classify_chunk(text, "1. Introduction") == KIND_BODY


def test_内容侧判据_普通正文不算引文条目() -> None:
    text = ("The proposed method reduces the sample complexity from O(1/sqrt(n)) "
            "to O(1/n) under mild regularity conditions, and we verify this "
            "empirically across three benchmark suites.")
    assert not looks_like_citation(text)
    assert classify_chunk(text, "3. Method") == KIND_BODY


def test_分类_小节名普通但正文是引文条目_判成参考段() -> None:
    """★ 这就是漏法①：References 标题没被认出来，文献列表继承了上一节的名字。"""
    assert classify_chunk(LEAK_NEURIPS, "7 Discussion") == KIND_REFERENCE


def test_分类_小节名是被引论文标题_判成参考段() -> None:
    """★ 这就是漏法②：文献列表被切成「每条一个标题」。"""
    assert classify_chunk(
        LEAK_ZHANG,
        "exploration: A study of count-based exploration for") == KIND_REFERENCE


def test_分类_小节名是参考段_仍然是参考段() -> None:
    """⚠ 旧口径不能被新判据挤掉。"""
    assert classify_chunk("Bunch of citations here.", "References") == KIND_REFERENCE


def test_分类_正文是引文条目但只有一个作者对_仍是正文() -> None:
    """⚠ 阈值 2 的另一面：一个作者对**不足以**判成引文条目。"""
    text = ("Following Vaswani et al., we use a multi-head architecture with eight "
            "attention heads and a residual connection around every sublayer.")
    assert not looks_like_citation(text)
    assert classify_chunk(text, "3. Method") == KIND_BODY


def test_判据_空块与None_不炸() -> None:
    assert not looks_like_citation("")
    assert not looks_like_citation(None)  # type: ignore[arg-type]


def test_预筛条件必须是判据的超集() -> None:
    """★ 两份口径不许各自漂：SQL 侧的 GLOB 预筛**必须**是判据的**超集**。

    ⚖ 为什么这条重要：面板检索的过滤是
    `c.text NOT GLOB '<预筛>' OR assistant_cite(c.text) = 0`
    ⇒ **预筛漏掉的行，判据永远看不到它** ⇒ 两份口径一旦漂，判据会静默失效。
    ⚖ SQLite 的 GLOB 与 Python 的 `fnmatchcase` 同语义（`*` / `?` / `[...]`，
      大小写敏感）⇒ 可以直接对照。
    """
    samples = [
        LEAK_NEURIPS, LEAK_ZHANG,
        "Zhang, Q. and Fang, X. wrote it.",
        "A. Smith, B. Jones, C. Brown et al. 2020.",
        "We follow Vaswani et al., 2017, and Vaswani, A. in the appendix.",
        "Some text without any author pairs at all, just prose.",
        "",
        "单字, 逗号, 后面跟大写, 再一个句点. 再来一次, X. 结束.",
    ]
    for text in samples:
        if looks_like_citation(text):
            assert fnmatchcase(text, CITATION_PREFILTER_GLOB), (
                "判据说这是引文条目，但 GLOB 预筛选不中它 ⇒ 预筛不是超集 ⇒ "
                "两份口径漂了，判据会静默失效：%r" % text[:80])
