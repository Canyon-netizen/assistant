# tests/app/backend/test_body_grade_filter.py
# 用途：论文库面板能按「**正文档**」浏览 —— 点了「只有摘要」就只看到那批论文。
#
# ⚠⚠ 为什么要有这条（2026-10-20 真库实测 + 账本复核）
#
#   ① 用户的原话是「库里有什么（**可按主题、venue、证据档浏览的论文卡片**）」
#      ⇒ 「正文档」必须是**能点的筛选维度**，不只是卡片上的一枚徽章。
#      上一轮把徽章做出来了，**筛选没接** ⇒ 徽章只能看、不能用。
#
#   ② ⚠⚠ **术语撞名**：仓库里「证据档」早就有明确含义 ——
#      `core/research_rank.py` 的 `chunk_basis`（fulltext/abstract/metadata/unknown），
#      是研究相关名次三轴之一（权重 0.15）。
#      ⇒ 本轮把「库里有没有正文」这一维改叫「**正文档**」，
#        与 `chunk_basis`（抽取来源档）**明确区分**，两个词各指一件事。
#
#   ③ 真库实测：两个口径**99.96% 一致**（18,962 篇里 9 篇错位，错位处
#      `body_grade` 全对、`chunk_basis` 全错）⇒ 但它们**说的不是同一件事**：
#      `chunk_basis` 记的是「**入库那一刻**的来源」，`body_grade` 说的是
#      「**库里现在有什么**」⇒ 筛选必须按**库里现在有什么**。
#
# ⚖ 判据的口径（**尺子住在判据自己这里**）
#   · 「只有摘要」= 块数 ≤ 3；「读了正文」= 块数 ≥ 4（**不 import 产品的常量**）
#   · 阈值敏感度实测：按「块总字符 < 5,000 / 10,000 / 20,000」算
#     = 3,001 / 3,001 / 3,009 篇 ⇒ 最多差 8 篇（0.27%）⇒ 结论稳
#   · 块数分布是**双峰**：1 块 2,278 · 2 块 367 · 3 块 354 · 4~19 块仅 24 篇
#     · ≥20 块 15,939 篇 ⇒ 谷底极清晰
"""正文档这一维要能**筛**（不只是卡片上的一枚徽章）。"""
import json
import sqlite3

import pytest

from app.backend import library

#: 判据自己的口径（⛔ 不 import 产品的常量）
MAX_ABSTRACT_ONLY_CHUNKS = 3
MIN_BODY_CHUNKS = 4

#: 三档的取值（**与产品同一套词**，不引入第二套词表）
GRADES = ("body", "abstract_only", "none")


