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
from tests.reading.fakes import FakeCaller, discovery_arxiv, discovery_work, insert_discovery_paper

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


def fake_audit(quote=None, verdict="go", *, mutate=None):
    decomposition = dict(core_problem="图检索资源上限", key_mechanism="稀疏路由", target_scenario="图数据",
                         expected_gain="改善开销", queries=["adaptive graph retrieval", "sparse graph routing", "graph retrieval"])
    assessment = dict(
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

    class AuditCaller(FakeCaller):
        def call(self, name, system, user, **kwargs):
            if name == "idea_feasibility_validate":
                evidence = json.loads(user)["evidence"]
                assessment["closest_prior_art"] = [
                    dict(evidence_id=paper["evidence_id"], quote=quote if index == 0 and quote is not None else paper["abstract"],
                         overlap_level="medium", what_already_done="已有工作列出了评价协议。", delta_from_idea="需核对路由开销。")
                    for index, paper in enumerate(evidence[:2])
                ]
                if mutate is not None:
                    mutate(assessment, evidence)
                self.results.append(json.dumps(assessment))
            return super().call(name, system, user, **kwargs)

    return AuditCaller([json.dumps(decomposition)])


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
    assert report["mode"] == "llm" and not report["degradation_note"]
    assert report["verdict"] == "pivot" and report["verdict_status"] == "inconclusive"
    assert report["verdict_summary"].startswith("证据覆盖不足，暂缓绿灯")
    assert report["hidden_assumptions"][0]["assumption"] == "核心机制可开关"
    assert report["kill_test"]["goal"] == "隔离核心机制"
    assert len(report["pivot_variants"]) == 2
    first = report["closest_prior_art"][0]
    assert first["evidence_quote"] == ""
    assert first["overlap_basis"] == "未定位逐字摘录，请核对原文"
    assert first["what_already_done"] == "已有工作列出了评价协议。"
    assert first["delta_from_idea"] == "需核对路由开销。"


def test_model_offline_downgrade_keeps_existing_variant_and_model_audit(idea_db):
    conn, state = idea_db
    variant = dict(title="预算消融", description="冻结同一检索器", benefit="便于复跑")

    def mutate(assessment, evidence):
        assessment["pivot_variants"] = [variant]
        assessment["feasibility_audit"]["novelty"]["score"] = "4"
        assessment["feasibility_audit"]["technical_soundness"]["score"] = 3.5
        assessment["feasibility_audit"]["data_and_baselines"]["score"] = 5.8
        assessment["feasibility_audit"]["compute_and_engineering"]["score"] = "-1.2"

    caller = fake_audit(mutate=mutate)
    report = idea.validate_idea(conn, state, idea=IDEA, caller=caller, online_search=False)
    assert report["mode"] == "llm" and report["verdict"] == "pivot" and report["verdict_status"] == "inconclusive"
    assert report["hidden_assumptions"][0]["assumption"] == "核心机制可开关"
    assert report["kill_test"]["minimal_steps"] == ["跑基线", "仅切换核心机制并复跑"]
    assert len(report["pivot_variants"]) == 2 and report["pivot_variants"][0] == variant
    assert [report["feasibility_audit"][key]["score"] for key in idea._AUDIT_FIELDS] == [4, 4, 5, 0]
    assert [req[3]["max_tokens"] for req in caller.requests] == [700, 2600]


def test_model_stop_without_located_evidence_becomes_inconclusive(idea_db):
    conn, state = idea_db

    def mutate(assessment, evidence):
        assessment["verdict_evidence_ids"] = []
        assessment["verdict_summary"] = "已有方法成功率为 99.9%。"
        for row in assessment["closest_prior_art"]:
            row["quote"] = "A paraphrase absent from the paper."

    report = idea.validate_idea(conn, state, idea=IDEA, caller=fake_audit(verdict="stop", mutate=mutate),
                                online_search=False)
    assert report["mode"] == "llm" and report["verdict"] == "pivot" and report["verdict_status"] == "inconclusive"
    assert report["verdict_summary"] == "证据覆盖不足，暂缓红灯，建议先做最小验证。"
    assert report["verdict_evidence"] == [] and report["kill_test"]["goal"] == "隔离核心机制"


def test_model_verifies_title_and_body_and_fills_empty_verdict_ids(idea_db):
    conn, state = idea_db
    body = "Sparse routing reached 96.50% on the fixed evaluation split. " * 3
    conn.executemany("INSERT INTO chunks(paper_id,section,text,seq) VALUES (?,'Results',?,0)",
                     [(key, body) for key in ("p1", "p2", "p3")])

    def mutate(assessment, evidence):
        assessment.pop("verdict_evidence_ids")
        assessment["closest_prior_art"][0]["quote"] = evidence[0]["title"]
        assessment["closest_prior_art"][1]["quote"] = "Sparse routing reached 96.50% on the fixed evaluation split."
        assessment["closest_prior_art"][1]["what_already_done"] = "固定切分成功率为 96.50%。"

    report = idea.validate_idea(conn, state, idea=IDEA, caller=fake_audit(mutate=mutate),
                                http_get=lambda _: {"results": []}, arxiv_runner=lambda *args, **kwargs: [])
    assert report["mode"] == "llm" and report["verdict"] == "go", report["degradation_note"]
    assert report["closest_prior_art"][0]["evidence_quote"] == report["closest_prior_art"][0]["title"]
    assert "96.50%" in report["closest_prior_art"][1]["evidence_quote"]
    assert [ref["evidence_id"] for ref in report["verdict_evidence"]] == ["P1", "P2"]


def test_mixed_idea_ranks_local_benchmark_paper_ahead_of_generic_online_results(idea_db):
    conn, state = idea_db
    insert_discovery_paper(conn, "fast-jepa", "Fast-JEPA for Latent World Models", "We evaluate PushT on fixed goals.")
    body = ("Experiments with Reacher, Cube and TwoRoom compare direct terminal predictions against INTACT. "
            "Fast-JEPA achieved 96.50% average success at 10.88 ms.")
    conn.execute("INSERT INTO chunks(paper_id,section,text,seq) VALUES ('fast-jepa','Results',?,0)", (body,))

    online = [discovery_work(f"W{index}", f"Adaptive Graph Retrieval Survey {index}") for index in range(1, 8)]
    arxiv = [discovery_arxiv(f"2501.{index:05d}", f"Adaptive Graph Retrieval Study {index}") for index in range(1, 8)]
    caller = fake_audit()
    report = idea.validate_idea(
        conn, state, idea="想做一个小验证。固定评估协议。控制同等预算。用 PushT、Reacher、Cube、TwoRoom 比较 INTACT 和 direct terminal predictions。",
        caller=caller, http_get=lambda _: {"results": online}, arxiv_runner=lambda *args, **kwargs: arxiv,
    )
    assert report["mode"] == "llm" and not report["source_warnings"], report["degradation_note"]
    top = report["closest_prior_art"][0]
    assert top["paper_id"] == "fast-jepa" and top["in_library"]
    assert {"pusht", "reacher", "cube", "tworoom", "intact"} <= set(top["matched_terms"])
    assert any(paper["paper_id"] is None for paper in report["prior_art"])
    prompt_evidence = json.loads(caller.requests[1][2])["evidence"]
    assert prompt_evidence[0]["body_excerpts"][0]["text"] == body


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
