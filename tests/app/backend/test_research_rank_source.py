"""复用原 research 排序夹具，守住旧响应，并验证空标签集的提及路径。"""
import runpy
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.backend import library
from core import directions
from core.research_rank import BASIS_AXIS, MENTION_DISCOUNT, score_paper, tag_match


PROFILES = [{"tag": "D", "project_id": "project-a", "version": 3, "lanes": [
    {"lane_id": "D/k1", "query_en": "agent coordination"},
    {"lane_id": "D/k2", "query_en": "language reasoning"},
]}]


@pytest.fixture()
def ranked_db(tmp_path, monkeypatch):
    monkeypatch.delenv("RESEARCH_RANK_SOURCE", raising=False)
    fixture = runpy.run_path(str(Path(__file__).with_name("test_papers_research_sort.py")))
    path = tmp_path / "papers.db"
    fixture["_make_db"](path)
    monkeypatch.setenv("PAPERS_DB", str(path))
    return path, fixture


def test_fields_response_matches_original_fixture(ranked_db, monkeypatch):
    _path, fixture = ranked_db
    reader = Mock(side_effect=AssertionError("fields 不应读取课题方向"))
    monkeypatch.setattr(directions, "active_profiles", reader)
    response = library.list_papers(sort="research", limit=10)
    assert response["degraded"] is False
    assert [p["id"] for p in response["papers"]] == fixture["SEED"]
    assert response["research_focus"] == fixture["FOCUS"]
    assert response["research_rank"] == {
        "candidates": 7, "ranked": 5, "unranked": 2, "distinct_scores": 4,
        "largest_tie": 2, "basis_axis": "body", "basis_axis_label": "正文档",
    }
    expected_ranks = {"p1": (1, 1), "p2": (2, 2), "p3": (2, 2), "p4": (4, 1),
                      "p5": (5, 1), "p6": (None, 0), "p7": (None, 0)}
    for paper in response["papers"]:
        pid = paper["id"]
        basis = "fulltext" if fixture["_CHUNKS"][pid] >= 4 else "abstract"
        old = score_paper(fixture["_META"][pid], False, fixture["FOCUS"],
                          paper_id=pid, chunk_basis=basis, basis_axis=BASIS_AXIS)
        rank, tied = expected_ranks[pid]
        expected = {
            "rank": rank, "tied": tied, "total": old.total, "focus_size": 13,
            "tag_score": old.tag_score, "matched_tags": old.matched_tags,
            "tag_source": old.tag_source, "mention_labels": old.mention_labels,
            "mention_discount": MENTION_DISCOUNT, "venue_level": old.venue_level,
            "venue_weight": old.venue_weight, "basis": old.basis, "basis_weight": old.basis_weight,
            "body_grade": "body" if basis == "fulltext" else "abstract_only", "reasons": old.reasons,
        }
        actual = dict(paper["research"])
        assert actual.pop("source") == {"mode": "fields", "directions": None}
        assert actual == expected
    monkeypatch.setenv("RESEARCH_RANK_SOURCE", "fields")
    assert library.list_papers(sort="research", limit=10) == response
    reader.assert_not_called()


def test_fields_unlabeled_mentions_keep_original_score_and_reason(ranked_db):
    path, fixture = ranked_db
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE papers SET title='reinforcement learning agent' WHERE id='p6'")
        conn.commit()
    response = library.list_papers(sort="research", limit=10)
    item = next(p["research"] for p in response["papers"] if p["id"] == "p6")
    old = score_paper(fixture["_META"]["p6"], False, fixture["FOCUS"], paper_id="p6",
                      chunk_basis="abstract", basis_axis=BASIS_AXIS, mention_labels=["rl_agents"])
    assert item["tag_source"] == "mention"
    assert item["total"] == old.total
    assert item["tag_score"] == old.tag_score
    assert item["reasons"] == old.reasons
    assert "1/13" in " ".join(item["reasons"])


def test_projects_no_active_directions_equals_fields_response(ranked_db, monkeypatch):
    original = library.list_papers(sort="research", limit=10)
    monkeypatch.setenv("RESEARCH_RANK_SOURCE", "projects")
    reader = Mock(return_value=[])
    monkeypatch.setattr(directions, "active_profiles", reader)
    assert library.list_papers(sort="research", limit=10) == original
    reader.assert_called_once_with()


def test_projects_mentions_rank_labeled_and_unlabeled_papers(ranked_db, monkeypatch):
    path, _fixture = ranked_db
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE papers SET title='agent coordination' WHERE id IN ('p1','p6')")
        # p2 的词拆在标题/摘要，不得误判；p3 有旧关注标签但无新方向信号。
        conn.execute("UPDATE papers SET title='agent', abstract='coordination' WHERE id='p2'")
        conn.commit()
    monkeypatch.setenv("RESEARCH_RANK_SOURCE", "projects")
    reader = Mock(return_value=PROFILES)
    monkeypatch.setattr(directions, "active_profiles", reader)
    response = library.list_papers(sort="research", limit=10)
    assert response["degraded"] is False
    assert response["research_focus"] == []
    assert response["research_rank"]["ranked"] == 2
    by_id = {p["id"]: p["research"] for p in response["papers"]}
    for pid in ("p1", "p6"):
        item = by_id[pid]
        assert item["source"] == {"mode": "projects", "directions": {"project-a": 3}}
        assert item["tag_source"] == "mention"
        assert item["mention_labels"] == ["D/k1"]
        assert item["tag_score"] == 0.83
        assert item["focus_size"] == 0
        reasons = " ".join(item["reasons"])
        assert "关注标签词表" in reasons
        assert "没有人工标签" not in reasons
        assert "/0" not in reasons
    assert by_id["p1"]["total"] > by_id["p6"]["total"]
    assert by_id["p1"]["rank"] == 1
    for pid in ("p2", "p3", "p4", "p5", "p7"):
        assert by_id[pid]["tag_score"] is None
        assert by_id[pid]["rank"] is None
    assert tag_match(["rl_agents"], [])[0] is None
    assert tag_match([], [])[0] is None
    reader.assert_called_once_with()


def test_bundle_injection_does_not_load_project_db(ranked_db, monkeypatch):
    path, _fixture = ranked_db
    monkeypatch.setenv("RESEARCH_RANK_SOURCE", "projects")
    reader = Mock(side_effect=AssertionError("注入后不得读课题库"))
    monkeypatch.setattr(directions, "active_profiles", reader)
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM papers ORDER BY added_at DESC,id ASC").fetchall()
        bundle = library._research_bundle(conn, rows, profiles=PROFILES)
        fallback = library._research_bundle(conn, rows, profiles=[])
    assert bundle["source"] == {"mode": "projects", "directions": {"project-a": 3}}
    assert bundle["focus"] == []
    assert bundle["summary"]["ranked"] == 0
    assert fallback["source"] == {"mode": "fields", "directions": None}
    assert fallback["summary"]["ranked"] == 5
    reader.assert_not_called()