def _make_paper(conn, pid, n_chunks, chars=200):
    conn.execute("INSERT INTO papers(id,title) VALUES (?,?)", (pid, "P " + pid))
    for i in range(n_chunks):
        conn.execute(
            "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
            (pid, i, ("x" * chars) + (" %d" % i), "1 Sec", chars // 4))


@pytest.fixture
def graded_db(tmp_path, monkeypatch):
    from db import connect
    path = tmp_path / "papers.db"
    conn = connect(str(path))
    # ⚖ 边界两侧都带：3 块（摘要级上限）与 4 块（正文级下限）
    for pid, n in (("zero", 0), ("one", 1), ("three", 3), ("four", 4)):
        _make_paper(conn, pid, n)
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)
    return path


def _plain(resp) -> dict:
    """`list_papers` 出错时返回 **JSONResponse** ⇒ 取它的 body。

    ⚖ 照仓库既有的 `tests/app/backend/test_papers_hit_real_library.py::_plain`
    （同一个端点的同一种形态 ⇒ 不另造一套）。
    """
    if hasattr(resp, "body"):
        try:
            return json.loads(resp.body)
        except Exception:                      # noqa: BLE001
            return {}
    if isinstance(resp, (dict, list)):
        return resp
    return {}


def _ids(payload):
    return sorted(p.get("id") for p in (payload.get("papers") or []))


# ── ① 筛选：点了「只有摘要」就只回那批 ──────────────────────────────


@pytest.mark.parametrize("grade,expect", [
    ("abstract_only", ["one", "three"]),
    ("body", ["four"]),
    ("none", ["zero"]),
])
def test_按正文档筛选只回该档的论文(graded_db, grade, expect):
    """⚠ 这是本轮的核心：**筛选真的生效**。

    ⚖ 期望值由本判据自己的块数口径算（`_grade_of`），⛔ 不 import 产品常量。
    """
    res = _plain(library.list_papers(body_grade=grade, limit=50))
    got = _ids(res)
    assert got == expect, (
        "按 %r 筛选应当只回 %s，实为 %s" % (grade, expect, got))


def test_不筛时三档都在(graded_db):
    """⚠ 负控：加了筛选维度**不许**把默认列表改窄。"""
    res = library.list_papers(limit=50)
    assert _ids(res) == ["four", "one", "three", "zero"], \
        "默认列表变了：%s" % _ids(res)


def test_非法档位被拒而不是静默忽略(graded_db):
    """⚠⚠ 静默忽略 = 用户点了「只有摘要」却拿到**全库**，
    而界面上还显示「已筛选」⇒ 那是骗人。"""
    res = _plain(library.list_papers(body_grade="not_a_grade", limit=50))
    # ⚠⚠ **必须拒绝**（不接受「静默忽略 + 回全库」那种写法）：
    #   静默忽略 = 用户点了「只有摘要」却拿到**全库**，而界面还显示
    #   「已筛选」⇒ 用户以为自己看的是摘要级论文 ⇒ 这是**骗人**。
    #   ⚖ 面板的取值只来自 facet（只给合法值）⇒ 非法值只可能来自手敲的 URL
    #   ⇒ 明确 400 + 说清合法取值，就是最老实的做法。
    assert res.get("status") == "error", (
        "非法档位必须明确拒绝，实为 %r（若静默忽略，界面会显示「已筛选」"
        "而结果其实是全库）" % (res,))
    assert "正文档" in str(res.get("error") or ""), \
        "报错要说清是「正文档」这一维：%r" % (res.get("error"),)


def test_库里没有chunks表时如实报错(tmp_path, monkeypatch):
    """⚠⚠ 降级不许静默：没有正文块 ⇒ 这一维**不存在** ⇒ 必须说清。

    ⛔ 若默默回全库 ⇒ 用户以为筛了「读了正文」，其实筛了个空。
    """
    path = tmp_path / "nochunks.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT)")
    conn.execute("INSERT INTO papers(id,title) VALUES ('p1','P one')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(library, "db_path", lambda: path)
    res = _plain(library.list_papers(body_grade="body", limit=10))
    assert res.get("status") == "error", \
        "没有 chunks 表时应当明确报错（%r）" % (res,)
    assert "正文块" in str(res.get("error") or ""), \
        "报错要说清缺的是正文块：%r" % (res.get("error"),)


# ── ② facets：这一维要有可点的计数，且**不受自己筛选影响** ────────────


def test_facets里有正文档这一组的三档计数(graded_db):
    res = _plain(library.list_papers(limit=50))
    facets = res.get("facets") or {}
    bucket = facets.get("body_grade")
    assert isinstance(bucket, dict), \
        "facets 里没有 body 这一组（%r）⇒ 界面上没有可点的筛选器" % (
            sorted(facets),)
    assert bucket.get("body") == 1, "读过正文应当 1 篇，实为 %r" % bucket.get("body")
    assert bucket.get("abstract_only") == 2, \
        "只有摘要应当 2 篇（1 块 + 3 块），实为 %r" % bucket.get("abstract_only")
    assert bucket.get("none") == 1, "无正文应当 1 篇，实为 %r" % bucket.get("none")


def test_facets计数不受自己这一维的筛选影响(graded_db):
    """⚖ 标准 faceted search 行为：算某一维时**跳过它自己**的过滤。

    ⇒ 选中「只有摘要」后，侧栏里「读了正文 N 篇」仍要是全量口径，
      否则用户点不动另一个档（它显示 0 篇）。
    """
    res = _plain(library.list_papers(body_grade="abstract_only", limit=50))
    bucket = (res.get("facets") or {}).get("body_grade") or {}
    assert bucket.get("body") == 1, \
        "选中「只有摘要」后 facets 仍应报「读了正文 1 篇」，实为 %r" % bucket
    assert bucket.get("abstract_only") == 2, \
        "facets 的「只有摘要」计数不该被自己筛掉，实为 %r" % bucket


# ── ③ 真库：这一维的计数必须与判据自己的 SQL 一致 ────────────────────


@pytest.fixture
def real_grading(real_library_db, monkeypatch):
    """把产品与判据都指到**同一份真库**。

    ⚠⚠ 根 `conftest.py` 把 `ASSISTANT_DATA_DIR` **和** `PAPERS_DB` 都指向沙箱
    ⇒ pytest 里 `library.db_path()` 拿到的**不是真库**
    ⇒ 两边不是同一个数据集时，判据报的是**假红**（2026-10-20 实测踩过）。
    """
    if not real_library_db.exists():
        pytest.skip("需要真库")
    monkeypatch.setattr(library, "db_path", lambda: real_library_db)
    return real_library_db


def test_装置自证_跑的是真库(real_grading):
    conn = sqlite3.connect("file:%s?mode=ro" % real_grading, uri=True)
    try:
        n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        n_papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    finally:
        conn.close()
    assert n_chunks > 1_000_000, "块数不像真库（%d）⇒ 装置指错了库" % n_chunks
    assert n_papers > 10_000, "篇数不像真库（%d）⇒ 装置指错了库" % n_papers


def _stored_grade_totals(conn):
    counts = dict(conn.execute(
        "SELECT p.id, COUNT(c.paper_id) FROM papers p "
        "LEFT JOIN chunks c ON c.paper_id=p.id GROUP BY p.id"
    ))
    has_receipts = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name='paper_index_content'"
    ).fetchone()
    certified = dict(conn.execute("SELECT paper_id, grade FROM paper_index_content")) if has_receipts else {}
    want = dict.fromkeys(GRADES, 0)
    for paper_id, n in counts.items():
        legacy = "body" if n >= MIN_BODY_CHUNKS else "abstract_only" if n else "none"
        want[certified.get(paper_id, legacy)] += 1
    return want


