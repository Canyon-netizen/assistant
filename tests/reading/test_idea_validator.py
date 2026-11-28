"""三层验证必须保留原文、降级边界与真实课题存储。"""
import json
import subprocess
import sys
from contextlib import closing

import pytest

from app.backend.research_projects import ProjectConflict
from core.directions import validate_body
from db import connect
from mcp_server.state import connect_state
from reading import idea_validator as idea
from tests.reading.fakes import FakeCaller, insert_discovery_paper

FIRST = "Adaptive retrieval uses fixed evaluation data."
SECOND = "Graph retrieval compares sparse routing with dense retrieval."
IDEA = "面向图检索，用自适应检索降低算力。Adaptive graph retrieval with sparse routing."


@pytest.fixture
def idea_db(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    with closing(connect(str(tmp_path / "papers.db"))) as conn, closing(connect_state(tmp_path / "state.db")) as state:
        insert_discovery_paper(conn, "p1", "Adaptive Graph Retrieval", FIRST)
        insert_discovery_paper(conn, "p2", "Sparse Graph Retrieval Routing", SECOND)
        insert_discovery_paper(conn, "p3", "Adaptive Routing for Graphs", "Sparse graph retrieval evaluations.")
        yield conn, state


def unexpected(*args, **kwargs):
    raise AssertionError("离线模式不得触发 HTTP")


def test_offline_red_team_preserves_real_hits_and_never_asserts_verdict(idea_db):
    conn, state = idea_db
    report = idea.validate_idea(conn, state, idea=IDEA, compute_budget="单卡 4090", constraints="只能用公开数据",
                                online_search=False, use_llm=False, http_get=unexpected, arxiv_runner=unexpected)
    assert len(report["queries"]) >= 3 and all(query.isascii() for query in report["queries"])
    assert report["verdict"] == "pivot" and report["verdict_status"] == "inconclusive"
    assert len(report["closest_prior_art"]) == 3
    assert {row["paper_id"] for row in report["closest_prior_art"]} == {"p1", "p2", "p3"}
    assert "4090" in report["feasibility_audit"]["compute_and_engineering"]["reason"]
    assert all(row["what_already_done"] for row in report["closest_prior_art"])
    assert "最小证伪实验" in report["markdown"] and "本机论文库" in report["verdict_summary"]
    assert validate_body({"directions": [report["suggested_direction"]]})
    assert report == idea.HISTORY.get(state, report["validation_id"])
    assert idea.HISTORY.list(state)[0]["verdict"] == "pivot"
    with pytest.raises(ProjectConflict, match="绿灯"):
        idea.promote_idea_to_project(conn, state, validation_id=report["validation_id"])


def test_chinese_terms_translate_and_unknown_terms_are_reported(idea_db):
    conn, state = idea_db
    known = idea.validate_idea(conn, state, idea="用图神经网络加速扩散模型", use_llm=False, online_search=False)
    assert any("graph neural network" in q for q in known["queries"])
    unknown = idea.validate_idea(conn, state, idea="特殊字符构造的陌生术语", use_llm=False, online_search=False)
    assert not unknown["queries"]
    assert unknown["source_warnings"]
    assert validate_body({"directions": [unknown["suggested_direction"]]})


def fake_audit(quote=FIRST, verdict="go"):
    decomposition = dict(core_problem="图检索资源上限", key_mechanism="稀疏路由", target_scenario="图数据",
                         expected_gain="改善开销", queries=["adaptive graph retrieval", "sparse graph routing", "graph retrieval"])
    assessment = dict(
        closest_prior_art=[dict(evidence_id=key, quote=text, overlap_level="medium",
                                what_already_done="摘要列出固定评价或稀疏检索的协议。", delta_from_idea="需核对路由开销。")
                           for key, text in (("P1", quote), ("P2", SECOND))],
        hidden_assumptions=[dict(assumption="核心机制可开关", red_team_challenge="排除预算差异",
                                 evidence_clue="核对摘要中的评价数据", evidence_ids=["P1"])] * 3,
        feasibility_audit={key: dict(score=3, reason="摘要提供可核对的评价协议。", evidence_ids=["P1"])
                           for key in idea._AUDIT_FIELDS},
        verdict=verdict, verdict_summary="摘要已有检索基线，先做资源受限的核心机制消融。",
        verdict_evidence_ids=["P1", "P2"],
        kill_test=dict(goal="隔离核心机制", dataset_subset="冻结切分的公开子集", baseline="同任务稠密检索",
                       duration_estimate="一天", pass_criterion="达到预定增益", kill_criterion="预算内没有增益",
                       minimal_steps=["跑基线", "仅切换核心机制并复跑"]),
        pivot_variants=[dict(title="预算消融", description="冻结同一检索器", benefit="便于复跑")] * 2 if verdict != "go" else [],
        suggested_direction=dict(tag="routing", description="验证图检索机制", categories=["cs.IR"],
                                 lanes=[dict(query_en="sparse graph routing", requirement="固定预算的图检索")]),
    )
    return FakeCaller([json.dumps(decomposition), json.dumps(assessment)])


def test_model_confirmed_go_can_promote_and_attach_prior_art(idea_db):
    conn, state = idea_db
    report = idea.validate_idea(conn, state, idea=IDEA, caller=fake_audit(), http_get=lambda _: {"results": []},
                                arxiv_runner=lambda *args, **options: [])
    assert report["mode"] == "llm" and report["verdict"] == "go", report["degradation_note"]
    assert report["closest_prior_art"][0]["evidence_quote"]
    result = idea.promote_idea_to_project(conn, state, validation_id=report["validation_id"], auto_ingest_missing=False)
    assert result["project"]["stage"] == "framing"
    assert result["direction_status"] == "draft"
    assert set(result["added_papers"]) == {"p1", "p2", "p3"}


def test_model_cannot_use_fabricated_quote_to_justify_go(idea_db):
    conn, state = idea_db
    report = idea.validate_idea(conn, state, idea=IDEA, caller=fake_audit("Invented experimental evidence."),
                                http_get=lambda _: {"results": []}, arxiv_runner=lambda *args, **kwargs: [])
    assert report["mode"] == "deterministic"
    assert report["verdict"] == "pivot"
    assert "覆盖不足" in report["degradation_note"] or "摘要证据" in report["degradation_note"]


def test_source_failures_never_turn_zero_hits_into_a_novelty_claim(idea_db):
    conn, state = idea_db

    def timeout(*args, **kwargs):
        raise TimeoutError("mock timeout")

    report = idea.validate_idea(conn, state, idea="Topological superconducting quasiparticles", use_llm=False,
                                http_get=timeout, arxiv_runner=timeout)
    assert report["closest_prior_art"] == []
    assert len(report["source_warnings"]) == 2
    assert report["verdict_status"] == "inconclusive"
    assert len(report["pivot_variants"]) == 2


def test_cli_check_offline_saves_a_report_from_fresh_process(idea_db):
    conn, state = idea_db
    paths = [database.execute("PRAGMA database_list").fetchone()[2] for database in (conn, state)]
    result = subprocess.run([
        sys.executable, "-m", "reading.idea_validator", "check", "--idea", IDEA,
        "--compute", "单卡 4090", "--offline", "--no-llm", "--format", "json",
        "--papers-db", paths[0], "--state-db", paths[1],
    ], capture_output=True, text=True, check=True, timeout=10)
    report = json.loads(result.stdout)
    assert report["compute_budget"] == "单卡 4090"
    assert idea.HISTORY.get(state, report["validation_id"])["prior_art_count"] > 0
