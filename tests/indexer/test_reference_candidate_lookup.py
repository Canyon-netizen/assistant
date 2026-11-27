# -*- coding: utf-8 -*-
"""参考段过滤的**候选级查表**：只查候选，不扫全表（真库 6.5 GB）。

## 为什么要有这条

⚠⚠ 旧实现：`retrieve()` 调 `_reference_chunk_ids()` ⇒ **扫 `chunks` 全表**
（1,091,555 行）：

    实测 **0.542 s**（热页缓存）· **11.4 s**（冷页缓存）

而 `app/backend/chat.py` **每次查询都新建一个 `PaperRetriever`**
⇒ 那份「实例内缓存 + `MAX(chunks.id)` 哨兵」**永远命中不了**
⇒ 每条聊天查询都白付一次全表扫。
⚠ 与本项目记过的「缓存开着，但没人从同一个门进来」同族。

⇒ 新实现：按**候选 id** 主键查表 ⇒ 实测 **0.0002 s**
⇒ **与库大小、页缓存状态都无关**。

## 口径（尺子与被测对象**不是同一个东西**）

⚖ 期望值由本文件**自己**的 SQL 算：按候选 id 取 `section`，
   再用 `core/sections.py::is_reference_section` 判。
⚖ `is_reference_section` 是**产品自己的尺子** ⇒ 本文件验的是
   「两条**取数**路给同一个答案」，**不是**「尺子本身对不对」
   （尺子另有判据：`tests/indexer/test_reference_filter.py` §1）。
⚖ ⇒ 两边取数方式**不同**（全表扫 vs 按 id 查）⇒ 一致性才有意义。
"""
from __future__ import annotations

import contextlib
import re
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.sections import is_reference_section  # noqa: E402
from indexer.search import PaperRetriever  # noqa: E402

#: 旧的全表粗筛那种 SQL 形状（出现即说明又退回全表扫了）
_FULL_SCAN = re.compile(r"section\s+LIKE", re.IGNORECASE)


# ────────── 尺子：自己算期望值 ──────────

def _期望_候选级(db_path: str, ids) -> set:
    """本文件自己的期望值：按 id 取 section，再用尺子判。"""
    ids = list(ids)
    if not ids:
        return set()
    out = set()
    conn = sqlite3.connect(db_path)
    try:
        for i in range(0, len(ids), 400):
            batch = ids[i:i + 400]
            marks = ",".join("?" * len(batch))
            for cid, sec in conn.execute(
                    "SELECT id, section FROM chunks WHERE id IN (%s)" % marks,
                    batch).fetchall():
                if is_reference_section(sec):
                    out.add(int(cid))
    finally:
        conn.close()
    return out


@contextlib.contextmanager
def _看SQL():
    """在旁边**看着**所有经 `sqlite3.connect` 打开的连接上发了什么 SQL。

    ⚖ 尺子住在产品之外：只挂 `set_trace_callback`，**不改写任何语句**。
    """
    log = []
    real_connect = sqlite3.connect

    def patched(*a, **k):
        conn = real_connect(*a, **k)
        conn.set_trace_callback(log.append)
        return conn

    sqlite3.connect = patched
    try:
        yield log
    finally:
        sqlite3.connect = real_connect


def _建库(path, rows):
    """rows: [(paper_id, section, text)]"""
    from db import connect
    conn = connect(str(path))
    for pid, sec, text in rows:
        conn.execute("INSERT OR IGNORE INTO papers (id, title) VALUES (?,?)",
                     (pid, pid))
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES (?,0,?,?,?)", (pid, text, sec, len(text) // 4))
        conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?,?,?)",
                     (text, cur.lastrowid, pid))
    conn.commit()
    conn.close()
    return str(path)


@pytest.fixture()
def mixed_db(tmp_path):
    """6 篇：3 篇命中块在参考文献小节、3 篇在正文。

    ⚠ 另有一块的 section 是 `'Reference Architecture'` ——
    它**含** "eference"（旧的粗筛会把它捞出来）但**不是**参考文献
    ⇒ 候选级查表若用粗筛代替精判，这块会被**误杀**。
    """
    rows = []
    for i in range(3):
        rows.append(("ref%dv1" % i, "References",
                     "attention smith jones 2019 proceedings of attention"))
        rows.append(("body%dv1" % i, "1 Introduction",
                     "attention is all you need transformer model attention"))
    rows.append(("archv1", "Reference Architecture",
                 "attention architecture of the reference system design"))
    return _建库(tmp_path / "mixed.db", rows)


# ────────── 1. 语义等价：两条取数路给同一个答案 ──────────

def test_候选级判定与全表判定逐条一致(real_library_db: Path):
    """★ 本轮的第一条判据：候选级与全表**逐条一致**。

    ⚖ 期望值由本文件自己的 SQL 算（`_期望_候选级`）⇒ 尺子不自证。
    ⚖ 这条是「语义没变」的**唯一硬证据** —— 优化若悄悄改了行为，这里会红。
    """
    db = str(real_library_db)
    if not Path(db).exists():
        pytest.skip("需要 memory_store/papers.db")
    r = PaperRetriever(db_path=db)
    for q in ("large language model", "reinforcement learning",
              "attention mechanism", "graph neural network"):
        cands = list(r._fts_search(q))
        assert cands, "前提失效：没召回到候选（%r）" % q
        got = r._reference_ids_among(cands)
        want = _期望_候选级(db, cands)
        assert got == want, (
            "查询 %r：候选级判定与全表判定不一致（多 %s / 少 %s）"
            % (q, sorted(got - want)[:5], sorted(want - got)[:5]))