def test_真库里facets的三档计数与判据自己的SQL一致(real_grading):
    conn = sqlite3.connect("file:%s?mode=ro" % real_grading, uri=True)
    try:
        want = _stored_grade_totals(conn)
    finally:
        conn.close()

    res = _plain(library.list_papers(limit=1))
    assert (res.get("facets") or {}).get("body_grade") == want


def test_真库里按只有摘要筛出来的篇数与判据口径一致(real_grading):
    conn = sqlite3.connect("file:%s?mode=ro" % real_grading, uri=True)
    try:
        want = _stored_grade_totals(conn)["abstract_only"]
    finally:
        conn.close()
    assert _plain(library.list_papers(body_grade="abstract_only", limit=1)).get("total") == want


@pytest.fixture
def arxiv_grading(tmp_path, monkeypatch):
    from contextlib import closing

    from db import connect
    from db.arxiv_source import ingest_arxiv

    path = tmp_path / "arxiv-cases.db"
    short, abstract, title = "2605.14101v1", "2605.14102v1", "2605.14103v1"
    papers = [
        {"arxiv_id": short, "title": "Calibration note", "abstract": "A short abstract."},
        {"arxiv_id": abstract, "title": "Calibration overview", "abstract": "Calibration evidence. " * 520},
        {"arxiv_id": title, "title": "Calibration catalog record"},
    ]
    with closing(connect(str(path))) as conn:
        ingest_arxiv(conn, papers, fulltexts={short: "Calibration transport proof."})
        counts = dict(conn.execute("SELECT paper_id, COUNT(*) FROM chunks GROUP BY paper_id"))
        assert counts[short] == 1
        assert counts[abstract] >= 4
        assert counts[title] == 1
    monkeypatch.setattr(library, "db_path", lambda: path)
    return path, short, abstract, title


