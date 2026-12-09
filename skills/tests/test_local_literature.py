"""local_literature skill 判据（离线、临时库）。

覆盖：全文召回/分组/每篇上限、字符预算截断、摘要 basis、三种空态、
库损坏的失败形状、注册表自动发现。
"""
from __future__ import annotations

import sqlite3

import pytest

from db import connect
from indexer.search import cjk_segment
from skills.research import local_literature as ll


def _db(tmp_path):
    path = tmp_path / "papers.db"
    conn = connect(str(path))
    rows = [
        ("p1", "Dual Encoder Retrieval", "1 Introduction",
         "Dense retrieval with a dual encoder maps queries and passages into one space."),
        ("p1", "Dual Encoder Retrieval", "2 Method",
         "We train the dual encoder with in-batch negatives and cross attention."),
        ("p2", "Cross Encoder Ranking", "3 Experiments",
         "The cross encoder reranker improves nDCG on passage ranking benchmarks."),
    ]
    seen = set()
    for pid, title, section, text in rows:
        if pid not in seen:
            conn.execute("INSERT INTO papers(id,title,source,meta_json) VALUES(?,?,?,?)",
                         (pid, title, "arxiv", "{}"))
            seen.add(pid)
        cur = conn.execute(
            "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES(?,?,?,?,?)",
            (pid, 0, text, section, len(text) // 4))
        conn.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES(?,?,?)",
                     (cjk_segment(text), cur.lastrowid, pid))
    conn.commit()
    conn.close()
    return str(path)


def test_ok_returns_grouped_fulltext_evidence(tmp_path):
    out = ll.run("dual encoder", db_path=_db(tmp_path), top_k=5,
                 max_chars=5000, use_vector=False)
    assert out["status"] == "ok"
    assert out["coverage"]["papers_returned"] == 2
    assert out["coverage"]["blocks_returned"] == out["blocks"] >= 1
    assert out["coverage"]["truncated"] is False
    first = out["papers"][0]
    assert first["paper_id"] == "p1" and first["title"]
    assert first["blocks"][0]["basis"] == "fulltext"
    assert first["blocks"][0]["section"]
    assert "dual encoder" in first["blocks"][0]["text"].lower()
    assert out["retrieval"]["vector_attempted"] is False


def test_per_paper_blocks_is_capped(tmp_path):
    out = ll.run("dual encoder", db_path=_db(tmp_path), top_k=5,
                 per_paper_blocks=1, use_vector=False)
    assert out["status"] == "ok"
    assert all(len(p["blocks"]) <= 1 for p in out["papers"])


def test_char_budget_truncates_and_says_so(tmp_path):
    out = ll.run("dual encoder", db_path=_db(tmp_path), top_k=5,
                 max_chars=200, use_vector=False)
    assert out["status"] == "ok"
    assert out["coverage"]["chars_returned"] <= 200
    assert out["coverage"]["truncated"] is True
    assert any(b["text_truncated"] for p in out["papers"] for b in p["blocks"])
    assert "截断" in out["note"]


def test_abstract_basis_is_not_called_fulltext(tmp_path):
    path = tmp_path / "abs.db"
    conn = connect(str(path))
    conn.execute("INSERT INTO papers(id,title,source,meta_json) VALUES(?,?,?,?)",
                 ("p9", "Only Abstract Paper", "arxiv", "{}"))
    text = "This paper studies abstract-only evidence for local retrieval."
    cur = conn.execute("INSERT INTO chunks(paper_id,seq,text,section,tokens) "
                       "VALUES(?,?,?,?,?)", ("p9", 0, text, "abstract", 12))
    conn.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES(?,?,?)",
                 (cjk_segment(text), cur.lastrowid, "p9"))
    conn.commit(); conn.close()
    out = ll.run("abstract evidence", db_path=str(path), use_vector=False)
    assert out["status"] == "ok"
    block = out["papers"][0]["blocks"][0]
    assert block["basis"] == "abstract"
    assert "不能当全文证据" in out["note"]


def test_no_library_is_explicit_not_empty_list(tmp_path):
    out = ll.run("anything", db_path=str(tmp_path / "missing.db"))
    assert out["status"] == "no_library" and out["papers"] == []
    assert "不存在" in out["note"]


def test_empty_library_is_empty_index(tmp_path):
    path = tmp_path / "empty.db"
    connect(str(path)).close()
    out = ll.run("anything", db_path=str(path))
    assert out["status"] == "empty_index" and out["coverage"]["library_papers"] == 0


def test_no_hits_is_distinct_from_no_library(tmp_path):
    out = ll.run("zzzz-not-in-any-paper", db_path=_db(tmp_path), use_vector=False)
    assert out["status"] == "no_hits"
    assert out["coverage"]["library_papers"] == 2
    assert out["papers"] == []


def test_corrupt_db_returns_failure_shape_only(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a sqlite database at all")
    out = ll.run("anything", db_path=str(bad))
    assert "error" in out
    assert "papers" not in out and "coverage" not in out, \
        "失败形状带产出键会被引擎判成 partial"


def test_topic_is_required():
    out = ll.run("   ")
    assert "error" in out and "topic" in out["error"]


def test_registry_auto_discovers_skill(tmp_path):
    import yaml
    from skills.registry import SkillRegistry
    meta = yaml.safe_load(open("skills/research/local_literature.yaml", encoding="utf-8"))
    assert meta["name"] == "local_literature"
    assert meta["input_schema"]["required"] == ["topic"]
    reg = SkillRegistry.from_dir("skills")
    assert "local_literature" in reg._skills
    assert reg._skills["local_literature"].module == "research.local_literature"
    assert callable(ll.run)
