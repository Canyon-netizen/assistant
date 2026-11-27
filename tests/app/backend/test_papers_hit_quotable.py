#!/usr/bin/env python3
# tests/app/backend/test_papers_hit_quotable.py
#
# 被测对象：app/backend/library.py::_hit_payloads（命中载荷的「能不能引用」判决）
#           app/backend/library.py::_hit_contexts（就近正文的选取）
#           core/chunk_quality.py::is_unquotable（**同一把尺子**）
#
# ## 这一份钉什么
#
# ⚖ 账本 D14（2026-10-21 实测，真库 1,091,555 块）：
#   全库含 C0 控制字符的块 **87,049（7.97%）**；以 `\x00` 开头的 407 块里
#   **401 块（98.5%）剥掉标记后是正常散文**（闭标记在**同一块**里）
#   ⇒ 「这个块含公式区」**不等于**「用户看到的东西读不下去」。
#
# ⚖⚠ **面板腿还在用旧口径**（`_hit_payloads` 里 `kind != KIND_BODY` ⇒
#   「不能直接引用」）：实测真库 6 条查询 × 20 张卡片 = **101 张卡片**里
#   **8 张（7.92%）**的命中块被标成「公式区」⇒ 界面对用户说
#   **「这一段是公式区，不能直接引用」** ⇒ 而那 8 段**剥掉标记后全是散文**
#   （逐条读过：7 段确实是正文，1 段是图注文字流）⇒ **那句话是假的**。
#
# ⚖⇒ 面板腿的判决必须改成**剥掉标记后**判（`is_unquotable`）——
#   那正是聊天腿第十二轮接上的那把尺子 ⇒ **两条腿不许分家**。
#
# ## 本文件钉住的五条
#
# ① 命中载荷**必须带判决**（`quotable`，bool）—— 界面得知道这句话该不该说。
# ② 「带公式区标记但剥完是正文」⇒ **判决为可引用**，而 `kind` 仍是 `math`
#    （**分类是事实**，不许改；那 8% 的块确实含公式区）。
# ③ 「整块就是一行小节标题」⇒ 判决为**不可引用**（没有正文可引）。
# ④ **尺子的边界**：它判「有没有正文可引」，**不判**「读起来像不像一段话」
#    ⇒ 只剩公式的块也算可引用（第十二轮定的口径，聊天腿同一把尺子）。
# ⑤ **就近正文必须是干净的正文段**：不含公式区标记、不在参考段
#    ⇒ 钉住「不把就近正文的闸门换成『剥标记后分类』」。
#
# ## ⚠⚠ 第 ⑤ 条是一个**被实测推翻的候选方案**留下的钉子
#
# 候选方案：把 `_hit_contexts` 的闸门从「按带标记的原文分类」改成
# 「按剥掉标记后的内容分类」（这样带标记的正文块就能当就近正文）。
# ⚖ 实测（真库 · 8 例需要就近正文的卡片）：新闸门改了 **4 例**，
#   其中至少 **2 例选到了更差的块** ——
#   旧闸门选的是 `2.2 H-step: Failure-Conditioned Harness Search…`（可读），
#   新闸门选的是 `gFM7BgyuoQwOa0AICY3iGV3hzhPivDsfi9aCk8cwx84nz8hBo2o</latexit>…`
#   （base64 残渣）⇒ **净亏** ⇒ 这条路**不走**。
# ⚖ **两个问题的判据本来就不同**：
#   · 「这段能不能直接引用」⇒ `is_unquotable`（剥标记后判）—— 用户**读**它
#   · 「拿哪一块当就近正文」⇒ 按**原文**分类（不含公式区）—— 界面要一段
#     **干净**的正文，公式区不是正文
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend import library  # noqa: E402

#: 查询词：每块都有 ⇒ 「它没命中」不能用来蒙混过关
TERM = "sparserouting"

#: 一段**干净的正文**（长到能被当成正文段）
CLEAN_BODY = (
    "The sparserouting kernel assigns each query to a small set of experts and we "
    "evaluate the sparserouting mixture on the sparserouting benchmark with five "
    "random seeds for every baseline we compare in this study."
)

#: 带公式区标记的**正文**（剥掉标记后与上面那段同义）
#: ⇒ 这正是 D14 实测的那一类（401/407 剥完是正常散文）
MARKED_BODY = (
    "\x00{sparserouting} kernel\x01 The sparserouting kernel assigns each query to "
    "a small set of experts and we evaluate the sparserouting mixture on the "
    "sparserouting benchmark with five random seeds for every baseline."
)

