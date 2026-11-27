#!/usr/bin/env python3
# tests/indexer/test_meta_leg_zh_parity.py
#
# 被测对象：`PaperRetriever._fts_meta` 用的桥接表达式（`_fts_query_meta_bridged`）
#
# 问题（2026-10-03 父会话实测，标题腿已重建的真库副本 837 篇）
# ------------------------------------------------------------
# 同一个概念，中英两种写法走**两种形状不同**的 FTS 表达式：
#
#     中文「注意力机制」        → ("注 意 力 机 制") OR ("attention mechanism")
#     英文 attention mechanism → "attention" OR "mechanism"
#
# 英文支路一个是**短语**、一个是**析取**。短语要求这几个词**连续出现**，
# 而《Attention Is All You Need》的标题是
# Attention / Is / All / You / Need —— 没有相邻的 `attention mechanism`。
# ⇒ 那篇论文被中文支路直接排除。6 组中英对照，top-1 一致只有 **1/6**。
#
# 用户是中文提问，而这条腿决定**最先看到哪篇论文**。
#
# 本文件的边界（很重要，别越界）
# ------------------------------------------------------------
# 只动**标题/摘要腿**。正文腿（`chunks_fts`，全文几万字）**一根都不动**：
# `_fts_query_bridged` 的 docstring 记着实测，词级 OR 在正文腿命中 689 篇
# （≈ 捞回半个库），而短语只有 38 篇，那是有意的精度取舍，
# 而且该函数还喂着标着 `mode="exact"` 的入口。
"""标题腿的中英一致性：中文问法不许拿不到英文问法能拿到的论文。"""

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.indexer.paper_schema import init_db, rebuild_papers_fts  # noqa: E402
from indexer.search import (  # noqa: E402
    PaperRetriever, _fts_query_bridged, _fts_query_meta_bridged,
)

# 目标：标题里两个词都有，但**不相邻** ⇒ 短语支路必然打不中
TITLE_NONADJACENT = "Attention and Memory Mechanism in Long Context Models"
# 噪音：正文/摘要里含完整中文串 ⇒ 中文逐字支路会命中它
TITLE_ZH_NOISE = "中文期刊：注意力机制综述"
TITLE_IRRELEVANT = "BucketKD: A Safety-Aware Bucket-Based Distillation"


@pytest.fixture()
def lib(tmp_path):
    """合成库。

    ⚠ 夹具只写**原始数据**（papers / chunks），`papers_fts` 一律由被测的
    `rebuild_papers_fts()` 生成 —— 中文分段在那边，
    夹具自己插一遍就绕开了被测路径（2026-10-03 踩过：把 rebuild 里的
    `cjk_segment()` 删掉，判据照样全绿）。
    """
    db = tmp_path / "lib.db"
    conn = sqlite3.connect(str(db))
    init_db(conn)
    rows = [
        ("p1", TITLE_NONADJACENT,
         "We study how attention and memory interact in long documents."),
        ("p2", TITLE_ZH_NOISE,
         "本文系统综述了注意力机制在中文场景下的应用。"),
        ("p3", TITLE_IRRELEVANT,
         "Safety-aware bucket based knowledge distillation for vision models."),
    ]
    for i, (pid, title, abstract) in enumerate(rows, start=1):
        conn.execute(
            "INSERT INTO papers (id, title, abstract, year) VALUES (?,?,?,2024)",
            (pid, title, abstract))
        conn.execute(
            "INSERT INTO chunks (id, paper_id, seq, section, text) "
            "VALUES (?,?,?,?,?)", (i, pid, 0, "Abstract", abstract))
    conn.commit()
    rebuild_papers_fts(conn)          # ← 派生结构交给被测函数
    conn.close()
    return str(db)


def _titles_of(db, cids):
    if not cids:
        return []
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT DISTINCT p.title FROM chunks c JOIN papers p ON p.id=c.paper_id "
        "WHERE c.id IN (%s)" % ",".join("?" * len(cids)), tuple(cids)).fetchall()
    conn.close()
    return [r[0] for r in rows]


# ───────────────── ① 表达式形状 ─────────────────


def test_标题腿的桥接比正文腿多一个词级支路():
    """最直接的钉法：两条腿的表达式必须**不同**，且新的那条更长。"""
    old, _ = _fts_query_bridged("注意力机制")
    new, _ = _fts_query_meta_bridged("注意力机制")
    assert old != new, "标题腿还是用的老表达式，这次改动没生效"
    # 断**包含**而不是 `startswith`：第一版写成 startswith(老+")")，
    # 结果第一轮变异只是多套了一层括号（内容一字未变）就把它判红了 ——
    # 那是排版细节，不是「旧内容还在不在」这个性质。
    assert old in new, "新表达式必须**完整保留**旧的每一个支路"
    assert '"attention" OR "mechanism"' in new, \
        "缺了词级支路——正是它让《Attention Is All You Need》能被中文查到"


def test_没有桥接时两条腿必须完全一致():
    """纯英文查询不该被改动 —— 桥接没命中时不得凭空多出东西。"""
    assert _fts_query_meta_bridged("attention mechanism") == \
        _fts_query_bridged("attention mechanism")


# ───────────────── ② 负控：正文腿 / exact 入口一个字都不许变 ─────────────────


def test_正文腿不许拿到词级支路():
    """`_fts_query_bridged` 喂着 `mode="exact"` 入口和 diffuse 标签计算。

    实测依据：词级 OR 在正文腿命中 689 篇（短语 38 篇）≈ 捞回半个库。
    放开正文腿是**回退**，不是修复。
    """
    expr, _ = _fts_query_bridged("注意力机制")
    assert '"attention" OR "mechanism"' not in expr, "正文腿被误伤了"
    # 短语支路必须还在：精度这层保护不能顺手删掉
    assert '"attention mechanism"' in expr


def test_短语支路必须保留在标题腿里():
    """词级是**加**上去的，不是拿它换掉短语。"""
    expr, _ = _fts_query_meta_bridged("注意力机制")
    assert '"attention mechanism"' in expr, "短语支路被换掉了"
    assert '"注 意 力 机 制"' in expr, "中文逐字支路被删了"


# ───────────────── ③ 行为：中文能召回到词不相邻的论文 ─────────────────


def test_中文能召回到标题里词不相邻的论文(lib):
    """这是整件事的落点：改之前这一篇**召不回**，改之后必须能召回。"""
    hits = PaperRetriever(db_path=lib)._fts_meta("注意力机制", limit=12)[0]
    titles = _titles_of(lib, hits)
    assert TITLE_NONADJACENT in titles, \
        "中文问法仍然召不到词不相邻的论文，实际召回：%r" % (titles,)


def test_中文支路没被删掉_中文文献仍能召回(lib):
    """负控：放宽不等于取消。只含中文的那篇仍然必须能召回。"""
    hits = PaperRetriever(db_path=lib)._fts_meta("注意力机制", limit=12)[0]
    assert TITLE_ZH_NOISE in _titles_of(lib, hits), "中文文献被误伤了"


def test_无关论文不该混进来(lib):
    hits = PaperRetriever(db_path=lib)._fts_meta("注意力机制", limit=12)[0]
    assert TITLE_IRRELEVANT not in _titles_of(lib, hits), "词级支路放进来了无关论文"