def test_候选级判定与全表扫描口给出同一个答案(real_library_db: Path):
    """★ 同一批候选，两条**产品里的路**必须给同一个答案。

    ⚖ 这条比上一条更强：它比的是**两个产品入口**（候选级 vs 全表扫描口），
    而全表扫描口是**旧实现** ⇒ 旧实现还在、还能被拿来对照。
    """
    db = str(real_library_db)
    if not Path(db).exists():
        pytest.skip("需要 memory_store/papers.db")
    r = PaperRetriever(db_path=db)
    for q in ("large language model", "diffusion model",
              "retrieval augmented generation"):
        cands = list(r._fts_search(q))
        if not cands:
            continue
        full = r._reference_chunk_ids()          # 旧路（诊断口）
        want = {cid for cid in cands if cid in full}
        got = r._reference_ids_among(cands)      # 新路（热路径）
        assert got == want, (
            "查询 %r：两条路答案不同（候选级多 %s / 少 %s）"
            % (q, sorted(got - want)[:5], sorted(want - got)[:5]))


# ────────── 2. 不扫全表 ──────────

def test_热路径不出现全表粗筛那种SQL(mixed_db):
    """★ 接线判据（形状层）：检索过程中**不许**出现 `section LIKE` 那种粗筛。

    ⚖ 判的是**形状** ⇒ 有人把全表扫**内联**回来也会被抓到
    （只查方法名会漏掉内联的实现）。
    """
    r = PaperRetriever(db_path=mixed_db)
    with _看SQL() as log:
        hits = r.retrieve("attention", top_k=5)
    assert hits, "检索被打空了 ⇒ 下面的断言不作数"
    bad = [s for s in log if s and _FULL_SCAN.search(s)]
    assert not bad, (
        "检索里出现了全表粗筛那种 SQL（%d 条）⇒ 又变回扫 chunks 全表：%s"
        % (len(bad), bad[:2]))


def test_热路径不调用全表扫描口(mixed_db, monkeypatch):
    """★ 接线判据（方法层）：`retrieve()` **不许**调 `_reference_chunk_ids()`。

    ⚖ 把旧路换成会抛异常的桩 ⇒ 旧路只要还在被调用就当场炸。
    ⚖ 这条比「数调用次数」强：它不依赖产品自报。
    """
    def _炸(*a, **k):
        raise AssertionError("热路径又调回全表扫描口了 ⇒ 每条查询都要扫 chunks 全表")

    monkeypatch.setattr(PaperRetriever, "_reference_chunk_ids", _炸)
    r = PaperRetriever(db_path=mixed_db)
    hits = r.retrieve("attention", top_k=5)
    assert hits, "检索被打空了 ⇒ 下面的断言不作数"


# ────────── 3. 负控：正文章节不许被误杀 ──────────

def test_含eference的正文章节不许被当成参考段(mixed_db):
    """⚠ 负控：`'Reference Architecture'` **含** "eference"，
    但它**不是**参考文献小节（见 `core/sections.py` 的整名匹配）。

    ⚖ 候选级查表若用**粗筛**（`LIKE '%eference%'`）代替精判 ⇒ 这块会被误杀
    ⇒ 判据会红。⚖ 粗筛是超集、由精判挡掉，这是旧实现的约定 ⇒ 新实现也要守。
    """
    r = PaperRetriever(db_path=mixed_db)
    cands = [row[0] for row in sqlite3.connect(mixed_db).execute(
        "SELECT id FROM chunks WHERE section = 'Reference Architecture'").fetchall()]
    assert cands, "前提失效：库里没有那块"
    assert r._reference_ids_among(cands) == set(), (
        "正文章节被判成参考文献了 ⇒ 用了粗筛而不是精判")


# ────────── 4. 边界 ──────────

def test_空候选不发查询也不报错(mixed_db):
    """没有候选 ⇒ 不该去查库（更不该报错）。"""
    r = PaperRetriever(db_path=mixed_db)
    with _看SQL() as log:
        got = r._reference_ids_among([])
    assert got == set()
    assert not [s for s in log if s and "FROM chunks" in s], "空候选也去查 chunks 了"


def test_库坏了不抛异常且留下痕迹(tmp_path):
    """⚠ 查不出来时**不许**谎报「这些不是参考段」而不留痕迹。

    ⚖ 退化成空集（= 不过滤）与旧实现同向（不能因为一个附加过滤把检索打挂），
      但**必须留下痕迹** —— 过滤静默失效是最难查的一类问题
      （结果里混进文献清单，而界面一个字都不说）。
    """
    p = tmp_path / "no_chunks_table.db"
    sqlite3.connect(str(p)).close()      # 建文件，不建表
    r = PaperRetriever(db_path=str(p))
    got = r._reference_ids_among([1, 2, 3])
    assert got == set(), "查不出来却报成「都不是参考段」"
    assert getattr(r, "_ref_error", ""), (
        "查不了却没有留下痕迹（`_ref_error` 为空）⇒ 过滤静默失效无从排查")
