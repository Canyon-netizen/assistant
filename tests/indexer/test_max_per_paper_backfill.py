#!/usr/bin/env python3
# tests/indexer/test_max_per_paper_backfill.py
#
# 被测对象：indexer/search.py 的 _cap_per_paper / retrieve
#
# 为什么钉（2026-10-02 实测，全文回填后的真实库 51958 块，14 查询 × top5）：
#
#     max_per_paper=0   不同论文数均值 3.7   凑不满 5 条 0/14
#     max_per_paper=1   不同论文数均值 4.8   凑不满 5 条 **3/14**   ← 缺陷
#     max_per_paper=2   不同论文数均值 4.2   凑不满 5 条 0/14
#
# `=1` 收益最大却饿死 3/14 个查询：库里明明有十几篇相关，只回 4 条。
# 根因与 References 过滤**完全同类**：限额跑在 `[:top_k * 2]` 截断**之后**，
# 被剔掉的位子空着，不从更深的排名回填。
#
# 修后实测：=1 → 不同论文数 5.0 / 凑不满 0/14（两个维度同时变好），
# 而 =0（默认）逐位不变。
"""每篇限额要在截断之前生效，否则位子空着不回填。"""

import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from indexer.search import PaperRetriever, cjk_segment  # noqa: E402


# ── 纯函数：_cap_per_paper ──

def _R():
    r = PaperRetriever.__new__(PaperRetriever)
    r._fts_error = ""
    r._ref_ids = set()
    return r


def test_限额在完整排名上做_位数不回填():
    """排名 1~4 是同一篇，5~8 是另外四篇。cap=1 且 limit=5。

    截断后再过滤会先取 5 个（全是同一篇）再剔掉 4 个 → 只剩 1。
    截断前过滤则一路往下补到 5 个。
    """
    r = _R()
    fused = {i: 1.0 / (i + 1) for i in range(1, 13)}
    r._paper_ids_of = lambda ids: {i: ("A" if i <= 4 else "P%d" % i) for i in ids}
    kept = r._cap_per_paper(fused, 1, 5)
    assert len(kept) == 5, "只留下 %d 个 —— 位子空着没有回填" % len(kept)
    assert 1 in kept and 2 not in kept, "同篇只该留一条"
    assert 5 in kept, "第 5 名（同篇的第 2 块）应被跳过"
    assert set(kept) == {1, 5, 6, 7, 8}, sorted(kept)


def test_不限额时原样返回():
    r = _R()
    fused = {i: 1.0 / (i + 1) for i in range(1, 6)}
    assert r._cap_per_paper(fused, 0, 3) == fused
    assert r._cap_per_paper(fused, -1, 3) == fused
    assert r._cap_per_paper({}, 1, 3) == {}


def test_cap至少留一条_所以没有全被限掉这回事():
    """cap>=1 时第一名必然入选 ⇒ `kept` 不可能为空。

    ⚠ 这一条是**更正我自己**：初版在这里写了一条叫
    「全被限掉时退回原排名而不是返回空」的用例，配的实现是
    `return kept or fused`。变异实测把 `or fused` 去掉后**全绿** ——
    因为那个分支**不可达**，用例名与它实际测的东西不符。
    现在改成钉住真正的不变量，并删掉那个死分支。
    """
    r = _R()
    fused = {1: 1.0, 2: 0.9, 3: 0.8}
    r._paper_ids_of = lambda ids: {1: "A", 2: "A", 3: "A"}   # 同一篇 3 块
    for cap in (1, 2, 3):
        kept = r._cap_per_paper(fused, cap, 5)
        assert kept, "cap=%d 时第一名都没留下 —— 那才是真 bug" % cap
        assert 1 in kept, "cap=%d 时分数最高的那条被限掉了" % cap
    assert len(r._cap_per_paper(fused, 1, 5)) == 1
    assert len(r._cap_per_paper(fused, 3, 5)) == 3


def test_取paper_id失败时退化而不是崩(tmp_path):
    """附加的一次 SQL 不该成为新的单点故障。

    `_paper_ids_of` 是限额功能**新增**的一次查询。库锁住 / chunks 表
    缺失时它返回空 dict ⇒ 分组时各 chunk 各自独立 ⇒ 限额等于不限。
    退化方向是「少一个优化」，不是「检索打不开」。
    """
    import sqlite3 as _s
    p = tmp_path / "no_schema.db"
    _s.connect(str(p)).close()          # 建文件，不建表
    r = PaperRetriever(db_path=str(p))
    assert r._paper_ids_of([1, 2, 3]) == {}
    r.retrieve("attention", top_k=3, max_per_paper=1)   # 不抛


