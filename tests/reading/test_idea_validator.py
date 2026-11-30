"""三层验证必须保留原文、降级边界与真实课题存储。"""
import json
import subprocess
import sys
from contextlib import closing
from threading import Barrier, Event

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


@pytest.mark.parametrize("stage", ["decompose", "search", "red_team", "saving"])
def test_cancelling_each_progress_stage_leaves_no_report(idea_db, stage):
    conn, state = idea_db
    cancel = Event()
    updates = []

    def on_progress(update):
        updates.append(update)
        if update["stage"] == stage:
            cancel.set()
            raise ZeroDivisionError("进度回调故障")

    with pytest.raises(idea.IdeaCancelledError):
        idea.validate_idea(conn, state, idea=IDEA, online_search=False, use_llm=False,
                           on_progress=on_progress, cancel_event=cancel)
    assert updates[-1]["stage"] == stage
    assert idea.HISTORY.list(state) == []


def test_progress_callback_failures_do_not_interrupt_audit(idea_db):
    conn, state = idea_db
    stages = []

    def broken_progress(update):
        stages.append(update["stage"])
        raise RuntimeError("进度通知不可用")

    report = idea.validate_idea(conn, state, idea=IDEA, online_search=False, use_llm=False,
                                on_progress=broken_progress)
    assert stages == ["decompose", "search", "red_team", "saving"]
    assert idea.HISTORY.get(state, report["validation_id"]) == report


@pytest.mark.parametrize("use_defaults", [False, True])
def test_cancellation_stops_both_sources_from_fetching_more_queries(idea_db, monkeypatch, use_defaults):
    conn, state = idea_db
    cancel = Event()
    entered = Barrier(2, action=cancel.set)
    http_requests, arxiv_requests, stages = [], [], []

    def http_get(url):
        http_requests.append(url)
        if len(http_requests) == 1:
            entered.wait(5)
        return {"results": []}

    def arxiv_runner(query, **options):
        arxiv_requests.append((query, options))
        if len(arxiv_requests) == 1:
            entered.wait(5)
        return []

    if use_defaults:
        monkeypatch.setattr(idea.literature, "_http_get", http_get)
        monkeypatch.setattr(idea.literature.arxiv_search, "run", arxiv_runner)
    sources = {} if use_defaults else dict(http_get=http_get, arxiv_runner=arxiv_runner)
    with pytest.raises(idea.IdeaCancelledError):
        idea.validate_idea(conn, state, idea=IDEA, use_llm=False, cancel_event=cancel,
                           on_progress=lambda update: stages.append(update["stage"]), **sources)
    assert len(http_requests) == len(arxiv_requests) == 1
    if use_defaults:
        assert arxiv_requests[0][1] == dict(max_results=12, sort_by="submittedDate", timeout=8, retries=0,
                                            auto_zh=False, auto_zh_llm=False)
    assert stages == ["decompose", "search"]
    assert idea.HISTORY.list(state) == []


def test_cancel_after_markdown_render_leaves_no_report(idea_db, monkeypatch):
    conn, state = idea_db
    cancel = Event()
    render = idea.render_markdown

    def cancel_after_render(report):
        markdown = render(report)
        cancel.set()
        return markdown

    monkeypatch.setattr(idea, "render_markdown", cancel_after_render)
    with pytest.raises(idea.IdeaCancelledError):
        idea.validate_idea(conn, state, idea=IDEA, online_search=False, use_llm=False, cancel_event=cancel)
    assert idea.HISTORY.list(state) == []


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


def test_grounded_numbers_allow_structure_and_paper_metadata_but_reject_metrics():
    papers = [
        {"paper_id": "2610.07269v1", "arxiv_id": "2610.07269", "year": 2025},
        {"paper_id": "paper:archive/12345", "year": 2027, "abstract": "Observed gain was 96.50%."},
    ]
    text = "从2D/3D 比较L5/M1/R0/H2/T3/B4/C5/K6 与v2/v3.1。见 2610.07269v1 和 2610.07269，以及 paper:archive/12345 (2026)。2026 年复查 96.5。"
    assert idea.shared.grounded_text(text, 200, papers) == text
    claim = "声称 98.7%、42.5 dB、1280、2026% 和 2026 ms，重复 98.7%。"
    assert idea.shared.find_ungrounded_numbers(claim, papers) == ["98.7%", "42.5", "1280", "2026%", "2026"]
    with pytest.raises(ValueError, match="无法核对"):
        idea.shared.grounded_text(claim, 200, papers)
    assert idea.shared.find_ungrounded_numbers("试验引用 9999.12345v1", papers) == ["9999.12345"]