#: 整块就是一行小节标题（碎片）
HEADING_FRAGMENT = "3. sparserouting Method"

#: 剥掉标记后什么都不剩
MARK_ONLY = "\x00sparserouting\x01"

#: 邻近块里那块「带标记的正文」（**不许**被当成就近正文，见第 ⑤ 条）
NEAR_MARKED = (
    "\x00{sparserouting}\x01 The sparserouting kernel assigns each query to a small "
    "set of experts and we evaluate the sparserouting mixture on the sparserouting "
    "benchmark with five random seeds for every baseline."
)

#: 邻近块里那条**文献条目**（更不许被当成就近正文）
NEAR_CITE = (
    "Smith, J. and Doe, A. A survey of sparserouting systems, NeurIPS 2024, "
    "pages 1 to 40."
)

#: 邻近块里那段**干净的正文**（这才是就近正文该取的）
NEAR_CLEAN = (
    "The sparserouting kernel assigns each query to a small set of experts and we "
    "evaluate the sparserouting mixture on the sparserouting benchmark with five "
    "random seeds and report the mean over all baselines."
)

#: 每篇的块：`(seq, section, text)`
CHUNKS = {
    # 最佳命中 = 带标记的正文（短语出现两次 ⇒ BM25 更高）
    "p1": [
        (0, "1. Introduction", CLEAN_BODY),
        (1, "2. Method", MARKED_BODY),
    ],
    # 最佳命中 = 整块标题碎片（短 ⇒ BM25 更高）
    "p2": [
        (0, "1. Introduction", CLEAN_BODY),
        (1, "3. Method", HEADING_FRAGMENT),
    ],
    # 最佳命中 = 剥完什么都不剩的块
    "p3": [
        (0, "1. Introduction", CLEAN_BODY),
        (1, "2. Method", MARK_ONLY),
    ],
    # 最佳命中 = 带标记的正文；周围三块分别是「带标记的正文 / 文献条目 / 干净正文」
    "p4": [
        (0, "2. Method", MARKED_BODY),
        (1, "2. Method", NEAR_MARKED),
        (2, "References", NEAR_CITE),
        (3, "3. Experiments", NEAR_CLEAN),
    ],
    # 一篇普通正文（判决字段必须每张卡片都有）
    "p5": [
        (0, "1. Introduction", CLEAN_BODY),
    ],
}

SEED = list(CHUNKS.keys())


def _make_db(path):
    c = sqlite3.connect(str(path))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, "
        "year INTEGER, url TEXT, source TEXT, meta_json TEXT, added_at REAL);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, "
        "text TEXT, section TEXT, tokens INTEGER);"
        "CREATE VIRTUAL TABLE chunks_fts USING fts5("
        "text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61');"
    )
    from indexer.search import cjk_segment
    for i, pid in enumerate(SEED):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, "论文 %s" % pid, "摘要：sparserouting", 2024, "u",
                   "arxiv", json.dumps({"categories": {"task": ["rl_agents"]}},
                                        ensure_ascii=False),
                   float(len(SEED) - i)))
        for seq, section, text in CHUNKS[pid]:
            cur = c.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens)"
                " VALUES (?,?,?,?,?)",
                (pid, seq, text, section, len(text) // 4))
            c.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id)"
                      " VALUES (?,?,?)",
                      (cjk_segment(text), cur.lastrowid, pid))
    c.commit()
    c.close()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p)
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


def _by_id(res):
    return {p["id"]: p for p in res["papers"]}


# ═════════════ ① 命中载荷必须带判决 ═════════════


def test_每张卡片的命中都带可引用判决(db):
    """⚠ 界面得知道「能不能直接引用」这句话该不该说 ⇒ 判决必须在载荷里。"""
    res = library.list_papers(q=TERM, limit=10)
    assert res["degraded"] is False, res.get("degraded_reason")
    seen = 0
    for p in res["papers"]:
        hit = p.get("hit")
        if not hit:
            continue
        seen += 1
        assert "quotable" in hit, ("命中载荷没有『能不能引用』这个判决：%r" % hit)
        assert isinstance(hit["quotable"], bool), (
            "判决必须是布尔值，实际 %r" % (hit["quotable"],))
    assert seen >= 3, ("卡片太少（%d）⇒ 这份判据没跑到面板腿上" % seen)


# ═════════════ ② 带公式区标记但剥完是正文 ⇒ 可引用 ═════════════


