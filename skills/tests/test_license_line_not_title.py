#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""skills/tests/test_license_line_not_title.py —— 许可声明不许被当成论文标题。

# 起因：一次真实的 PDF 入库

arXiv:1706.03762（Attention Is All You Need）的 PDF 首页**第一行**是
NeurIPS 的 attribution notice，真标题在**第 4 行**：

    Provided proper attribution is provided, Google hereby grants permission
    to reproduce the tables and figures in this paper solely for use in
    journalistic or scholarly works.
    Attention Is All You Need          ← 真标题
    Ashish Vaswani*  Google Brain  avaswani@google.com

`_looks_like_title_line` 原本已经把页码、日期、`Abstract`/`arXiv` 前缀、
章节标题都排掉了，**唯独没排许可声明** ⇒ 抽出来的 title 是那一句许可正文。

# 为什么这不是"标题抽错"这么轻

它会一路落进 `papers.title`，于是**用户真正会看的三处**全是许可证正文：

    · 聊天消息里的来源卡标题（G-016 那个「首次价值闭环」的头部）
    · 论文库列表那一行
    · 检索结果 / `/api/papers` 的 title 字段

实测入库后 `papers.title` =
"Provided proper attribution is provided, Google hereby grants permission…"，
而 `title_source='text'`（**不是** filename 兜底）⇒ 看起来"抽取成功了"，
没有任何地方说得出它错了。

# 这类 PDF 非常普遍，不是孤例

arXiv 上的 NeurIPS / ACL / ICML / IEEE 版本**普遍**在首页第一行放版权块：
ACL 的 "Licensed under CC BY 4.0"、ACM 的 "Reprinted with permission"、
IEEE 的 "advance access"、Elsevier 的 "All rights reserved"。

# 判据的两个方向

① 许可声明必须被认出来（否则 bug 原样存在）
② **真标题不许被误伤** —— 这是本文件更重要的一半。判据用长度启发式
   很容易过 ① 而挂 ②：'Retrieval-Augmented Generation for
   Knowledge-Intensive NLP Tasks' 也是 60+ 字符的长标题。
   ⇒ 只用**法律/授权语汇**判，不用长度。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from skills.research.paper_summarizer import (  # noqa: E402
    _extract_authors_title,
    _looks_like_license_line,
    _looks_like_title_line,
)

# ═════════════ ① 许可声明必须被认出来 ═════════════

# 全部取自真实论文首页，不是编的
LICENSE_LINES = [
    # arXiv:1706.03762 首页第 1 行（NeurIPS attribution notice）
    "Provided proper attribution is provided, Google hereby grants permission "
    "to reproduce the tables and figures in this paper solely for use in "
    "journalistic or scholarly works.",
    # ACL 系列
    "Licensed under CC BY 4.0",
    "This work is licensed under a Creative Commons Attribution 4.0 License.",
    # ACM / IEEE
    "Reprinted with permission from the Association for the Advancement of "
    "Artificial Intelligence",
    "This is a pre-print version. Advance access publication date: January 2026",
    # Elsevier / Springer
    "All rights reserved.",
    "Copyright © 2026 Elsevier B.V. All rights reserved.",
    "© 2026 Springer Nature. All rights reserved.",
    "To appear in Proceedings of the 2026 Conference on Empirical Methods in "
    "Natural Language Processing",
]


def test_许可声明每一句都被认出来():
    miss = [l for l in LICENSE_LINES if not _looks_like_license_line(l)]
    assert not miss, "这几句许可声明没被认出来，仍会被当成标题：\n  - %s" % "\n  - ".join(miss)


def test_许可声明走不进标题判据():
    """端到端一层：`_looks_like_title_line` 必须先把它排掉。"""
    bad = [l for l in LICENSE_LINES if _looks_like_title_line(l)]
    assert not bad, "这些许可声明仍然被判成标题行：\n  - %s" % "\n  - ".join(bad)


# ═════════════ ② 真标题不许被误伤（更重要的一半） ═════════════

REAL_TITLES = [
    "Attention Is All You Need",
    "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks",
    "Language Models are Few-Shot Learners",
    "Deep Residual Learning for Image Recognition",
    "BERT: Pre-training of Deep Bidirectional Transformers for "
    "Language Understanding",
    "知识图谱构建综述",
    "基于强化学习的机器人导航",
    # 刻意带「长」与「冒号」的，看长度启发式会不会误伤
    "A Comprehensive Survey on Transfer Learning: Theory, Practice, and "
    "Open Problems",
]


def test_真标题一个都不许被当成许可声明():
    miss = [t for t in REAL_TITLES if _looks_like_license_line(t)]
    assert not miss, "这些真标题被误判成许可声明，抽取器会跳过它们：\n  - %s" % "\n  - ".join(miss)


def test_真标题仍然被当成标题行():
    """反退化：不能为了挡许可声明把标题判据改瘫。"""
    bad = [t for t in REAL_TITLES if not _looks_like_title_line(t)]
    assert not bad, "这些真标题不再被当成标题行了：\n  - %s" % "\n  - ".join(bad)


# ═════════════ ③ 真实场景回归 ═════════════

# arXiv:1706.03762 首页的真实前几行（PyMuPDF 抽出来的原样）
REAL_HEAD = (
    "Provided proper attribution is provided, Google hereby grants permission to\n"
    "reproduce the tables and figures in this paper solely for use in journalistic or\n"
    "scholarly works.\n"
    "Attention Is All You Need\n"
    "Ashish Vaswani∗\n"
    "Google Brain\n"
    "avaswani@google.com\n"
    "Noam Shazeer∗\n"
    "Google Brain\n"
    "noam@google.com\n"
)


def test_真PDF首页抽出来的标题是真标题():
    got = _extract_authors_title(REAL_HEAD) or {}
    assert got.get("title") == "Attention Is All You Need", \
        "抽出来的是 %r —— 修复前这里是那一句许可正文" % (got.get("title"),)


def test_没有许可声明时行为不变():
    """反退化守卫：把许可块去掉，标题照旧要抽到。

    少了这一条，一个「无脑把所有长行都拒掉」的改法也能让 ③ 变绿。
    """
    plain = "Attention Is All You Need\nAshish Vaswani∗\nGoogle Brain\navaswani@google.com\n"
    got = _extract_authors_title(plain) or {}
    assert got.get("title") == "Attention Is All You Need", \
        "没有许可声明时反而抽错了：%r" % (got.get("title"),)


def test_整页都是许可声明时抽不到标题而不是抽个许可句():
    """全是版权行的极端情况：宁可**抽不到**（退回文件名），
    也不要把许可正文当标题。

    退回文件名是可查、可修的；把许可证正文写进 papers.title 不可查。
    """
    all_license = (
        "Licensed under CC BY 4.0\n"
        "Copyright © 2026 Elsevier B.V. All rights reserved.\n"
        "Reprinted with permission from the Association for the Advancement of "
        "Artificial Intelligence\n"
    )
    got = _extract_authors_title(all_license) or {}
    assert not got.get("title"), \
        "整页都是许可声明时却抽出了标题 %r（应是 None，让 pipeline 退回文件名）" % (got.get("title"),)