def test_限额用基础paper_id_同篇不同版本算一篇():
    r = _R()
    fused = {1: 1.0, 2: 0.9, 3: 0.8}
    r._paper_ids_of = lambda ids: {1: "2607.12254v1", 2: "2607.12254v2", 3: "其他v1"}
    kept = r._cap_per_paper(fused, 1, 5)
    # v1 与 v2 属同一篇基础 ID，cap=1 只留分数更高的那条
    assert set(kept) == {1, 3}, sorted(kept)


# ── 端到端：打真实 retrieve() ──

def _建库(path, papers):
    """papers: {paper_id: [(text, section), ...]}"""
    if path.exists():
        path.unlink()
    c = sqlite3.connect(str(path))
    c.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT NOT NULL)")
    c.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT,"
              " seq INTEGER, text TEXT NOT NULL, section TEXT, tokens INTEGER)")
    c.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5(text, chunk_id UNINDEXED,"
              " paper_id UNINDEXED, tokenize='unicode61')")
    for pid, chunks in papers.items():
        c.execute("INSERT OR IGNORE INTO papers (id,title) VALUES (?,?)", (pid, pid))
        for i, (text, sec) in enumerate(chunks):
            cur = c.execute("INSERT INTO chunks (paper_id,seq,text,section) VALUES (?,?,?,?)",
                            (pid, i, text, sec))
            c.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                      (cjk_segment(text), cur.lastrowid, pid))
    c.commit(); c.close()
    return str(path)


@pytest.fixture()
def 挤占库(tmp_path):
    """A 篇 8 块（关键词密度高、文档短 → BM25 排前面），另 6 篇各 1 块。

    这样 FTS 排名前 8 全是 A —— 正是「一篇能占满整个 top_k」的形态。
    """
    papers = {"Av1": [("attention dense short block %d" % i, "1 Introduction")
                      for i in range(8)]}
    for j in range(6):
        papers["P%dv1" % j] = [(
            ("filler " * 40) + "attention once paper %d " % j + ("tail " * 40),
            "1 Introduction")]
    return _建库(tmp_path / "crowd.db", papers)


def test_端到端_不限额时A会占满整个top_k(挤占库):
    """先证明这个库**确实**造出了挤占，否则下面几条会恒真。"""
    r = PaperRetriever(db_path=挤占库)
    hits = r.retrieve("attention", top_k=5)
    assert len({h["paper_id"] for h in hits}) == 1, \
        "前提没了：这个库里 top5 不是同一篇，下面的判别用例会失去意义"


def test_端到端_限额1时仍拿满5条且来自5篇(挤占库):
    """本文件的核心一条：位置错了就会红。"""
    r = PaperRetriever(db_path=挤占库)
    hits = r.retrieve("attention", top_k=5, max_per_paper=1)
    assert len(hits) == 5, \
        "只拿到 %d 条 —— 限额多半被挪到了 top_k*2 截断之后" % len(hits)
    assert len({h["paper_id"] for h in hits}) == 5, \
        "限额没生效：%s" % [h["paper_id"] for h in hits]


def test_端到端_默认路径逐位不变(挤占库):
    """max_per_paper 默认 0。改限额逻辑**不允许**碰到它。"""
    r = PaperRetriever(db_path=挤占库)
    hits = r.retrieve("attention", top_k=5)
    assert [h["paper_id"] for h in hits] == ["Av1"] * 5


def test_端到端_限额2时A留两条其余补齐(挤占库):
    r = PaperRetriever(db_path=挤占库)
    hits = r.retrieve("attention", top_k=5, max_per_paper=2)
    assert len(hits) == 5
    assert [h["paper_id"] for h in hits].count("Av1") == 2, \
        [h["paper_id"] for h in hits]


def test_端到端_库里只剩下一篇时如实少给(挤占库, tmp_path):
    """只剩 1 篇可用时，限额 1 只能给 1 条 —— 如实返回，不报错也不返回 0。"""
    papers = {"P0v1": [("attention only paper here", "1 Introduction")]}
    r = PaperRetriever(db_path=_建库(tmp_path / "one.db", papers))
    hits = r.retrieve("attention", top_k=5, max_per_paper=1)
    assert len(hits) == 1, "库里就 1 条，限额 1 不该硬凑成 5 条：%s" % hits