def test_actual_indexed_content_agrees_in_list_detail_filters_facets_and_stats(arxiv_grading):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    path, short, abstract, title = arxiv_grading
    expected = {short: "body", abstract: "abstract_only", title: "none"}
    app = FastAPI()
    library.register_library_routes(app)
    with TestClient(app) as client:
        endpoint = "/api/papers"
        payload = client.get(endpoint).json()
        counts = {"body": 1, "abstract_only": 1, "none": 1}
        assert {paper["id"]: paper["body_grade"] for paper in payload["papers"]} == expected
        assert payload["facets"]["body_grade"] == counts
        assert client.get(endpoint + "/stats").json()["body_grades"] == counts
        for paper_id, grade in expected.items():
            assert client.get(f"{endpoint}/{paper_id}").json()["body_grade"] == grade
            filtered = client.get(endpoint, params={"body_grade": grade}).json()
            assert _ids(filtered) == [paper_id]
            assert filtered["facets"]["body_grade"] == counts
        searched = client.get(endpoint, params={"q": "calibration", "body_grade": "body"}).json()
        assert _ids(searched) == [short]
        bibtex = client.get(endpoint + "/export.bib", params={"body_grade": "body"}).text
        assert "Calibration note" in bibtex and "Calibration overview" not in bibtex
        ranked = client.get(endpoint, params={"sort": "research"}).json()
        assert {item["id"]: item["research"]["basis"] for item in ranked["papers"]} == {
            short: "fulltext", abstract: "abstract", title: "metadata",
        }

    with sqlite3.connect(path) as conn:
        assert library._body_grades(conn, list(expected)) == expected


def test_replaced_chunks_clear_the_previous_content_grade(arxiv_grading):
    path, short, abstract, title = arxiv_grading
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE chunks SET text = ? WHERE paper_id = ?", ("A summary instead.", short))
        conn.execute("DELETE FROM chunks WHERE paper_id = ?", (abstract,))
        conn.execute("INSERT INTO chunks(paper_id, seq, text) VALUES (?, ?, ?)", (title, 1, "An abstract."))
    assert _plain(library.get_paper(short))["body_grade"] == "abstract_only"
    assert _plain(library.get_paper(abstract))["body_grade"] == "none"
    assert _plain(library.get_paper(title))["body_grade"] == "abstract_only"


def test_existing_database_is_migrated_on_write_without_reclassifying_its_legacy_chunks(graded_db):
    from contextlib import closing

    from db import _reset_init_cache, connect

    # Simulate opening a database made before the new table and triggers.
    with closing(sqlite3.connect(graded_db)) as conn:
        for name in ("insert", "update", "delete"):
            conn.execute("DROP TRIGGER paper_index_content_chunks_" + name)
        conn.execute("DROP TABLE paper_index_content")
        conn.commit()

    legacy = _plain(library.list_papers(body_grade="body"))
    assert _ids(legacy) == ["four"]
    with closing(sqlite3.connect(graded_db)) as conn:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='paper_index_content'"
        ).fetchone() is None

    _reset_init_cache()
    with closing(connect(str(graded_db))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_index_content").fetchone()[0] == 0
    assert _plain(library.list_papers())["facets"]["body_grade"] == {"body": 1, "abstract_only": 2, "none": 1}


def test_failed_index_replacement_restores_the_previous_content_grade(arxiv_grading):
    from contextlib import closing

    path, short, _, _ = arxiv_grading
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("DELETE FROM chunks WHERE paper_id = ?", (short,))
        assert conn.execute("SELECT grade FROM paper_index_content WHERE paper_id=?", (short,)).fetchone() is None
        conn.rollback()
        assert conn.execute("SELECT grade FROM paper_index_content WHERE paper_id=?", (short,)).fetchone() == ("body",)
    assert _plain(library.get_paper(short))["body_grade"] == "body"


def test_list_filter_and_card_use_one_snapshot_during_reindex(arxiv_grading, monkeypatch):
    from contextlib import closing

    path, short, _, _ = arxiv_grading
    original = library._query_papers

    def query_then_reindex(*args, **kwargs):
        result = original(*args, **kwargs)
        with closing(sqlite3.connect(path)) as writer:
            writer.execute("UPDATE chunks SET text=? WHERE paper_id=?", ("Only a summary now.", short))
            writer.commit()
        return result

    monkeypatch.setattr(library, "_query_papers", query_then_reindex)
    listed = _plain(library.list_papers(body_grade="body"))
    assert _ids(listed) == [short]
    assert listed["papers"][0]["body_grade"] == "body"
    assert listed["facets"]["body_grade"] == {"body": 1, "abstract_only": 1, "none": 1}
    assert _plain(library.get_paper(short))["body_grade"] == "abstract_only"
