# tests/app/backend/test_papers_stats_body_grades.py
# 用途：`/api/papers/stats` 里的**正文档档位篇数**（`body_grades`）——
#      统计行用它说「库里有多少篇读了正文 / 只有摘要」。
#
# ⚠⚠ 为什么要有这条（2026-10-21 第十九轮 · 真语料副本 18,962 篇实测）
#
#   面板①「库里有什么」原本有**两套口径说同一件事**：
#     · 卡片徽章「读了正文 / 只有摘要」= **按库里有多少块**判
#       （`core/research_rank.body_grade_of`，阈值 4 块）；
#     · 统计行「N 篇有全文」= **按本机磁盘上有没有 .txt 文件**判
#       （`library._has_fulltext`）。
#   ⚖ 实测：徽章说「读了正文」**15,963** 篇，统计行说「**0** 篇有全文」
#     ⇒ 同一块屏幕上自相矛盾（两句话各自都真，读者只会记住打架的那一对）。
#
#   ⇒ 这条判据钉的是**性质**，不是某个数：
#     ① 统计行的档位篇数与**卡片徽章逐篇的档位**必须一致（同源 ⇒ 不会分家）；
#     ② 量不到（没有 chunks 表）⇒ **None**，⛔ 不是 0；
#     ③ `with_fulltext` 与 `body_grades` 是**两件事**，不许互相顶替。
"""统计行的正文档档位与卡片徽章必须同源。"""
import pathlib
import sqlite3

import pytest

from app.backend import library
from core.research_rank import BODY_FULLTEXT_MIN_CHUNKS

ROOT = pathlib.Path(__file__).resolve().parents[3]

#: 样本：每篇给几块（0 / 1 / 阈值-1 / 阈值 / 阈值+6）
#: ⚖ 期望值**由本判据自己数**（数块数 ⇒ 按 `body_grade_of` 的阈值分档）
#:   ⇒ 与产品算的是**同一件事**，但走的是**另一条路**（逐篇徽章 vs 聚合统计）。
#: ⚖ 阈值本身从 `core.research_rank` 引用（那是**唯一一份**定义），
#:   本判据不复制第二份常量 —— 复制了就变成「两份常量各自漂」。
SAMPLES = (
    ("p_none", 0),
    ("p_abs1", 1),
    ("p_abs2", 2),
    ("p_body", BODY_FULLTEXT_MIN_CHUNKS),
    ("p_body_big", BODY_FULLTEXT_MIN_CHUNKS + 6),
)


def _plain(resp) -> dict:
    """统计端点降级时会回 JSONResponse ⇒ 取它的 body。"""
    if hasattr(resp, "body"):
        import json
        try:
            return json.loads(resp.body)
        except Exception:                      # noqa: BLE001
            return {}
    if isinstance(resp, dict):
        return resp
    return {}


@pytest.fixture
def graded_db(tmp_path, monkeypatch):
    """建一个**有正文块**的小库：5 篇，块数各不相同。"""
    from db import connect
    path = tmp_path / "papers.db"
    conn = connect(str(path))
    for pid, n_chunks in SAMPLES:
        conn.execute("INSERT INTO papers(id,title) VALUES (?,?)", (pid, "P " + pid))
        for i in range(n_chunks):
            conn.execute(
                "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
                (pid, i, "body text of %s #%d" % (pid, i), "1 Sec", 4))
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)
    return path


def _expect_grades() -> dict:
    """本判据自己算的期望档位篇数（数块数 → 分档）。"""
    out = {"body": 0, "abstract_only": 0, "none": 0}
    for _pid, n in SAMPLES:
        if n <= 0:
            out["none"] += 1
        elif n < BODY_FULLTEXT_MIN_CHUNKS:
            out["abstract_only"] += 1
        else:
            out["body"] += 1
    return out


# ── ① 统计行与卡片徽章同源 ────────────────────────────────────────


