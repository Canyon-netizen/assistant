# -*- coding: utf-8 -*-
"""面板检索的**块级命中**：搜到了哪一段、在哪一节、为什么是这个名次。

## 这个功能解决什么

⚠ 2026-10-19 实测（真库 6.5 GB / 1,091,452 块 / 18,886 篇）：
面板 FTS 腿「每篇的最佳命中块」里

    TEXT 76.4% · **REFERENCE 22.1%** · MATHMARK 0.7% · HEADING 0.7%

⇒ **每 5 篇里就有 1 篇，界面把一条参考文献条目当「命中」端给用户**。
⚠ 而向量腿 `retrieve()` 早就有这道过滤（`indexer/search.py`
`_reference_chunk_ids`）—— **面板这条腿没有**，两个口径、两种结果。

⚠ 而且面板原来只给**篇级**的 `MIN(f.rank)`：用户看到「搜到了这篇」，
看不到「**是哪一段**命中」「在哪一节」「为什么是这个名次」。

## 钉住的九条

1. **只在参考文献里命中的论文不进正文命中**，且这个篇数要**如实报出来**
   （`hit_summary.refs_only`）—— 不说，用户会以为系统吞了结果。
2. **命中块挂在每张卡片上**：类别 / 原文 / 出处（小节名 + 段序）/ 分数 / 命中词 /
   这篇一共命中几个块。
3. **命中的必须是能读下去、能引用的正文段**；不是正文就**如实标注类别**，
   并另给一段**就近的可读正文**（不带分数 —— 分数是命中块自己的）。
4. **命中词来自引擎**（FTS5 `highlight()`），不是前端自己猜的。
5. **facet 与列表必须同一个口径**（同一条表达式 + 同一道正文过滤），
   否则会出现「列表 3 篇、年份面板 6 篇」这种面板自己跟自己打架。
6. **总览与列表一致**（`hit_summary.papers == total == facet 计数之和`）。
7. **没有查询词就不挂 hit**（不挂空壳）。
8. **抽取痕迹（控制字符）不许进正文**—— 剥掉标记，公式本身保留。
9. **降级路径不许崩**：没有 `chunks_fts` 时如实降级，且没有 hit。

## 变异清单（`.runtime/mut_hit_blocks.py`）
M1 把正文过滤去掉            → 判红（参考文献命中的论文回来了）
M2 `refs_only` 恒为 0        → 判红（欠账不可见）
M3 facet 用回桥接表达式      → 判红（facet 与列表口径分家）
M4 命中词恒为空              → 判红（"为什么" 少一半）
M5 命中块挂到别的论文上      → 判红（出处与分数对不上）
M6 非正文命中不给就近正文    → 判红（用户拿不到能读的段落）
M7 控制字符不剥              → 判红（正文里出现不可见字符）
M8 无查询词也挂 hit          → 判红（空壳）
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library  # noqa: E402

SEED = ["p1", "p2", "p3", "p4", "p5"]

#: 每篇的年份（用于 facet 口径那条）
YEAR = {"p1": 2024, "p2": 2024, "p3": 2025, "p4": 2025, "p5": 2024}

#: 每篇的块：`(seq, section, text)`
#:
#: ⚠ 刻意造出四种形态，每一种都对应一个「不许直接当命中」的类别：
#:   p1 正文块含短语 + 参考文献块也含短语  → 命中必须落在**正文**那块
#:   p2 **只有**参考文献块                 → 整篇不许进正文命中
#:   p3 分别含 multi / agent（不含短语）  → 只命中词级 OR ⇒ 不许进列表
#:   p4 正文块含短语 + 标题碎片块         → 标题碎片不许当命中
#:   p5 正文块 + **公式区**块（短语出现两次）→ 最佳命中落在公式区
CHUNKS = {
    "p1": [
        (0, "1. Introduction",
         "We study multi agent systems for long horizon planning tasks and report "
         "the full evaluation protocol used in every experiment of this paper."),
        (1, "References",
         "Smith, J. Multi agent coordination at scale, NeurIPS 2024. multi agent "
         "benchmarks are widely used across the literature of the last decade."),
    ],
    "p2": [
        (0, "References",
         "Doe, A. A survey of multi agent systems, ICML 2023, pages 1 to 40."),
    ],
    "p3": [
        (0, "2. Method",
         "The multi controller dispatches tasks across several workers inside the "
         "framework that we describe in detail throughout this section of the paper."),
        (1, "3. Experiments",
         "Each agent is evaluated separately on the benchmark suite with fixed "
         "random seeds so that the comparison between systems remains meaningful."),
    ],
    "p4": [
        (0, "1. Introduction",
         "Multi agent evaluation requires careful bookkeeping of every rollout "
         "budget that is spent while the policies are being trained from scratch."),
        (1, "1. Introduction",
         "4.2 Related Work"),
    ],
    "p5": [
        (0, "1. Introduction",
         "The multi agent objective used in our experiments is stated explicitly "
         "below together with the notation that we follow in the rest of the paper."),
        (1, "2. Method",
         "multi agent objective \x00 derivation \x01 multi agent objective \x02 end \x03"),
    ],
}


def _make_db(path, with_fts=True):
    c = sqlite3.connect(str(path))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, "
        "year INTEGER, url TEXT, source TEXT, meta_json TEXT, added_at REAL);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, "
        "text TEXT, section TEXT, tokens INTEGER);")
    if with_fts:
        # ⚠ 与真库**同一个 schema**（`chunk_id` 是 UNINDEXED 列）
        c.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                  "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                  "tokenize='unicode61')")
    from indexer.search import cjk_segment
    for i, pid in enumerate(SEED):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, "论文 %s" % pid, "摘要：多智能体协作", YEAR[pid], "u",
                   "arxiv", json.dumps({"categories": {"task": ["rl_agents"]}},
                                        ensure_ascii=False),
                   float(len(SEED) - i)))
        for seq, section, text in CHUNKS[pid]:
            cur = c.execute("INSERT INTO chunks (paper_id, seq, text, section, tokens)"
                            " VALUES (?,?,?,?,?)",
                            (pid, seq, text, section, len(text) // 4))
            if with_fts:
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


@pytest.fixture()
def db_no_fts(tmp_path, monkeypatch):
    p = tmp_path / "nofts.db"
    _make_db(p, with_fts=False)
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


@pytest.fixture()
def db_old_schema(tmp_path, monkeypatch):
    """⚠ **旧版库的 schema**：`chunks` 没有 `section` 列、`chunks_fts` 没有
    `chunk_id` 列 ⇒ 「只留正文」过滤与命中块**都做不了**。

    ⚠ 实测（2026-10-19）：不加这个探测，面板会直接
    「查询失败（OperationalError）」—— **一个能用的库变成不能用**。
    """
    p = tmp_path / "old.db"
    c = sqlite3.connect(str(p))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, "
        "year INTEGER, url TEXT, source TEXT, meta_json TEXT, added_at REAL);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, "
        "text TEXT);"
        "CREATE VIRTUAL TABLE chunks_fts USING fts5(text, paper_id UNINDEXED, "
        "tokenize='unicode61');")
    from indexer.search import cjk_segment
    for i, pid in enumerate(SEED):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, "论文 %s" % pid, "摘要：多智能体协作", YEAR[pid], "u",
                   "arxiv", json.dumps({"categories": {"task": ["rl_agents"]}},
                                        ensure_ascii=False), float(len(SEED) - i)))
        body = "多智能体 body %s 这是一段足够长的正文用来命中查询" % pid
        c.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?,?,?)",
                  (pid, 0, body))
        c.execute("INSERT INTO chunks_fts (text, paper_id) VALUES (?,?)",
                  (cjk_segment(body), pid))
    c.commit()
    c.close()
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


def _ids(res):
    return [p["id"] for p in res["papers"]]


def _by_id(res):
    return {p["id"]: p for p in res["papers"]}


# ─────────────────── ① 参考文献命中的论文不进正文命中 ───────────────────

def test_只在参考文献里命中的论文不进结果(db):
    """⚠ 核心那条：p2 唯一的命中在 References 段 ⇒ 它的命中**不是这论文自己的内容**。"""
    res = library.list_papers(q="multi agent", limit=10)
    assert res["degraded"] is False, res.get("degraded_reason")
    assert "p2" not in _ids(res), _ids(res)


def test_参考文献里的那条不是命中块(db):
    """p1 的参考文献块也含短语 ⇒ 命中块必须落在**正文**那一块上。"""
    res = library.list_papers(q="multi agent", limit=10)
    hit = _by_id(res)["p1"]["hit"]
    assert hit["section"] == "1. Introduction", hit
    assert hit["kind"] == "body", hit


def test_被排除的篇数要如实报出来(db):
    """⚠ 不报这个数，用户会以为系统吞了结果。"""
    res = library.list_papers(q="multi agent", limit=10)
    hs = res["hit_summary"]
    assert hs is not None, res.get("hit_summary")
    assert hs["refs_only"] == 1, hs
    assert hs["papers"] == res["total"], (hs, res["total"])


def test_fulltext_counts_a_citation_only_paper_once_when_no_body_matches(db):
    from contextlib import closing

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    references = [
        ('References', 'bicurricular zygomethod bibliography without a body match.'),
        ('Methods', ('bicurricular zygomethod was studied by Smith, J. and Doe, A. in Proceedings of '
                     'NeurIPS, 2020. Another one by Brown, K. appeared in ICML, 2021. '
                     'More refs: Lee, D. ACL 2022.')),
    ]
    with closing(sqlite3.connect(db)) as conn, conn:
        for seq, (section, text) in enumerate(references, 20):
            chunk = conn.execute(
                'INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)',
                ('p2', seq, text, section, len(text) // 4),
            )
            conn.execute('INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)',
                         (text, chunk.lastrowid, 'p2'))

    app = FastAPI()
    library.register_library_routes(app)
    with TestClient(app) as client:
        response = client.get('/api/papers', params={'q': 'bicurricular zygomethod'})

    assert response.status_code == 200
    result = response.json()
    assert result['papers'] == []
    assert result['hit_summary']['body_filter'] == 'on'
    assert result['hit_summary']['refs_only'] == 1


# ─────────────────── ② 命中块挂在每张卡片上 ───────────────────

def test_每张卡片都挂着命中块(db):
    res = library.list_papers(q="multi agent", limit=10)
    for p in res["papers"]:
        assert "hit" in p, p["id"]
        h = p["hit"]
        for k in ("kind", "text", "section", "seq", "rank", "terms", "n_hits"):
            assert k in h, (p["id"], k, h)


def test_命中块带原文出处与分数(db):
    res = library.list_papers(q="multi agent", limit=10)
    h = _by_id(res)["p1"]["hit"]
    assert h["section"] == "1. Introduction", h
    assert isinstance(h["seq"], int), h
    assert isinstance(h["rank"], float), h
    assert "multi agent systems" in h["text"], h["text"]


def test_命中块数按这一篇算(db):
    """p1 命中 2 块（正文 + 参考文献）⇒ **正文口径**下只有 1 块。"""
    res = library.list_papers(q="multi agent", limit=10)
    by = _by_id(res)
    assert by["p1"]["hit"]["n_hits"] == 1, by["p1"]["hit"]
    # p5：正文块 + 公式块（两块都是正文腿的命中）
    assert by["p5"]["hit"]["n_hits"] == 2, by["p5"]["hit"]


def test_按相关性排时分数是降序的(db):
    res = library.list_papers(q="multi agent", limit=10, sort="relevance")
    ranks = [p["hit"]["rank"] for p in res["papers"]]
    assert ranks == sorted(ranks), ranks


# ─────────────────── ③ 非正文的命中要如实标注，并给就近正文 ───────────────────

def test_公式区命中如实标注且给就近正文(db):
    """⚠ p5 的最佳命中落在公式区（短语出现两次 ⇒ BM25 更高）。
    ⚠ 它**留在结果里**（这篇确实在讲 multi agent），
    ⚠ 但必须如实说「命中在公式区」，并另给一段**能读的**就近正文。"""
    res = library.list_papers(q="multi agent", limit=10)
    h = _by_id(res)["p5"]["hit"]
    assert h["kind"] == "math", h
    assert h["context"], h
    assert "multi agent objective" in h["context"]["text"], h["context"]
    # ⚠ 就近正文**不带分数** —— 分数是命中块自己的。
    assert "rank" not in h["context"], h["context"]


def test_正文里不出现抽取痕迹(db):
    """⚠ 控制字符是抽取痕迹，原样送到前端会显示成不可见字符。"""
    res = library.list_papers(q="multi agent", limit=10)
    for p in res["papers"]:
        for t in (p["hit"]["text"], (p["hit"].get("context") or {}).get("text", "")):
            assert not any(ord(ch) < 32 and ch not in "\t\n\r" for ch in t), \
                (p["id"], repr(t[:120]))


def test_标题碎片不会被当成命中(db):
    """p4 有一块只有 '4.2 Related Work' ⇒ 命中块不能是它。"""
    res = library.list_papers(q="multi agent", limit=10)
    h = _by_id(res)["p4"]["hit"]
    assert h["kind"] == "body", h
    assert "Related Work" not in h["text"][:20], h["text"]


# ─────────────────── ④ 命中词来自引擎 ───────────────────

def test_命中词来自引擎(db):
    res = library.list_papers(q="multi agent", limit=10)
    terms = _by_id(res)["p1"]["hit"]["terms"]
    assert terms, res["papers"][0]["hit"]
    low = [t.lower() for t in terms]
    # ⚠ 引擎可能把短语整体标成一段（实测 'multi agent'），
    # ⚠ 也可能逐词标（词级 OR 档）⇒ 两种形态都算数。
    assert "multi agent" in low or ("multi" in low and "agent" in low), terms


# ─────────────────── ⑤⑥ facet 与列表同口径 ───────────────────

def test_年份facet与列表同口径(db):
    """⚠ facet 若用回「词级 OR」表达式，2024 会数成 4 篇、2025 数成 2 篇
    （p3 会被算进去）⇒ 与列表的 3 篇对不上。"""
    res = library.list_papers(q="multi agent", limit=10)
    years = res["facets"]["year"]
    assert sum(years.values()) == res["total"], (years, res["total"])
    assert years.get("2024") == 2, years
    assert years.get("2025") == 1, years


def test_列表与总览与facet三处一致(db):
    res = library.list_papers(q="multi agent", limit=10)
    assert res["hit_summary"]["papers"] == res["total"] == len(res["papers"])
    assert sum(res["facets"]["year"].values()) == res["total"]


def test_只命中词级OR的论文不进列表(db):
    """p3 分别含 multi 与 agent（不含短语）⇒ 只中 OR 形式。
    ⚠ 列表用的是**短语**那条 ⇒ p3 不在列表里。"""
    res = library.list_papers(q="multi agent", limit=10)
    assert "p3" not in _ids(res), _ids(res)


# ─────────────────── ⑦ 没有查询词就不挂 hit ───────────────────

def test_没有查询词时没有命中块(db):
    res = library.list_papers(limit=10)
    for p in res["papers"]:
        assert "hit" not in p, p["id"]
    assert res["hit_summary"] is None, res["hit_summary"]


# ─────────────────── ⑨ 降级路径 ───────────────────

def test_没有全文索引表时如实降级(db_no_fts):
    res = library.list_papers(q="multi agent", limit=10)
    assert res["degraded"] is True, res
    assert res.get("degraded_reason"), res
    assert res.get("papers") == [], res.get("papers")


# ─────────────────── ⑩ 老库缺列：退回去，不崩 ───────────────────

def test_老库缺列时面板照常用(db_old_schema):
    """⚠ 实测（2026-10-19）：`chunks` 没有 `section` 列时，
    直接 JOIN 就是 `no such column` ⇒ **整个面板变成「查询失败」**。
    ⚖ 面板的第一条契约是「**库能用就是能用**」⇒ 缺列就退回去。"""
    res = library.list_papers(q="多智能体", limit=10)
    assert res["degraded"] is False, res.get("degraded_reason")
    assert res["total"] > 0, res["total"]


def test_老库缺列时没有命中块且说清为什么(db_old_schema):
    """⚠ 不许静默：用户看到「参考文献也进了结果」却不知道为什么。"""
    res = library.list_papers(q="多智能体", limit=10)
    for p in res["papers"]:
        assert "hit" not in p, p["id"]
    hs = res["hit_summary"]
    assert hs is not None, res.get("hit_summary")
    assert hs["body_filter"] != "on", hs
    assert "section" in hs["body_filter"], hs


def test_workbench_metadata_scope_finds_papers_without_body_chunks(db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from db.indexer.paper_schema import rebuild_papers_fts

    with sqlite3.connect(db) as conn:
        conn.execute(
            'CREATE VIRTUAL TABLE papers_fts USING fts5(title, abstract, paper_id UNINDEXED)')
        conn.execute(
            'INSERT INTO papers(id, title, abstract, year) VALUES (?, ?, ?, ?)',
            ('metadata-only', 'Evidence Fidelity for Retrieval',
             '只用摘要也能检索稀疏索引', 2026),
        )
        rebuild_papers_fts(conn)

    app = FastAPI()
    library.register_library_routes(app)
    with TestClient(app) as client:
        title = client.get('/api/papers', params={'q': 'Evidence Fidelity', 'scope': 'metadata'})
        abstract = client.get('/api/papers', params={'q': '稀疏索引', 'scope': 'metadata'})
        body = client.get('/api/papers', params={'q': 'Evidence Fidelity'})
        assert title.status_code == abstract.status_code == body.status_code == 200
        assert _ids(title.json()) == _ids(abstract.json()) == ['metadata-only']
        assert title.json()['facets']['year'] == {'2026': 1}
        assert 'hit' not in title.json()['papers'][0]
        assert _ids(body.json()) == []


def test_workbench_metadata_scope_reports_legacy_index_and_accepts_exact_id(db_no_fts):
    response = library.list_papers(q='P1', scope='metadata')

    assert response['degraded'] is True
    assert response['degraded_reason']
    assert _ids(response) == ['p1']