def test_audit_retries_with_specific_fields_and_numbers_then_accepts_correction(idea_db):
    conn, state = idea_db
    attempts = 0

    def mutate(assessment, evidence):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            assessment["closest_prior_art"][0]["what_already_done"] = "准确率为 98.7%。"
            assessment["feasibility_audit"]["novelty"]["reason"] = "声称使用 1280 个样本。"
        else:
            assessment["feasibility_audit"]["novelty"]["reason"] = "请核对稀疏路由的同预算对照。"

    caller = fake_audit(mutate=mutate)
    report = idea.validate_idea(conn, state, idea=IDEA + "预期准确率 98.7%。", caller=caller, online_search=False)
    assert len(caller.requests) == 3
    feedback = json.loads(caller.requests[-1][2])["correction"]["error"]
    assert "P1.what_already_done" in feedback and "98.7%" in feedback
    assert "novelty.reason" in feedback and "1280" in feedback
    assert report["mode"] == "llm" and not report["degradation_note"]
    assert report["feasibility_audit"]["novelty"]["reason"] == "请核对稀疏路由的同预算对照。"


def test_unverified_verdict_summary_alone_blocks_green_light_and_promotion(idea_db):
    conn, state = idea_db

    def mutate(assessment, evidence):
        assessment["verdict_summary"] = "被引论文实测准确率为 98.7%。"

    caller = fake_audit(mutate=mutate)
    report = idea.validate_idea(conn, state, idea=IDEA, caller=caller,
                                http_get=lambda _: {"results": []}, arxiv_runner=lambda *args, **kwargs: [])
    assert len(caller.requests) == 3 and report["mode"] == "llm"
    assert not report["source_warnings"] and len(report["verdict_evidence"]) == 2
    assert report["verdict"] == "pivot" and report["verdict_status"] == "inconclusive"
    assert "98.7" not in report["verdict_summary"] and "98.7%" in report["degradation_note"]
    with pytest.raises(ProjectConflict, match="绿灯"):
        idea.promote_idea_to_project(conn, state, validation_id=report["validation_id"])


def test_audit_persistent_ungrounded_fields_keep_other_model_sections(idea_db, monkeypatch):
    conn, state = idea_db

    def unexpected_fallback(*args):
        pytest.fail("仍有可用审计内容时不得整份降级")

    monkeypatch.setattr(idea, "_fallback", unexpected_fallback)

    def mutate(assessment, evidence):
        assessment["closest_prior_art"][0]["what_already_done"] = "成功率为 98.7%。"
        assessment["feasibility_audit"]["novelty"]["reason"] = "观测到 42.5 dB。"
        assessment["verdict_summary"] = "实验用了 1280 个样本。"

    caller = fake_audit(verdict="pivot", mutate=mutate)
    report = idea.validate_idea(conn, state, idea=IDEA, caller=caller, online_search=False)
    assert len(caller.requests) == 3 and report["mode"] == "llm"
    first, second, *_ = report["closest_prior_art"]
    assert first["what_already_done"] == first["abstract"][:480]
    assert "98.7%" in first["unverified_numeric_warning"] and first["evidence_quote"]
    assert second["what_already_done"] == "已有工作列出了评价协议。"
    novelty = report["feasibility_audit"]["novelty"]
    assert "42.5" in novelty["unverified_numeric_warning"] and "42.5" not in novelty["reason"]
    assert "P1、P2" in report["verdict_summary"] and "1280" not in report["verdict_summary"]
    assert "verdict_summary" in report["degradation_note"] and "1280" in report["degradation_note"]
    assert report["hidden_assumptions"][0]["assumption"] == "核心机制可开关"
    assert report["kill_test"]["goal"] == "隔离核心机制"


