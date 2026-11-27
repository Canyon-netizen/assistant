# -*- coding: utf-8 -*-
"""欠账面板的「向量缺口」必须**分档**报 —— 一个总数说不了「后果」。

## 这个功能解决什么（2026-10-22 真库实测）

⚖ 卡片上早就有「还缺向量」那一档徽章（`ok` / `partial` / `none` / `empty`），
⚖ 而欠账面板只给一个总数「129,356 块 / 10,596 篇」⇒ 用户**分不出**：

| 档 | 真库实测 | 后果 |
|---|---:|---|
| `none`（一条向量都没有） | **329 篇** | 这篇**完全召不回**（概念级检索）⇒ 优先级最高 |
| `partial`（缺一部分） | **10,267 篇** | 缺的那几块召不回，其余能召 ⇒ 优先级次之 |
| `ok`（块块有） | 8,366 篇 | 无缺口 |
| `empty`（压根没有正文块） | 0 篇 | 无从谈向量（⛔ 不是「缺向量」） |

⇒ 「10,596 篇有缺口」这句话**掩盖了**「329 篇完全召不回」这件事
⇒ ⇒ 欠账那一行必须**分档**。

## 钉住的五条

1. **四档都要在**（`ok` / `partial` / `none` / `empty`），一档都不能少
   —— 少一档 = 把那档的用户藏起来。
2. ⚖ **口径与卡片徽章同一份判定** ⇒ 同一篇论文在徽章上与在欠账里
   **必须落在同一档**（判据逐篇核对）⇒ 两处不可能分家（D9 的教训）。
3. ⚖ **老字段不许变**：`blocks`（缺块数）与 `papers`（至少缺一块的篇数）
   的口径**逐位保持** ⇒ `papers` ≡ `partial` + `none`。
4. ⚠ **「量不到」不许写成 0**：库里没有 `embeddings` 表 ⇒ `states` 是 **None**
   且 `state == "missing"`（⛔ 不是全 0 —— 「没有向量腿」≠「有缺口」）。
5. ⚖ **代价不许涨**：改成「一趟聚合代替两趟」⇒ 缺块数与缺篇数都从
   同一趟 `GROUP BY paper_id` 顺带得出 ⇒ 成本不增（真库那条腿热缓存
   约 800 ms、冷缓存 110 s ⇒ **绝不能**再加一趟）。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library  # noqa: E402

#: 四篇论文，各占一档：
#:   p_ok      2 块，**都有**向量        ⇒ `ok`
#:   p_partial 2 块，**只有 1 块**有向量 ⇒ `partial`（缺 1 块）
#:   p_none    1 块，**没有**向量        ⇒ `none`（缺 1 块）
#:   p_empty   **没有块**                ⇒ `empty`（⛔ 不是「缺向量」）
CHUNKS = {
    "p_ok": [("1. Intro", "Full text block one for the ok paper.")],
    "p_partial": [("1. Intro", "Full text block one for the partial paper."),
                  ("2. Method", "Full text block two for the partial paper.")],
    "p_none": [("1. Intro", "Full text block for the paper without vectors.")],
    "p_empty": [],
}

#: 有向量的块：p_ok 的**两块** + p_partial 的**一块**
VECTORIZED = {("p_ok", 0), ("p_ok", 1), ("p_partial", 0)}


def _make_db(path, with_embeddings=True):
    c = sqlite3.connect(str(path))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, "
        "year INTEGER, url TEXT, source TEXT, meta_json TEXT, added_at REAL);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, "
        "text TEXT, section TEXT, tokens INTEGER);"
    )
    if with_embeddings:
        c.execute("CREATE TABLE embeddings (chunk_id INTEGER, dim INTEGER, "
                  "vector BLOB, model TEXT)")
    for i, pid in enumerate(sorted(CHUNKS)):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, "论文 %s" % pid, "摘要", 2025, "u", "arxiv",
                   json.dumps({}, ensure_ascii=False), float(10 - i)))
        for seq, (section, text) in enumerate(CHUNKS[pid]):
            cur = c.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens)"
                " VALUES (?,?,?,?,?)", (pid, seq, text, section, len(text) // 4))
            if with_embeddings and (pid, seq) in VECTORIZED:
                c.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                          (cur.lastrowid, 4, b"\x00" * 16, "bge-m3"))
    c.commit()
    c.close()


def _plain(resp):
    if hasattr(resp, "body"):
        return json.loads(resp.body)
    return resp


@pytest.fixture()
def db(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p)
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


@pytest.fixture()
def db_no_embeddings(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p, with_embeddings=False)
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


@pytest.fixture()
def db_all_vectorized(tmp_path, monkeypatch):
    """⚖ **一篇都不缺**的库 ⇒ 用来钉「缺口为 0 时不许说「这些块没有向量」」。

    ⚠⚠ 这正是原来那句**静态** `what` 说假话的地方：
    原文「这些块没有向量 ⇒ 概念级检索召不回它们（聊天那条路）」
    ⇒ **缺口为 0 时它照样这么说** ⇒ 面板在骗人。
    """
    p = tmp_path / "papers.db"
    c = sqlite3.connect(str(p))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, "
        "year INTEGER, url TEXT, source TEXT, meta_json TEXT, added_at REAL);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, "
        "text TEXT, section TEXT, tokens INTEGER);"
        "CREATE TABLE embeddings (chunk_id INTEGER, dim INTEGER, vector BLOB, model TEXT);"
    )
    c.execute("INSERT INTO papers VALUES ('p1','论文','摘要',2025,'u','arxiv','{}',1.0)")
    for seq in range(2):
        cur = c.execute("INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                        "VALUES ('p1',?,?,?,?)", (seq, "正文 " * 20, "1. Intro", 5))
        c.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                  (cur.lastrowid, 4, b"\x00" * 16, "bge-m3"))
    c.commit()
    c.close()
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


def _gap(db):
    payload = _plain(library.debts())
    # ⚖ 用 `.get` 取分档 ⇒ 旧代码（没有这个字段）判红是**断言失败**，
    #   而不是 KeyError（那样看不出「缺的是哪个字段」）。
    gap = payload["debts"]["vector_gap"]
    gap["states"] = gap.get("states")
    return gap


def test_向量缺口必须分四档报(db):
    """⚖ 四个档位**一个都不能少**（少一档 = 把那档的用户藏起来）。

    ⚖⚠ **还必须钉住「哪一篇在哪一档」** —— 只钉「每档几篇」是不够的：
    实测过一次，`none` 与 `partial` 互换时**每档的篇数一模一样**
    （一篇全缺 + 一篇部分缺 ⇒ 换档后还是 1 : 1）⇒ 只数篇数的那条判据**恒绿**
    ⇒ ⇒ 这里把**逐篇的档位**也写死。
    """
    states = _gap(db)["states"]
    assert states == {"ok": 1, "partial": 1, "none": 1, "empty": 1}, states
    # ⚖ 逐篇的档位（`p_none` = 一条向量都没有 ⇒ 必须落在 `none` 档）
    payload = _plain(library.list_papers(limit=50))
    per_paper = {p["id"]: (p.get("vector") or {}).get("state")
                 for p in payload["papers"]}
    assert per_paper.get("p_none") == "none", per_paper
    assert per_paper.get("p_partial") == "partial", per_paper


def test_老字段的口径逐位不变(db):
    """⚖ `blocks` = 缺块数（p_partial 1 + p_none 1 = 2）· `papers` = 至少缺一块的篇数。"""
    gap = _gap(db)
    assert gap["blocks"] == 2, gap
    assert gap["papers"] == 2, gap
    # ⚖ 口径自洽：缺篇数 ≡ partial + none（⛔ 不含 ok、⛔ 不含 empty）
    assert gap["papers"] == gap["states"]["partial"] + gap["states"]["none"], gap


def test_分母不许被改坏(db):
    """⚖⚠ **分母（`of_blocks` / `of_papers`）不许被循环里的局部量覆盖**。

    ⚖ 实测踩到过一次：分档那个循环里把局部量命名为 `n_chunks`
    ⇒ 循环一结束，外层的「全库总块数」就变成**最后一篇的块数**
    ⇒ 响应里的 `of_blocks` 从 4 变成 2 ⇒ **分母被改坏**
    ⇒ 而「缺块数/缺篇数」两个数**照旧是对的** ⇒ 只盯那两个数**抓不到**
    ⇒ ⇒ 这一条专门盯分母。

    ⚖⚠ **这条对着改动前的代码也是绿的**（HEAD 的分母本来就是对的）⇒
    ⇒ 它是**回归护栏** ⇒ 它的牙齿由**变异 M11**（把局部量改回 `n_chunks`）证明。
    """
    gap = _gap(db)
    assert gap["of_blocks"] == 4, gap      # 夹具：p_ok 1 + p_partial 2 + p_none 1
    assert gap["of_papers"] == 4, gap      # 夹具：4 篇（p_empty 没有块）


def test_徽章与欠账必须是同一档(db):
    """⚖⚠ 同一篇论文，在卡片徽章上与在欠账面板里**必须落在同一档**。

    ⇒ 这一条钉住「一份判定」：`_vector_state_of` 被两边共用。
    """
    payload = _plain(library.list_papers(limit=50))
    card_states = {p["id"]: (p.get("vector") or {}).get("state")
                   for p in payload["papers"]}
    assert card_states == {"p_ok": "ok", "p_partial": "partial",
                            "p_none": "none", "p_empty": "empty"}, card_states
    # 欠账面板的每一档，篇数必须等于卡片上落在那一档的篇数
    counts = {}
    for st in card_states.values():
        counts[st] = counts.get(st, 0) + 1
    assert _gap(db)["states"] == counts


def test_量不到时是None不是零(db_no_embeddings):
    """⚠ 没有 `embeddings` 表 ⇒ 分档是 **None**（⛔ 不是全 0）。

    ⚖⚠ **这条对着改动前的代码是绿的** ⇒ 它是**回归护栏**（守住老行为），
    不是「先红」那类 ⇒ 它的牙齿由**变异 M3**（把 None 写成全 0）证明。
    """
    gap = _gap(db_no_embeddings)
    assert gap["state"] == "missing", gap
    assert gap["states"] is None, gap
    assert gap["blocks"] is None and gap["papers"] is None, gap


def test_口径要写在响应里(db):
    """⚖ `basis` 里必须写清「分档是按什么算的」⇒ 前端不许自己编一套。"""
    basis = _gap(db)["basis"]
    assert "LEFT JOIN embeddings" in basis, basis
    assert "ok/partial/none/empty" in basis, basis


def test_这是什么必须按分档说(db):
    """⚖⚖ **「这是什么」不许写死**（2026-10-22 改）。

    ⚖ 原来那句是**静态**的「这些块没有向量 ⇒ 概念级检索召不回它们」
    ⇒ ① 缺口为 0 时它仍说「这些块没有向量」（**假话**）
    ⇒ ② 它把**后果完全不同**的两件事混成一句
    （「一条向量都没有」= 整篇召不回 · 「缺一部分」= 只召不回一部分）

    ⇒ 现在必须**按真实情况说话** ⇒ 这里逐条钉住。
    """
    what = _gap(db)["what"]
    assert "一条向量都没有" in what, what
    assert "整篇召不回" in what, what
    assert "缺一部分" in what, what
    assert "只召不回" in what, what
    # ⛔ 旧的静态句不许回来
    assert "这些块没有向量" not in what, what
    # ⚖ **这一句不许带篇数**（篇数由前端那一行按档排版 ⇒ 同一行不许两遍数字）
    assert "1 篇" not in what, what


def test_缺口为零时不许说这些块没有向量(db_all_vectorized):
    """⚠⚠ **零缺口 ⇒ 不许说「这些块没有向量」**（原来那句是写死的 ⇒ 会说假话）。"""
    gap = _gap(db_all_vectorized)
    assert gap["blocks"] == 0 and gap["papers"] == 0, gap
    assert gap["states"]["ok"] == 1, gap
    assert "没有向量" not in gap["what"], gap
    assert "没有缺口" in gap["what"], gap


def test_量不到时那一句也不许说召不回(db_no_embeddings):
    """⚠ **量不到 ⇒ 不许说「召不回」**（那是把「不知道」说成「坏」）。"""
    what = _gap(db_no_embeddings)["what"]
    assert "量不到" in what, what
    assert "召不回" not in what, what