def test_带公式区标记的正文_判为可引用(db):
    """⚠⚠ **本文件的主角**：D14 实测那批块剥掉标记后是正常散文
    ⇒ 界面不许对用户说「不能直接引用」。"""
    h = _by_id(library.list_papers(q=TERM, limit=10))["p1"]["hit"]
    # ⚖ 分类是**事实**：这一段确实含公式区标记 ⇒ 标签不许改
    assert h["kind"] == "math", h
    # ⚖ 判决是「能不能引用」⇒ 剥掉标记后是散文 ⇒ 可引用
    assert h.get("quotable") is True, (
        "带公式区标记但剥掉就是正文的块被判成不可引用：%r" % h)


# ═════════════ ③ 整块标题碎片 ⇒ 不可引用 ═════════════


def test_整块标题碎片_判为不可引用(db):
    """⚠ 碎片里没有正文可引 ⇒ 判决必须是「不可引用」。

    ⚖⚠ **2026-10-22 第三十二轮（D16）**：老的 `short` 一档拆成两档
    ⇒ 「整块就是一行小节标题」⇒ `heading`（前端标签「标题碎片」）
    ⇒ 「太短但不是一行标题」⇒ `debris`（前端标签「残片」）
    ⇒ 这里钉的是**载荷里的档名**（前端按它翻中文标签）。
    """
    h = _by_id(library.list_papers(q=TERM, limit=10))["p2"]["hit"]
    assert h["kind"] == "heading", h
    assert h.get("quotable") is False, (
        "整块就是一行小节标题的块被判成可引用：%r" % h)


# ═════════════ ④ 尺子的边界：判「有没有正文可引」，不判「像不像一段话」 ═════════════


def test_只剩公式的块_按尺子算可引用(db):
    """⚖ **边界**（不是缺陷）：尺子判的是「**有没有正文可引**」，
    **不是**「读起来像不像一段话」。

    ⚖ 块里只剩公式区标记与公式本身（剥完是 `{CbE (k)}b, {CuH (k)}u` 这种）
    ⇒ 尺子说**可引用**。
    ⚖ 这是第十二轮就定下的口径（聊天腿**同一把尺子**）
    ⇒ ⇒ 这里**显式钉住**，免得将来有人只改一条腿 ⇒ 两边分家。

    ⚖ 顺带说明一条**在面板这条路上不可达**的判决：
      「剥掉标记**什么都不剩** ⇒ 不可引用」——
      只剩标记的块里**没有检索词** ⇒ 永远不会成为命中块
      ⇒ 它在**尺子那层**已钉：
      `tests/core/test_chunk_quality_heading.py::test_整块只有标记_才是公式区残片`
      与 `::test_空块是空的`。
    """
    h = _by_id(library.list_papers(q=TERM, limit=10))["p3"]["hit"]
    assert h["kind"] == "math", h
    assert h.get("quotable") is True, (
        "只剩公式的块被判成不可引用 ⇒ 与聊天腿分家了：%r" % h)


# ═════════════ ⑤ 就近正文必须是干净的正文段 ═════════════


def test_就近正文必须是干净的正文段(db):
    """⚖⚠ **钉住一个被实测推翻的候选方案**。

    ⚖ 候选：把就近正文的闸门从「按带标记的原文分类」改成「按剥标记后分类」
      ⇒ 实测真库 8 例里改了 4 例，其中 ≥2 例选到了**更差**的块
      （base64 残渣取代了可读正文）⇒ **净亏** ⇒ 不走这条路。

    ⚖ 界面要的是一段**干净的正文**，不是一段公式区 ⇒ 带标记的邻居必须被跳过。
    """
    h = _by_id(library.list_papers(q=TERM, limit=10))["p4"]["hit"]
    assert h["kind"] == "math", h
    ctx = h.get("context")
    assert ctx, "这一篇没有找到就近的正文段落：%r" % h
    text = ctx.get("text") or ""
    # ⚖ 取的是**干净正文**那一块
    assert "report the mean over all baselines" in text, (
        "就近正文取错了块：%r" % text)
    # ⚖ 不许取邻近那块「带公式区标记的正文」
    assert "for every baseline." not in text, (
        "就近正文取到了带公式区标记的块：%r" % text)
    # ⚖ 不许取邻近那条文献条目
    assert "NeurIPS 2024" not in text, (
        "就近正文取到了文献条目：%r" % text)


def test_就近正文不许带分数(db):
    """⚠⚠ 分数是命中块自己的 ⇒ 挂到别的段头上就是骗人。"""
    h = _by_id(library.list_papers(q=TERM, limit=10))["p4"]["hit"]
    ctx = h.get("context") or {}
    assert "rank" not in ctx, ctx