@pytest.mark.parametrize("malformed_first", [True, False])
def test_audit_has_one_retry_and_preserves_the_usable_assessment(idea_db, malformed_first):
    conn, state = idea_db
    valid = fake_audit(verdict="pivot")
    valid_response = valid.call

    class Caller:
        audit_calls = 0

        def call(self, name, system, user, **kwargs):
            if name != "idea_feasibility_validate":
                return valid_response(name, system, user, **kwargs)
            self.audit_calls += 1
            if (self.audit_calls == 1) == malformed_first:
                return {"text": '{"closest_prior_art":'}
            response = json.loads(valid_response(name, system, user, **kwargs)["text"])
            if not malformed_first:
                response["verdict_summary"] = "提前报告成功率 98.7%。"
            else:
                assert "Expecting value" in json.loads(user)["correction"]["error"]
            return {"text": json.dumps(response)}

    caller = Caller()
    report = idea.validate_idea(conn, state, idea=IDEA, caller=caller, online_search=False)
    assert caller.audit_calls == 2 and report["mode"] == "llm"
    assert report["kill_test"]["goal"] == "隔离核心机制"
    assert ("纠错输出无法解析" in report["degradation_note"]) == (not malformed_first)


@pytest.mark.parametrize("retry_failure", ["model", "omitted_fields"])
def test_audit_correction_preserves_valid_model_sections(idea_db, retry_failure):
    conn, state = idea_db

    def mutate(assessment, evidence):
        if len(caller.requests) == 1:
            assessment["verdict_summary"] = "提前报告准确率 98.7%。"
        elif retry_failure == "model":
            raise TimeoutError("模型连接超时")
        else:
            assessment["verdict_summary"] = "先做资源受限的机制消融。"
            for key in ("kill_test", "suggested_direction", "pivot_variants"):
                del assessment[key]

    caller = fake_audit(verdict="pivot", mutate=mutate)
    report = idea.validate_idea(conn, state, idea=IDEA, caller=caller, online_search=False)
    assert report["mode"] == "llm"
    assert report["kill_test"]["goal"] == "隔离核心机制"
    assert report["suggested_direction"]["tag"] == "routing"
    assert report["pivot_variants"][0]["title"] == "预算消融"
    if retry_failure == "model":
        assert "纠错模型调用失败" in report["degradation_note"] and "TimeoutError" in report["degradation_note"]
        assert "98.7%" in report["degradation_note"] and "98.7%" not in report["verdict_summary"]
    else:
        assert report["verdict_summary"] == "先做资源受限的机制消融。"
        assert all(key in report["degradation_note"] for key in ("kill_test", "suggested_direction", "pivot_variants"))


def test_audit_converts_score_overflow_to_a_retryable_validation_error(idea_db):
    conn, state = idea_db

    def mutate(assessment, evidence):
        score = 10**400 if len(caller.requests) == 1 else 4
        assessment["feasibility_audit"]["novelty"]["score"] = score

    caller = fake_audit(mutate=mutate)
    report = idea.validate_idea(conn, state, idea=IDEA, caller=caller, online_search=False)
    assert json.loads(caller.requests[-1][2])["correction"]["error"] == "维度得分须为有限数值"
    assert report["mode"] == "llm" and report["feasibility_audit"]["novelty"]["score"] == 4


def test_zero_match_shelf_cannot_supply_green_light_evidence(idea_db, monkeypatch):
    conn, state = idea_db
    insert_discovery_paper(conn, "unrelated", "Algebraic Geometry", "A separate study of elliptic curves.")
    shelf = idea.literature.Library(conn).get_many(["unrelated"])
    shelf[0]["sources"].append("project_shelf")
    shelf = idea.literature.merge_papers(shelf)
    monkeypatch.setattr(idea, "_project_priors", lambda *args: shelf)
    expand = idea.literature.expand_and_rank
    monkeypatch.setattr(idea.literature, "expand_and_rank", lambda conn, **options: expand(
        conn, **dict(options, max_related=1),
    ))

    def cite_available(assessment, evidence):
        assessment["verdict_evidence_ids"] = [paper["evidence_id"] for paper in evidence]

    report = idea.validate_idea(conn, state, idea="Sparse routing", project_id="a" * 32, max_prior_art=2,
                                caller=fake_audit(mutate=cite_available), http_get=lambda _: {"results": []},
                                arxiv_runner=lambda *args, **kwargs: [])
    assert report["mode"] == "llm"
    assert [paper["paper_id"] for paper in report["prior_art"]][1:] == ["unrelated"]
    matched, = report["closest_prior_art"]
    assert matched["matched_terms"] and matched["evidence_quote"]
    assert report["verdict"] == "pivot" and report["verdict_status"] == "inconclusive"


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
