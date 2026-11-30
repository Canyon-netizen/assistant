"""种子拓文、正文证据、模型约束与真实课题存储。"""
import json
import os
import subprocess
import sys
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

import pytest

from app.backend.project_directions import DirectionStore
from app.backend.project_papers import PaperShelfStore
from core.directions import active_profiles, validate_body
from db import connect
from mcp_server.state import connect_state
from reading import discovery
from reading import seed_to_project as seed
from tests.paper_add_fakes import atom
from tests.reading.fakes import FakeCaller, discovery_arxiv, discovery_work, insert_discovery_paper


@pytest.fixture
def seed_db(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    with closing(connect(str(tmp_path / "papers.db"))) as conn, closing(connect_state(tmp_path / "state.db")) as state:
        insert_discovery_paper(conn, "2501.00001", "Adaptive Retrieval for Graphs", "Adaptive retrieval uses fixed evaluation data.")
        insert_discovery_paper(conn, "2501.00002", "Adaptive Retrieval Benchmark",
                               "A GraphBench dataset tests retrieval.", title_zh="自适应检索基准")
        conn.execute("INSERT INTO chunks(paper_id,seq,section,text) VALUES(?,?,?,?)",
                     ("2501.00002", 0, "Method", "Analysis of fixed evaluation data for graph retrieval. " * 4))
        conn.commit()
        yield conn, state


def upstream(url):
    parsed = urlsplit(url)
    params = parse_qs(parsed.query)
    if parsed.hostname == "export.arxiv.org":
        return atom([discovery_arxiv(params["id_list"][0], "Adaptive Retrieval for Graphs")])
    if parsed.path != "/works":
        return discovery_work("W1", "Adaptive Retrieval for Graphs", related_works=["W2"])
    if params.get("filter") == ["ids.openalex:W2"]:
        return {"results": [discovery_work("W2", "Adaptive Retrieval Benchmark")]}
    return {"results": []}


def expand(conn, state, **options):
    return seed.analyze_seed_paper(conn, state, use_llm=options.pop("use_llm", False),
                                   http_get=upstream, arxiv_runner=lambda *args, **kwargs: [], **options)


def test_local_expansion_is_saved_and_build_activates_consistently(seed_db):
    conn, state = seed_db
    report = expand(conn, state, paper_id="2501.00001")
    assert report["mode"] == "deterministic"
    assert report["seed_paper"]["paper_id"] == "2501.00001"
    paper = report["related_papers"][0]
    assert paper["in_library"] and paper["relation"] == "related"
    assert paper["body_excerpts"][0]["section"] == "Method"
    assert report == seed.HISTORY.get(state, report["expansion_id"])
    assert seed.HISTORY.list(state)[0]["related_count"] == 1
    for direction in report["candidate_directions"]:
        assert validate_body({"directions": [direction]})
    assert "等预算" in report["markdown"]

    options = dict(expansion_id=report["expansion_id"], direction_index=1, paper_ids=[paper["evidence_id"]],
                   activate_direction=True)
    result = seed.create_project_from_expansion(conn, state, **options)
    pid = result["project"]["id"]
    assert result["project"]["stage"] == "framing"
    assert set(result["added_papers"]) == {"2501.00001", "2501.00002"}
    items = PaperShelfStore().list(pid)["items"]
    assert len(items) == 2 and all(item["paper_state"] == "available" for item in items)
    assert DirectionStore().get(pid, 1)["status"] == "active"
    assert active_profiles()[0]["project_id"] == pid
    repeat = seed.create_project_from_expansion(conn, state, **options)
    assert repeat["project"]["id"] == pid and repeat["project"]["replayed"]
    assert repeat["project"]["revision"] == result["project"]["revision"]
    assert repeat["direction_version"] == 1


def test_external_seed_auto_ingest_and_default_draft(seed_db, monkeypatch):
    from app.backend import paper_add

    conn, state = seed_db
    key = "2501.00003"
    source = discovery_arxiv(key, "New Adaptive Retrieval")
    getter = lambda url: atom([source]) if urlsplit(url).hostname == "export.arxiv.org" else {"results": []}
    monkeypatch.setattr(paper_add.arxiv_pull_api, "_embed_decision", lambda _: (False, "disabled", "fixture"))
    monkeypatch.setattr(paper_add.arxiv_pull_api, "_auto_tag_after_ingest", lambda *args: {"state": "ok"})
    report = seed.analyze_seed_paper(conn, state, arxiv_id=key, use_llm=False, auto_ingest=True,
                                    http_get=getter, arxiv_runner=lambda *args, **kwargs: [])
    assert report["seed_paper"]["paper_id"] == key
    assert report["ingestion"]["added"][0]["fulltext"] == "skipped"
    result = seed.create_project_from_expansion(conn, state, expansion_id=report["expansion_id"], paper_ids=[])
    assert result["direction_status"] == "draft"
    assert result["added_papers"] == [key]


def model_output():
    return dict(
        landscape_summary="图任务已存在检索基线，适合核对公平的对照。", landscape_refs=["S", "P1"],
        research_gaps=[dict(gap="是否存在独立增益", rationale="需做对照", evidence_ids=["P1"])] * 3,
        candidate_directions=[dict(tag=tag, title="图检索实验切口", description="在固定预算下验证检索机制。",
                                   why_now="已有检索实验基准。", entry_hypothesis="开关对照存在差异。",
                                   key_baselines=["P1"], suggested_datasets=["GraphBench"],
                                   categories=["cs.IR"], lanes=[dict(query_en="graph retrieval benchmark", requirement="找含对照的工作")],
                                   seed_and_core_papers=["S", "P1"]) for tag in ("ablation", "robustness")],
    )


def test_model_grounds_baselines_dataset_and_body_in_snapshot(seed_db):
    conn, state = seed_db
    caller = FakeCaller([json.dumps(model_output())])
    report = expand(conn, state, title="Adaptive Retrieval for Graphs", use_llm=True, caller=caller)
    assert report["mode"] == "llm"
    assert report["candidate_directions"][0]["key_baselines"][0]["paper_id"] == "2501.00002"
    assert report["research_gaps"][0]["evidence"][0]["title"] == "Adaptive Retrieval Benchmark"
    assert json.loads(caller.requests[0][2])["papers"][0]["body_excerpts"]
    assert caller.requests[0][3]["max_tokens"] == 2800


def test_model_normalizes_string_lanes_and_filters_unknown_categories_and_datasets(seed_db):
    conn, state = seed_db
    output = model_output()
    output["candidate_directions"][0].update(
        categories=["cs.IR", "cs.Fake"], lanes=["graph retrieval benchmark", "adaptive graph retrieval"],
        suggested_datasets=["MissingBench", "GraphBench"],
    )
    output["candidate_directions"][1].update(lanes=[
        None, "非法检索", dict(query="budgeted graph routing", requirement="固定预算"),
        "graph ablation", "retrieval robustness", "sparse routing", "extra query",
    ])
    report = expand(conn, state, paper_id="2501.00001", use_llm=True, caller=FakeCaller([json.dumps(output)]))
    assert report["mode"] == "llm", report["degradation_note"]
    first, second = report["candidate_directions"]
    assert first["categories"] == ["cs.IR"]
    assert first["suggested_datasets"] == ["GraphBench"]
    assert [(lane["query_en"], lane["requirement"]) for lane in first["lanes"]] == [
        ("graph retrieval benchmark", ""), ("adaptive graph retrieval", ""),
    ]
    assert [lane["query_en"] for lane in second["lanes"]] == [
        "budgeted graph routing", "graph ablation", "retrieval robustness", "sparse routing",
    ]
    assert second["lanes"][0]["requirement"] == "固定预算"


@pytest.mark.parametrize("claim", ["指标为 1%", "指标为 3.0", "样本数为 10", "指标为 96.6", "发表于 2027 年"])
def test_grounded_text_accepts_structure_and_percent_shorthand_but_checks_experimental_values(claim):
    papers = [{"year": 2022, "abstract": "Success rate of 96.50%."}, {"year": 2025}]
    text = "第 1 步核对 2023 年的对照，原文成功率为 96.5。"
    assert discovery.grounded_text(text, 100, papers) == text
    with pytest.raises(ValueError, match="无法核对"):
        discovery.grounded_text(claim, 100, papers)


@pytest.mark.parametrize("text", ["（2026）", "( 2026 )", "2026 年", "in 2026", "since 2026",
                                  "from 2026", "circa 2026", "2026-11", "2026/11/30"])
def test_metadata_year_requires_an_explicit_year_form(text):
    papers = [{"year": 2025}, {"year": 2027}]
    assert discovery.grounded_text(text, 100, papers) == text


@pytest.mark.parametrize("claim", ["2026", "2026 tokens", "2026 微秒", "2026 ms", "in 2026 tokens",
                                   "from 2026ms", "in 2026 秒"])
def test_metadata_year_cannot_ground_a_bare_number_or_measurement(claim):
    papers = [{"year": 2025, "abstract": "The next study starts in 2026."}, {"year": 2027}]
    with pytest.raises(ValueError, match="无法核对"):
        discovery.grounded_text(claim, 100, papers)


def test_explicit_year_in_evidence_and_same_digits_in_a_real_measurement_are_supported():
    papers = [{"abstract": "In 2026 we measured 2026 tokens for the full prompt."}]
    text = "2026 年的论文记录了 2026 tokens。"
    assert discovery.grounded_text(text, 100, papers) == text


@pytest.mark.parametrize("unit", ["dB", "ms", "us", "μs", "s", "Hz", "GB", "MB", "KB", "TB",
                                  "tokens", "m", "cm", "mm", "km", "px", "微秒", "毫秒", "秒"])
def test_percent_shorthand_cannot_ground_incompatible_units(unit):
    papers = [{"abstract": "Accuracy reached 42.5%."}]
    for space in ("", " "):
        with pytest.raises(ValueError, match="无法核对"):
            discovery.grounded_text(f"结果为 42.5{space}{unit}时停止。", 100, papers)
    assert discovery.grounded_text("准确率为 42.50 success rate.", 100, papers)


@pytest.mark.parametrize("mutate", [
    lambda out: out.update(landscape_refs=["invented"]),
    lambda out: out.update(landscape_summary="指标提升 75%。"),
    lambda out: out["candidate_directions"][0].update(lanes=["中文", None]),
])
def test_model_invalid_evidence_or_directions_degrade(seed_db, mutate):
    conn, state = seed_db
    output = model_output()
    mutate(output)
    report = expand(conn, state, paper_id="2501.00001", use_llm=True, caller=FakeCaller([json.dumps(output)]))
    assert report["mode"] == "deterministic" and report["degradation_note"]
    assert len(report["candidate_directions"]) == 2


def test_project_failure_rolls_back_project_shelf_and_direction(seed_db, monkeypatch):
    conn, state = seed_db
    report = expand(conn, state, paper_id="2501.00001")

    def fail(*args, **kwargs):
        raise OSError("方向库写入失败")

    monkeypatch.setattr(DirectionStore, "create_draft", fail)
    with pytest.raises(OSError, match="方向库"):
        seed.create_project_from_expansion(conn, state, expansion_id=report["expansion_id"])
    with PaperShelfStore().connection() as storage:
        assert storage.execute("SELECT count(*) FROM research_projects").fetchone()[0] == 0
        assert storage.execute("SELECT count(*) FROM project_papers").fetchone()[0] == 0


def test_module_cli_builds_project_after_fresh_import(seed_db):
    conn, state = seed_db
    report = expand(conn, state, title="自适应检索基准")
    assert report["seed_paper"]["paper_id"] == "2501.00002"
    result = subprocess.run([
        sys.executable, "-m", "reading.seed_to_project", "build-project",
        "--expansion-id", report["expansion_id"], "--papers-db", os.environ["PAPERS_DB"],
        "--state-db", state.execute("PRAGMA database_list").fetchone()[2],
    ], capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(result.stdout)["project"]["stage"] == "framing"


def test_snapshot_project_build_detects_paper_added_to_library_later(seed_db):
    conn, state = seed_db
    candidate = discovery_arxiv("2501.00003v2", "Adaptive Retrieval with Routing")
    report = seed.analyze_seed_paper(conn, state, paper_id="2501.00001", use_llm=False,
                                    http_get=upstream, arxiv_runner=lambda *args, **kwargs: [candidate])
    found = next(paper for paper in report["related_papers"] if paper["arxiv_id"] == "2501.00003v2")
    assert not found["in_library"]
    insert_discovery_paper(conn, "2501.00003v1", candidate["title"], candidate["abstract"])
    result = seed.create_project_from_expansion(conn, state, expansion_id=report["expansion_id"],
                                                paper_ids=["2501.00003"])
    assert set(result["added_papers"]) == {"2501.00001", "2501.00003v1"}
