# -*- coding: utf-8 -*-
"""`sort=research`（按「研究相关名次」排序）—— 用户 2026-10-19 拍板的那一档。

## 这个功能解决什么

论文库原来只有四档排序：时间 / 相关性（BM25）/ 语义相关性 / 评分 / 标题。
其中「评分」排的是**历史遗留的 DPR 分**（量纲不统一，0-1 与 1-10 混在一列），
「相关性」排的是「含这些词的论文」——
⚠ **没有一档在回答科研人真正关心的问题**：
「在我这个研究方向上，这篇论文排第几？为什么？」

这一档排的就是那个。口径（用户拍板「A 相关优先」）：

    total = 0.60 × 标签匹配度 + 0.25 × venue 证据强度 + 0.15 × 证据档

## 钉住的七条

1. **不需要查询词**。它排的是「与我的研究方向有多相关」，不是「与这句查询有多相关」
   ⇒ 与 `relevance` / `interest` 那两档**必须**区别对待（那两档无 q 就如实报错）。
2. **没有标签信号的论文没有名次，但一个都不许丢**（「缺信号 ≠ 0 分」）。
3. **同分同名次，且同分组大小要写出来**。真库实测最大同分组 **6,137 篇** ——
   稠密排名会把那 6,137 篇渲染成「第 1,234 名」…「第 7,370 名」，
   看上去各有各的名次，而它们**一个名次都没有**。
4. **卡片上必须挂名次明细**（名次 / 同分人数 / 命中的标签 / venue 档 / 证据档 / 理由）——
   用户要的是「逐项显示名次来源」，不是只给一个名次号。
5. **公式只有一份定义**（`core/research_rank.py`），CLI 与后端共用。
6. **缺 `meta_json` 的库要 400 + 原因**，⛔ 不能静默退成时间序。
7. **别的一档不许白算名次**（也不许挂 `research` 字段）——
   算名次要读全库 meta_json，用户没选那一档时它用不上。

## 变异清单（`.runtime/mut_research_sort.py`）
M1 把「无标签 ⇒ 沉底」改成「过滤掉」   → 判红（论文被丢）
M2 把竞争排名改成稠密排名             → 判红（同分论文名次号被拆开）
M3 排序键从 `total` 改成 `rank`       → 判红（同分组内次序丢失 ⇒ 翻页跳）
M4 删掉 `tied` 字段                   → 判红（并列规模不可见）
M5 把 `sort=research` 也加上「无 q 就报错」→ 判红（这一档本来就不需要 q）
M6 缺 meta_json 时静默退成时间序       → 判红（骗人）
M7 在别的排序档也算名次               → 判红（白付 0.2 s）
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
from core.research_rank import research_focus_labels  # noqa: E402

#: 关注集 = 产品自带的 13 个研究方向（`db/arxiv_pull.FIELD_RULES` 的 label）。
#: ⚠ 判据**不写死**这 13 个名字 —— 从生产代码取，
#:    免得产品改了词表判据就假红（那是「测试自己过期」，不是缺陷）。
FOCUS = research_focus_labels()
assert "rl_agents" in FOCUS and "llm_reasoning" in FOCUS, FOCUS

SEED = ["p1", "p2", "p3", "p4", "p5", "p6", "p7"]


def _meta(task=None, method=None, venue_level=None, evidence=None,
          chunk_basis="fulltext"):
    m = {}
    if task is not None or method is not None:
        m["categories"] = {"task": task or [], "method": method or []}
    if venue_level is not None or evidence is not None:
        m["venue_status"] = {}
        if venue_level is not None:
            m["venue_status"]["level"] = venue_level
        if evidence is not None:
            m["venue_status"]["evidence"] = evidence
    if chunk_basis is not None:
        m["chunk_basis"] = chunk_basis
    return json.dumps(m, ensure_ascii=False)


#: 七篇论文，覆盖：头名 / 同分对 / 降权 / 只读摘要 / 无标签。
#: ⚠ `added_at` 故意**倒着**给（p7 最新）⇒ SQL 默认序是 p7..p1，
#:    这样「按名次排」与「按时间排」结果必然不同，判据才有牙齿。
_META = {
    "p1": _meta(task=["rl_agents", "llm_reasoning"], venue_level="accepted",
                evidence="pmlr_official"),
    "p2": _meta(task=["rl_agents"], venue_level="accepted",
                evidence="pmlr_official"),
    "p3": _meta(task=["rl_agents"], venue_level="accepted",
                evidence="pmlr_official"),
    "p4": _meta(task=["rl_agents"], venue_level="accepted",
                evidence="pmlr_official", chunk_basis="api"),
    "p5": _meta(task=["rl_agents"], venue_level="accepted",
                evidence="arXiv comment by authors"),
    "p6": _meta(venue_level="accepted", evidence="pmlr_official"),
    "p7": _meta(),
}

#: 每篇的**块数** —— 那一轴现在由**块数现算**（2026-10-21 换轴）。
#:
#: ⚖⚠ 换轴前那一轴是 `meta_json.chunk_basis`（夹具用 `_meta(chunk_basis=)` 表达）；
#: ⚖⚠ 换轴后是**正文档**（按块数）⇒ 夹具必须用**块数**表达同一组意思：
#: ⚖   ≥4 块 ⇒ `body`（读过正文）· 1~3 块 ⇒ `abstract_only`（只有摘要）。
#: ⚖ 阈值 `BODY_FULLTEXT_MIN_CHUNKS` = 4（真库实测，见 `core/research_rank.py`）。
_CHUNKS = {
    "p1": 5, "p2": 5, "p3": 5,      # 读过正文
    "p4": 1,                         # ⚠ 只有摘要 ⇒ 权重 0.35（降一档）
    "p5": 5, "p6": 1, "p7": 1,
}


def _make_db(path, with_meta_json=True):
    c = sqlite3.connect(str(path))
    cols = ("id TEXT PRIMARY KEY, title TEXT, abstract TEXT, year INTEGER, "
            "url TEXT, source TEXT, %s, added_at REAL"
            % ("meta_json TEXT" if with_meta_json else "note TEXT"))
    c.executescript(
        "CREATE TABLE papers (%s);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, "
        "seq INTEGER, text TEXT);"
        "CREATE VIRTUAL TABLE chunks_fts USING fts5("
        "text, paper_id UNINDEXED, tokenize='unicode61');" % cols)
    for i, pid in enumerate(SEED):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, "论文 %s" % pid, "摘要：多智能体协作", 2026, "u",
                   "arxiv", _META[pid] if with_meta_json else "无 meta 列",
                   float(len(SEED) - i)))
        body = "多智能体 body %s" % pid
        # ⚖⚠ 块数**按篇给**（换轴后那一轴由块数现算 ⇒ 夹具必须这么表达）
        for seq in range(_CHUNKS.get(pid, 1)):
            c.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?,?,?)",
                      (pid, seq, body))
        from indexer.search import cjk_segment
        c.execute("INSERT INTO chunks_fts (text, paper_id) VALUES (?,?)",
                  (cjk_segment(body), pid))
    c.commit()
    c.close()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p)
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


@pytest.fixture()
def db_no_meta(tmp_path, monkeypatch):
    p = tmp_path / "nometadb.db"
    _make_db(p, with_meta_json=False)
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


def _ids(res):
    return [p["id"] for p in res["papers"]]


# ─────────────────── ① 这一档不需要查询词 ───────────────────

def test_没有查询词也能排(db):
    """⚠ 与 `relevance` / `interest` 相反：那一档无 q 必须报错，
    这一档**本来就不看查询词** ⇒ 跟着它们一起报错就是错的。"""
    res = library.list_papers(sort="research", limit=10)
    assert res["degraded"] is False, res.get("degraded_reason")
    assert len(res["papers"]) == 7


def test_有查询词时也能排且只排命中的(db):
    res = library.list_papers(q="多智能体", sort="research", limit=10)
    assert res["degraded"] is False, res.get("degraded_reason")
    assert res["total"] == 7, res["total"]


def test_combined_research_ranks_one_set_of_metadata_and_body_matches(db):
    from contextlib import closing

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.research_rank import W_BASIS, W_TAG, W_VENUE

    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE VIRTUAL TABLE papers_fts USING fts5(title, abstract, paper_id UNINDEXED)")
        conn.execute("UPDATE papers SET title = 'crossscope study' WHERE id IN ('p1', 'p2')")
        conn.execute("INSERT INTO papers_fts SELECT title, abstract, id FROM papers")
        conn.execute("ALTER TABLE chunks ADD COLUMN section TEXT")
        conn.execute("UPDATE chunks SET section = 'Methods'")
        conn.execute(
            "UPDATE chunks SET text = 'The crossscope study examines several independent cohorts.' "
            "WHERE paper_id IN ('p2', 'p3') AND seq = 0")
        conn.execute("DROP TABLE chunks_fts")
        conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5(text, chunk_id UNINDEXED, paper_id UNINDEXED)")
        conn.execute("INSERT INTO chunks_fts SELECT text, id, paper_id FROM chunks WHERE seq = 0")

    app = FastAPI()
    library.register_library_routes(app)
    query = {'q': 'crossscope study', 'scope': 'combined', 'sort': 'research'}
    with TestClient(app) as client:
        response = client.get('/api/papers', params={**query, 'limit': 2})
        next_page = client.get('/api/papers', params={**query, 'limit': 2, 'offset': 2})
        excluded = client.get('/api/papers', params={**query, 'body_grade': 'abstract_only'})

    assert response.status_code == next_page.status_code == 200
    first = response.json()
    second = next_page.json()
    papers = first['papers'] + second['papers']
    assert first['degraded'] is False
    assert first['total'] == first['research_rank']['candidates'] == 3
    assert first['research_rank']['weights'] == {'tag': W_TAG, 'venue': W_VENUE, 'basis': W_BASIS}
    assert first['facets']['year'] == {'2026': 3}
    assert first['hit_summary']['papers'] == 2
    assert len(papers) == 3
    assert papers[0]['id'] == 'p1' and 'hit' not in papers[0]
    assert {paper['id'] for paper in papers[1:]} == {'p2', 'p3'}
    assert [(paper['research']['rank'], paper['research']['tied']) for paper in papers] == [(1, 1), (2, 2), (2, 2)]
    assert all(paper['hit']['section'] == 'Methods' for paper in papers[1:])
    assert excluded.json()['papers'] == []
    assert excluded.json()['facets']['body_grade'] == {'body': 3, 'abstract_only': 0, 'none': 0}


def test_combined_research_reports_partial_results_without_a_body_index(db):
    from contextlib import closing

    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE VIRTUAL TABLE papers_fts USING fts5(title, abstract, paper_id UNINDEXED)")
        conn.execute("UPDATE papers SET title = 'crossscope study' WHERE id = 'p1'")
        conn.execute("INSERT INTO papers_fts SELECT title, abstract, id FROM papers")
        conn.execute("DROP TABLE chunks_fts")

    result = library.list_papers(q='crossscope study', scope='combined', sort='research')

    assert result['degraded'] is True
    assert 'chunks_fts' in result['degraded_reason']
    assert result['hit_summary'] is None
    assert result['research_rank']['candidates'] == 1
    assert result['facets']['year'] == {'2026': 1}
    assert _ids(result) == ['p1']
    assert result['papers'][0]['research']['rank'] == 1


# ─────────────────── ② 真的按名次排 ───────────────────

def test_按名次分降序排(db):
    res = library.list_papers(sort="research", limit=10)
    # ⚠ 没有名次的两篇 `total` 是 None ⇒ 先分开看：
    #    有名次的必须严格降序，没名次的必须全在末尾。
    ranked = [p["research"]["total"] for p in res["papers"]
              if p["research"]["total"] is not None]
    unranked = [p["research"]["total"] for p in res["papers"]
                if p["research"]["total"] is None]
    assert ranked == sorted(ranked, reverse=True), ranked
    assert unranked == [None, None], unranked
    assert len(unranked) == 2, unranked
    # ⚠ 名义上「第一」是标签命中 2 个的那篇（p1），不是最新的 p7。
    assert _ids(res)[0] == "p1", _ids(res)


def test_头名是标签命中最多的那篇(db):
    res = library.list_papers(sort="research", limit=10)
    top = res["papers"][0]["research"]
    assert top["rank"] == 1, top
    assert top["tied"] == 1, top
    assert sorted(top["matched_tags"]) == ["llm_reasoning", "rl_agents"], top


def test_同分同名次且同分组大小写出来(db):
    """⚠ 核心那条：p2 与 p3 同分 ⇒ 同一个名次号，且**同分组大小必须给出来**。"""
    res = library.list_papers(sort="research", limit=10)
    by_id = {p["id"]: p["research"] for p in res["papers"]}
    assert by_id["p2"]["rank"] == by_id["p3"]["rank"], by_id
    assert by_id["p2"]["tied"] == 2, by_id
    # ⚠ 竞争排名：p1 之后是 2（p2/p3），再下一档跳到 4。
    assert by_id["p4"]["rank"] == 4, by_id
    assert by_id["p1"]["rank"] == 1, by_id


def test_没有标签信号的论文沉底但一个都不许丢(db):
    """⚠「缺信号 ≠ 0 分」：p6/p7 没有 task/method ⇒ 没有名次，
    但它们**必须留在结果里**（排在最后），不能消失。"""
    res = library.list_papers(sort="research", limit=10)
    assert set(_ids(res)) == set(SEED), sorted(_ids(res))
    by_id = {p["id"]: p["research"] for p in res["papers"]}
    assert by_id["p6"]["rank"] is None, by_id["p6"]
    assert by_id["p7"]["rank"] is None, by_id["p7"]
    # 沉底的必须在最后两格
    assert _ids(res)[-2:] == ["p6", "p7"], _ids(res)


# ─────────────────── ③ 卡片上逐项显示名次来源 ───────────────────

def test_每张卡片都挂名次明细(db):
    res = library.list_papers(sort="research", limit=10)
    for p in res["papers"]:
        r = p.get("research")
        assert r is not None, "卡片上没有 research 字段：%s" % p["id"]
        for k in ("rank", "tied", "total", "tag_score", "matched_tags",
                  "venue_level", "venue_weight", "basis", "basis_weight",
                  "reasons"):
            assert k in r, "名次明细缺 %s：%s" % (k, r)


def test_名次来源逐项都说话(db):
    """⚠ 用户要的是「逐项显示名次来源」⇒ 标签 / venue / 证据档三轴都要有理由。"""
    res = library.list_papers(sort="research", limit=10)
    by_id = {p["id"]: p["research"] for p in res["papers"]}
    p1 = " ".join(by_id["p1"]["reasons"])
    assert "标签命中 2/13" in p1, p1
    assert "rl_agents" in p1 and "llm_reasoning" in p1, p1
    assert "venue" in p1, p1
    assert "正文" in p1, p1
    # ⚠ 只读摘要的那篇必须**说**自己是摘要档，不许混进「读过正文」
    p4 = " ".join(by_id["p4"]["reasons"])
    assert "摘要" in p4, p4
    assert "未读正文" in p4, p4
    assert by_id["p4"]["basis"] == "abstract", by_id["p4"]


def test_无标签的卡片要说清为什么没有名次(db):
    res = library.list_papers(sort="research", limit=10)
    by_id = {p["id"]: p["research"] for p in res["papers"]}
    joined = " ".join(by_id["p6"]["reasons"])
    assert "标签" in joined, joined


def test_总览与关注集都在响应里(db):
    res = library.list_papers(sort="research", limit=10)
    s = res["research_rank"]
    assert s is not None, "响应里没有 research_rank 总览"
    assert s["candidates"] == 7, s
    assert s["ranked"] == 5, s        # p1..p5 有名次
    assert s["unranked"] == 2, s      # p6/p7 沉底
    assert s["distinct_scores"] >= 4, s
    assert res["research_focus"] == FOCUS, res["research_focus"]


# ─────────────────── ④ 分页不许乱 ───────────────────

def test_翻页零重叠且并列项不跳(db):
    pages = []
    for off in (0, 3, 6):
        res = library.list_papers(sort="research", limit=3, offset=off)
        pages.extend(_ids(res))
    assert len(pages) == 7, pages
    assert len(set(pages)) == 7, "翻页出现重复：%s" % pages
    assert pages[0] == "p1", pages


def test_并列组在翻页时保持同一个名次(db):
    """⚠ p2/p3 同分 ⇒ 落在两页上也必须是**同一个名次号**。"""
    r1 = library.list_papers(sort="research", limit=2, offset=0)
    r2 = library.list_papers(sort="research", limit=2, offset=2)
    by_id = {p["id"]: p["research"]["rank"] for p in r1["papers"] + r2["papers"]}
    assert by_id["p2"] == by_id["p3"], by_id


# ─────────────────── ⑤ 缺列要如实拦 ───────────────────

def test_缺meta_json的库要400并说清原因(db_no_meta):
    """⛔ 不能静默退成时间序 —— 那正是本项目反复治的骗人。"""
    res = library.list_papers(sort="research", limit=5)
    assert getattr(res, "status_code", None) == 400, res
    body = json.loads(res.body.decode("utf-8"))
    assert "meta_json" in body["error"], body


# ─────────────────── ⑥ 别的一档不许白算名次 ───────────────────

def test_别的一档不挂research也不给总览(db):
    for s in ("date", "title", "score"):
        res = library.list_papers(sort=s, limit=3)
        assert res["degraded"] is False, (s, res.get("degraded_reason"))
        for p in res["papers"]:
            assert "research" not in p, "sort=%s 不该挂名次：%s" % (s, p.get("research"))
        assert res["research_rank"] is None, "sort=%s 不该有名次总览" % s


# ─────────────────── ⑦ 公式只有一份定义 ───────────────────

def test_公式只住在core一份():
    """⚠ 抄一份必然漂移（本项目记过不止一次「同一个概念散在两处」）。"""
    import ast
    core = ROOT / "core" / "research_rank.py"
    cli = ROOT / "scripts" / "papers" / "score_papers.py"
    backend = ROOT / "app" / "backend" / "library.py"
    defs = []
    for f in (core, cli, backend):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.FunctionDef) and n.name in (
                    "score_paper", "venue_evidence_level", "tag_match"):
                defs.append((f, n.name))
    # ⚠ 这三个函数**只许**住在 core/research_rank.py 一处。
    bad = [(str(f), n) for f, n in defs if f != core]
    assert not bad, "这三个函数**不许在别处定义**（抄一份必然漂移）：%s" % bad
    assert {n for _f, n in defs} == {
        "score_paper", "venue_evidence_level", "tag_match"}, defs
    # ⚠ 后端必须**引用** core 的那份，而不是自己算。
    src = backend.read_text(encoding="utf-8")
    assert "from core.research_rank import" in src, (
        "后端必须 import core/research_rank.py 的公式，不能自己抄一份")
    assert "core.research_rank" in cli.read_text(encoding="utf-8"), (
        "CLI 必须 import core/research_rank.py 的公式，不能自己抄一份")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