def test_统计行的正文档档位篇数_与卡片徽章逐篇一致(graded_db):
    """⚖ 核心性质：聚合数（统计行）= 逐篇档位（徽章）数出来的。

    ⚖ 期望值由本判据**数块数**算出来 ⇒ 与产品走的是**另一条路**
      （产品是 GROUP BY 一次算完，这里是逐篇数）⇒ 两条路不一致就红。
    """
    stats = _plain(library.stats())
    assert stats.get("degraded") is not True, stats
    got = stats.get("body_grades")
    assert got is not None, "统计行没给正文档档位：%s" % (stats,)
    assert got == _expect_grades(), (
        "统计行的档位篇数与逐篇数出来的不一致 ⇒ 统计行与徽章会互相打架：%s vs %s"
        % (got, _expect_grades()))

    # ⚖ 同一件事的第二个读法：逐篇徽章的档位分布必须与聚合数一致
    listed = _plain(library.list_papers(limit=50))
    per_paper = {}
    for p in (listed.get("papers") or []):
        g = str(p.get("body_grade") or "")
        per_paper[g] = per_paper.get(g, 0) + 1
    for k in ("body", "abstract_only", "none"):
        assert per_paper.get(k, 0) == got.get(k, 0), (
            "徽章说 %s 有 %d 篇，统计行说 %d 篇 ⇒ 同一块屏幕上自相矛盾：%s vs %s"
            % (k, per_paper.get(k, 0), got.get(k, 0), per_paper, got))


def test_统计行给的三档加起来等于全库篇数(graded_db):
    """⚖ 三档是**互斥穷举** ⇒ 加起来必须等于篇数（少算一篇就有人被漏掉）。"""
    stats = _plain(library.stats())
    got = stats.get("body_grades") or {}
    total = sum(int(got.get(k) or 0) for k in ("body", "abstract_only", "none"))
    assert total == int(stats.get("papers") or 0), (
        "三档加起来 %d ≠ 篇数 %s" % (total, stats.get("papers")))


# ── ② 量不到 ⇒ None，⛔ 不是 0 ─────────────────────────────────────


def test_没有chunks表时档位是None_不是零(tmp_path, monkeypatch):
    """⚖⚠ 「量不到」与「一篇都没有正文」是**两件事**。

    ⚖ 没有 chunks 表 ⇒ 量不到块数 ⇒ 说成 0 就是**把「读不到」说成「没有」**
      —— 本项目明令消灭的那一族。
    """
    path = tmp_path / "noblocks.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("INSERT INTO papers(id,title) VALUES ('p1','P1')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)

    stats = _plain(library.stats())
    assert stats.get("body_grades") is None, (
        "量不到却给了数：%s" % (stats.get("body_grades"),))


def test_库不存在时档位是None_不是零(tmp_path, monkeypatch):
    """⚖ 降级路径同理：整个数都没算出来 ⇒ None。"""
    path = tmp_path / "nope.db"
    monkeypatch.setattr(library, "db_path", lambda: path)
    stats = _plain(library.stats())
    assert stats.get("degraded") is True, stats
    assert stats.get("body_grades") is None, (
        "降级时却给了档位篇数：%s" % (stats.get("body_grades"),))


# ── ③ 两个数是**两件事** ──────────────────────────────────────────


def test_有全文文件数与正文档档位是两件事_不许互相顶替(graded_db):
    """⚖ `with_fulltext` 数的是**本机磁盘上的 .txt 文件**；
    `body_grades` 数的是**库里有多少块**。

    ⚖ 实测（本副本没有抽取件）：`with_fulltext=0` 而 `body_grades.body>0`
      ⇒ 两个数**同时成立** ⇒ 谁也不许拿另一个顶替。
    """
    stats = _plain(library.stats())
    assert stats.get("with_fulltext") == 0, (
        "这个样本本机没有 .txt ⇒ with_fulltext 应为 0：%s" % stats.get("with_fulltext"))
    got = stats.get("body_grades") or {}
    assert got.get("body", 0) > 0, (
        "库里明明有正文块 ⇒ body 档位不该是 0：%s" % got)
