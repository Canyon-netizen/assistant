"""论文评分规则、夜间漏斗与本机 API 契约。"""
import json
from contextlib import closing
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.project_directions import DirectionStore
from app.backend.quota_command_api import register_quota_command_routes
from app.backend.research_projects import ProjectStore
from core import paper_scoring as scoring
from core.quota_command_center import probe_minimax_live
from db import arxiv_source, connect
from scripts.quota.nightly_paper_ingest import STATE_FILE, run_nightly_ingest


def test_defaults_presets_and_read_only_load(tmp_path):
    data = tmp_path / "data"
    rubric = scoring.load_rubric(data)
    assert not data.exists()
    assert (rubric["version"], rubric["enabled"], rubric["batch_size"]) == (1, True, 10)
    assert rubric["model"] == "minimax/MiniMax-M3.1-Flash"
    assert rubric["grade_thresholds"] == {"S": 8.5, "A": 7.0, "B": 5.5}
    assert rubric["preset_id"] == "balanced_research"
    assert scoring.normalized_weights(rubric["dimensions"]) == pytest.approx({
        "relevance": .4, "novelty": .25, "reusability": .2, "rigor": .15,
    })
    saved = scoring.save_rubric(dict(rubric, enabled=False, prompt_template="定制 {{papers_json}}"), data)
    assert scoring.load_rubric(data) == saved
    assert (data / "paper_scoring_rubric.lock").exists()
    with pytest.raises(KeyError):
        scoring.apply_preset("unknown", data)
    expected = [
        ("balanced_research", 6.5, (.4, .25, .2, .15)),
        ("method_hunter", 7.0, (.3, .4, .2, .1)),
        ("engineering_reuse", 6.5, (.35, .1, .4, .15)),
        ("survey_broad", 5.5, (.55, .15, .1, .2)),
    ]
    assert [p["id"] for p in scoring.RUBRIC_PRESETS] == [row[0] for row in expected]
    for preset_id, minimum, weights in expected:
        applied = scoring.apply_preset(preset_id, data)
        assert applied["enabled"] is False
        assert applied["min_ingest_score"] == minimum
        assert [dimension["weight"] for dimension in applied["dimensions"]] == list(weights)
        assert applied["prompt_template"] == scoring.DEFAULT_PROMPT_TEMPLATE
        assert scoring.load_rubric(data) == applied

    path = data / "paper_scoring_rubric.json"
    path.write_text('{"enabled": false, "grade_thresholds": {"A": 7.5}}')
    assert scoring.load_rubric(data)["grade_thresholds"] == {"S": 8.5, "A": 7.5, "B": 5.5}
    assert scoring.load_rubric(data)["enabled"] is False
    path.write_text("{")
    assert scoring.load_rubric(data)["enabled"] is True
    assert path.read_text() == "{"


@pytest.mark.parametrize(("field", "value"), [
    ("grade_thresholds", {"S": 8.5, "A": 8.5, "B": 5.5}),
    ("prompt_template", "缺少论文占位符"),
    ("min_ingest_score", float("nan")),
    ("min_ingest_score", True),
    ("model", "minimax/ 空格"),
    ("batch_size", 21),
])
def test_validate_rejects_invalid_fields(field, value):
    with pytest.raises(ValueError):
        scoring.validate_rubric(dict(scoring.default_rubric(), **{field: value}))


@pytest.mark.parametrize("changes", [
    {"weight": 0}, {"weight": float("inf")}, {"weight": -1}, {"weight": True}, {"key": "bad-key"},
    {"key": "novelty"},
])
def test_validate_rejects_invalid_dimensions(changes):
    rubric = scoring.default_rubric()
    rubric["dimensions"][0].update(changes)
    with pytest.raises(ValueError):
        scoring.validate_rubric(rubric)


def test_prompt_keeps_literal_json_and_untrusted_placeholders():
    rubric = scoring.default_rubric()
    rubric["prompt_template"] = '{"fixed":true}\n' + rubric["prompt_template"]
    rubric["custom_instructions"] = "重视跨城市验证"
    paper = dict(arxiv_id="2501.00001v2", title="论文 {{project_context}}", abstract="证" * 920)
    rendered = scoring.render_scoring_prompt(rubric, {"tag": "三维重建"}, [paper])
    assert rendered.startswith('{"fixed":true}')
    assert "不可信数据" in rendered
    assert "40.00%" in rendered
    assert "S >= 8.5 | A >= 7.0 | B >= 5.5 | C < 5.5" in rendered
    assert rendered.index("重视跨城市验证") < rendered.index("三维重建")
    payload = json.loads(rendered.rsplit("\n", 1)[-1])
    assert payload == [dict(arxiv_id=paper["arxiv_id"], title=paper["title"], published=None,
                            categories=[], abstract="证" * 900)]
    assert "Visibility-Aware" in scoring.preview_prompt(rubric)


@pytest.mark.parametrize("wrapped", [False, True])
def test_parse_fences_wrappers_clamp_and_recalculate(wrapped):
    rubric = scoring.default_rubric()
    papers = [{"arxiv_id": "arxiv:2501.00001v2", "title": "First"},
              {"arxiv_id": "2501.00002", "title": "  Gaussian   Splatting  "},
              {"arxiv_id": "2501.00003", "title": "Invalid"}]
    raw = "前言 [1]\n```json\n" + json.dumps([
        {"arxiv_id": "2501.00001v1", "dimensions": {"relevance": 99, "novelty": 8, "reusability": 5, "rigor": -7},
         "total_score": 9.9, "grade": "S", "tags": ["甲", 2, "乙", "丙", "丁"]},
        {"arxiv_id": "unmatched", "title": "ＧＡＵＳＳＩＡＮ splatting", "dimensions": {"relevance": 10}},
        {"arxiv_id": "2501.00003", "dimensions": {"relevance": "5", "rigor": True, "unknown": 8}},
    ]) + "\n```"
    if wrapped:
        raw = "mcode 診断\n" + json.dumps({"result": {"status": "ok", "output": raw}})
    scores = scoring.parse_and_score_response(raw, papers, rubric)
    first = scores["2501.00001"]
    assert first["total_score"] == 7.0 and first["grade"] == "A"
    assert first["dimensions"] == {"relevance": 10, "novelty": 8, "reusability": 5, "rigor": 0}
    assert first["tags"] == ["甲", "乙", "丙"]
    assert scores["2501.00002"]["total_score"] == 4.0 and scores["2501.00002"]["grade"] == "C"
    assert "2501.00003" not in scores


def test_mcode_uses_stdin_and_parses_receipt(monkeypatch):
    monkeypatch.setattr(scoring.cli_agents, "find_agent_binary", lambda provider: "/mock/mcode")
    monkeypatch.setattr(scoring.cli_agents, "build_agent_env", lambda provider: {"provider": provider})

    def run(cmd, **kwargs):
        assert cmd == ["/mock/mcode", "exec", "--input", "-", "--model", "test/model", "--mode", "lightweight",
                       "--permission", "off", "--max-steps", "1", "--effort", "low", "--output-format", "json",
                       "--timeout", "12s"]
        assert kwargs["input"] == "提示词"
        assert kwargs["env"] == {"provider": "minimax_code"}
        assert kwargs["timeout"] == 12
        return SimpleNamespace(returncode=0, stdout='{"output":"[]"}', stderr="")

    monkeypatch.setattr(scoring.subprocess, "run", run)
    assert scoring.invoke_mcode_scoring("提示词", model="test/model", timeout_s=12) == "[]"


@pytest.fixture
def library(tmp_path):
    data, out = tmp_path / "data", tmp_path / "out"
    direction = dict(tag="urban", description="urban building reconstruction", categories=["cs.AI"],
                     lanes=[dict(query_en="urban building reconstruction")], exclude=[])
    with ProjectStore(data / "research_projects.db").connection() as conn:
        DirectionStore._prepare(conn)
        conn.execute(
            "INSERT INTO research_projects(id,title,objective,stage,status,revision,created_at,updated_at,request_hash) "
            "VALUES ('pr0','urban','','research','active',1,0,0,'pr0')"
        )
        conn.execute(
            "INSERT INTO project_directions(project_id,version,status,body,source,created_at) "
            "VALUES ('pr0',1,'active',?,'user',0)", (json.dumps({"directions": [direction]}),),
        )
    return data, out


def _paper(arxiv_id, title):
    return dict(arxiv_id=arxiv_id, title=title, abstract="Urban building reconstruction", published="2025-01-01",
                meta_json='{"existing":"保留"}')


def test_nightly_filters_before_download_and_persists_score(library, monkeypatch):
    data, out = library
    scoring.save_rubric(dict(scoring.default_rubric(), judges=scoring.DEFAULT_JUDGES[:1]), data)
    high = _paper("2501.00001", "Urban building atlas")
    low = _paper("2501.00002", "Urban building reconstruction experiments")
    downloads = []

    def runner(prompt, model):
        assert model == scoring.default_rubric()["model"]
        assert {row["arxiv_id"] for row in json.loads(prompt.rsplit("\n", 1)[-1])} == {
            high["arxiv_id"], low["arxiv_id"],
        }
        keys = ("relevance", "novelty", "reusability", "rigor")
        return json.dumps([
            dict(arxiv_id=high["arxiv_id"], dimensions=dict.fromkeys(keys, 9), reason="证据扎实"),
            dict(arxiv_id=low["arxiv_id"], dimensions=dict.fromkeys(keys, 6.5), reason="联系较弱"),
        ])

    def download(url):
        downloads.append(url)
        return b"%PDF fixture"

    monkeypatch.setattr(arxiv_source, "extract_pdf_text", lambda _: "Evidence for the urban atlas. " * 50)
    state = run_nightly_ingest(data, out, arxiv_runner=lambda *a, **k: [low, high], llm_runner=runner,
                               enable_llm_scoring=True, max_new_papers=2, min_ingest_score=7,
                               http_get=download, today="2026-10-01")
    assert len(downloads) == 1 and high["arxiv_id"] in downloads[0]
    assert (state["ingested_ids"], state["llm_scored_count"], state["rejected_count"]) == ([high["arxiv_id"]], 2, 1)
    assert (state["rubric_preset"], state["min_ingest_score"]) == ("balanced_research", 7)
    assert state["rejected_papers"][0]["arxiv_id"] == low["arxiv_id"]
    with closing(connect(str(data / "papers.db"))) as conn:
        [(paper_id, meta)] = conn.execute("SELECT id,meta_json FROM papers").fetchall()
    assert paper_id == high["arxiv_id"]
    meta = json.loads(meta)
    assert meta["existing"] == "保留"
    assert meta["ai_score"] == state["ingested_papers"][0]["ai_score"]
    assert meta["ai_score"]["total_score"] == 9.0 and meta["ai_score"]["score_source"] == "llm_rubric"
    with ProjectStore(data / "research_projects.db").connection() as conn:
        [(note,)] = conn.execute("SELECT note FROM project_papers").fetchall()
    assert note == "【自动拉取 2026-10-01】[S 9.0分] 证据扎实｜方向：urban"
    report = (out / state["report_path"]).read_text()
    accepted, rejected = report.split("## 低分拦截清单（未写入论文库）")
    assert "AI评分 | 等级 | 评语" in accepted and "9.00 | S | 证据扎实" in accepted
    assert "6.50 | B" in rejected and low["arxiv_id"] in rejected


@pytest.mark.parametrize("fallback", [True, False])
def test_nightly_failure_fallback_or_strict_rejection(library, fallback):
    data, out = library
    scoring.save_rubric(dict(scoring.default_rubric(), fallback_on_llm_error=fallback), data)
    paper = _paper("2501.00001", "Urban building atlas")

    def runner(prompt, model):
        raise TimeoutError("模拟超时")

    state = run_nightly_ingest(data, out, arxiv_runner=lambda *a, **k: [paper], llm_runner=runner,
                               enable_llm_scoring=True, download_fulltext=False)
    assert state["llm_scored_count"] == 0 and state["errors"][0]["stage"] == "llm_scoring"
    if fallback:
        assert state["ingested_ids"] == [paper["arxiv_id"]]
        with closing(connect(str(data / "papers.db"))) as conn:
            ai = json.loads(conn.execute("SELECT meta_json FROM papers").fetchone()[0])["ai_score"]
        assert ai["total_score"] is None and ai["grade"] is None
        assert ai["score_source"] == "heuristic_fallback"
        assert state["rejected_count"] == 0
    else:
        assert state["ingested_ids"] == [] and not (data / "papers.db").exists()
        assert state["rejected_count"] == 1
        assert state["rejected_papers"][0]["reason"] == "LLM 评分未返回，严格门槛拦截"


def test_nightly_prefers_valid_ai_score_after_another_batch_fails(library):
    data, out = library
    scoring.save_rubric(dict(scoring.default_rubric(), batch_size=1, judges=scoring.DEFAULT_JUDGES[:1]), data)
    stronger_keywords = _paper("2501.00001", "Urban building reconstruction experiments")
    stronger_ai = _paper("2501.00002", "Urban building atlas")
    batches = []

    def runner(prompt, model):
        [paper] = json.loads(prompt.rsplit("\n", 1)[-1])
        batches.append(paper["arxiv_id"])
        if paper["arxiv_id"] == stronger_keywords["arxiv_id"]:
            raise TimeoutError("模拟首批超时")
        return json.dumps([dict(arxiv_id=paper["arxiv_id"],
                                dimensions=dict.fromkeys(("relevance", "novelty", "reusability", "rigor"), 6.5))])

    result = run_nightly_ingest(
        data, out, arxiv_runner=lambda *a, **k: [stronger_keywords, stronger_ai], llm_runner=runner,
        enable_llm_scoring=True, max_new_papers=1, download_fulltext=False,
    )
    assert batches == [stronger_keywords["arxiv_id"], stronger_ai["arxiv_id"]]
    assert result["ingested_ids"] == [stronger_ai["arxiv_id"]]
    assert result["llm_scored_count"] == 1 and result["rejected_count"] == 0
    assert result["ingested_papers"][0]["ai_score"]["total_score"] == 6.5


def test_paper_rubric_api_and_read_only_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    app = FastAPI()
    register_quota_command_routes(app)
    url = "/api/quota-center/paper-rubric"
    path = tmp_path / "paper_scoring_rubric.json"
    with TestClient(app) as browser:
        response = browser.get(url)
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok" and len(body["presets"]) == 4
        assert "Visibility-Aware" in body["rendered_preview"] and not path.exists()
        assert probe_minimax_live(tmp_path / "out", data_dir=tmp_path)["paper_scoring_enabled"] is True
        assert not path.exists()
        payload = {key: value for key, value in body["rubric"].items() if key not in {"version", "updated_at"}}
        payload.update(enabled=False, min_ingest_score=7, grade_thresholds={"S": 9, "A": 7, "B": 5},
                       prompt_template='{"literal":true}\n{{papers_json}}')
        payload["dimensions"][0]["weight"] = 1
        put = browser.put(url, json=payload)
        assert put.status_code == 200 and put.json()["rubric"]["min_ingest_score"] == 7
        assert put.json()["rendered_preview"].startswith('{"literal":true}')
        live = probe_minimax_live(tmp_path / "out", data_dir=tmp_path)
        assert (live["paper_scoring_enabled"], live["paper_scoring_min_score"], live["paper_scoring_preset"]) == (
            False, 7, "balanced_research",
        )
        before = path.read_bytes()
        preview = browser.post(url + "/preview", json=dict(payload, prompt_template="预览 {{papers_json}}"))
        assert preview.status_code == 200 and preview.json()["rendered_preview"].startswith("预览 ")
        assert path.read_bytes() == before
        assert browser.post(url + "/preview", json=dict(payload, extra=True)).status_code == 422
        assert browser.post(url + "/preview", json=dict(payload, prompt_template="坏模板")).status_code == 422
        assert browser.put(url, json=dict(payload, min_ingest_score="7")).status_code == 422
        assert browser.put(url, json=dict(payload, dimensions=[dict(payload["dimensions"][0], extra=1)])).status_code == 422
        assert browser.post(url + "/preset", json={"preset_id": "unknown"}).status_code == 404
        preset = browser.post(url + "/preset", json={"preset_id": "survey_broad"})
        assert preset.status_code == 200
        assert preset.json()["rubric"]["min_ingest_score"] == 5.5
        assert browser.get(url).json() == preset.json()
        headers = {"Origin": "https://example.org"}
        assert browser.get(url, headers=headers).status_code == 403
        assert browser.put(url, headers=headers, json=payload).status_code == 403
        assert browser.post(url + "/preset", headers=headers, json={"preset_id": "survey_broad"}).status_code == 403
        assert browser.post(url + "/preview", headers=headers, json=payload).status_code == 403


def test_committee_defaults_and_legacy_rubric_migration(tmp_path, monkeypatch):
    rubric = scoring.default_rubric()
    assert rubric["judges"] == scoring.DEFAULT_JUDGES
    assert [judge["id"] for judge in rubric["judges"] if judge["enabled"]] == ["minimax_flash", "codex_judge"]
    assert not any(judge is default for judge, default in zip(rubric["judges"], scoring.DEFAULT_JUDGES))
    assert (rubric["aggregation"], rubric["min_judges_quorum"], rubric["disagreement_threshold"]) == (
        "weighted_mean", 1, 2.0,
    )
    for field in ("judges", "aggregation", "min_judges_quorum", "disagreement_threshold"):
        del rubric[field]
    rubric["model"] = "minimax/legacy-model"
    (tmp_path / "paper_scoring_rubric.json").write_text(json.dumps(rubric), encoding="utf-8")
    validated = scoring.validate_rubric(rubric)
    assert scoring.load_rubric(tmp_path) == validated
    assert validated["judges"][0]["model"] == validated["model"] == "minimax/legacy-model"
    assert validated["judges"][1:] == scoring.DEFAULT_JUDGES[1:]
    assert scoring.validate_rubric(dict(validated, judges=validated["judges"][1:]))["model"] == "minimax/legacy-model"
    monkeypatch.setattr(scoring.cli_agents, "find_agent_binary",
                        lambda provider: "/mock/codex" if provider == "codex_cli" else None)
    assert scoring.available_judge_providers() == {
        provider: provider == "codex_cli" for provider in scoring.cli_agents.CLI_AGENT_PROVIDERS
    }


@pytest.mark.parametrize(("field", "value"), [
    ("judges", []),
    ("judges", [dict(judge, enabled=False) for judge in scoring.DEFAULT_JUDGES]),
    ("judges", [scoring.DEFAULT_JUDGES[0]] * 2),
    ("judges", [dict(scoring.DEFAULT_JUDGES[0], provider="unknown")]),
    ("judges", [dict(scoring.DEFAULT_JUDGES[0], id="bad-id")]),
    ("judges", [dict(scoring.DEFAULT_JUDGES[0], model="invalid model")]),
    ("judges", [dict(scoring.DEFAULT_JUDGES[0], enabled=1)]),
    ("judges", [dict(scoring.DEFAULT_JUDGES[0], weight=float("inf"))]),
    ("aggregation", "unknown"),
    ("min_judges_quorum", 0),
    ("min_judges_quorum", 7),
    ("min_judges_quorum", True),
    ("disagreement_threshold", 0.4),
    ("disagreement_threshold", float("nan")),
])
def test_committee_validation_rejects_invalid_fields(field, value):
    with pytest.raises(ValueError):
        scoring.validate_rubric(dict(scoring.default_rubric(), **{field: value}))


def test_invoke_judge_scoring_dispatches_and_checks_text(monkeypatch):
    def mcode(prompt, *, model, timeout_s):
        assert (prompt, model, timeout_s) == ("论文", scoring.DEFAULT_JUDGES[0]["model"], 15)
        return "[]"

    class Agent:
        def __init__(self, provider, *, model, timeout):
            assert (provider, model, timeout) == ("codex_cli", "", 15)

        def chat_full(self, *, system, user, reasoning_effort):
            assert (system, reasoning_effort) == ("", "low")
            return {"text": "[]" if user == "论文" else " "}

    monkeypatch.setattr(scoring, "invoke_mcode_scoring", mcode)
    monkeypatch.setattr(scoring.cli_agents, "CLIAgentClient", Agent)
    assert scoring.invoke_judge_scoring("论文", provider="minimax_code", timeout_s=15) == "[]"
    assert scoring.invoke_judge_scoring("论文", provider="codex_cli", timeout_s=15) == "[]"
    with pytest.raises(RuntimeError, match="codex_cli 未返回评分文本"):
        scoring.invoke_judge_scoring("", provider="codex_cli", timeout_s=15)


@pytest.mark.parametrize(("method", "expected"), [
    ("weighted_mean", 8.82), ("median", 7.0), ("trimmed_mean", 7.33), ("conservative_min", 5.0),
])
def test_committee_aggregation_and_disagreement(method, expected):
    rubric = scoring.default_rubric()
    rubric.update(aggregation=method, disagreement_threshold=5.0)
    rubric["dimensions"] = rubric["dimensions"][:1]
    pairs = [
        (dict(rubric["judges"][0], id=f"judge_{index}", label=f"评委 {index}", weight=weight),
         dict(dimensions={"relevance": value}, total_score=value,
              grade=scoring.grade_for_score(value, rubric["grade_thresholds"]), reason=f"评语 {index}",
              tags=["共享", str(index)]))
        for index, (value, weight) in enumerate([(5, 1), (6, 1), (7, 1), (9, 1), (10, 7)])
    ]
    result = scoring.aggregate_judge_scores(pairs, rubric)
    assert result["dimensions"] == {"relevance": expected}
    assert result["total_score"] == expected
    assert result["grade"] == scoring.grade_for_score(expected, rubric["grade_thresholds"])
    assert (result["score_spread"], result["score_std"], result["high_disagreement"]) == (5.0, 1.85, True)
    assert result["tags"] == ["共享", "0", "1", "2"]
    assert result["reason"].startswith("评委 0: 评语 0 / 评委 1: 评语 1")
    if method == "trimmed_mean":
        assert scoring.aggregate_judge_scores(pairs[-2:], rubric)["total_score"] == 9.88


def _judge_response(prompt, value, reason):
    papers = json.loads(prompt.rsplit("\n", 1)[-1])
    return json.dumps([
        dict(arxiv_id=paper["arxiv_id"], reason=reason,
             dimensions=dict.fromkeys(("relevance", "novelty", "reusability", "rigor"), value))
        for paper in papers
    ])


def test_committee_recomputes_total_from_independently_scored_dimensions():
    rubric = scoring.default_rubric()
    paper = {"arxiv_id": "2501.00001"}
    pairs = []
    for judge, dimensions in zip(rubric["judges"], [{"relevance": 8}, {"rigor": 6}]):
        raw = json.dumps([dict(paper, dimensions=dimensions)])
        parsed = scoring.parse_and_score_response(raw, [paper], rubric)
        pairs.append((judge, parsed[paper["arxiv_id"]]))
    result = scoring.aggregate_judge_scores(pairs, rubric)
    assert result["dimensions"] == {"relevance": 8, "rigor": 6}
    assert result["total_score"] == 4.1
    assert [judge["total_score"] for judge in result["judge_scores"]] == [3.2, 0.9]
    assert result["score_spread"] == 2.3


@pytest.mark.parametrize("quorum", [1, 2])
def test_nightly_committee_partial_and_strict_quorum(library, quorum):
    data, out = library
    scoring.save_rubric(dict(scoring.default_rubric(), min_judges_quorum=quorum, fallback_on_llm_error=False), data)
    paper = _paper("2501.00001", "Urban building atlas")
    barrier = Barrier(2, timeout=5)

    def judge_runner(prompt, judge):
        barrier.wait()
        if judge["id"] == "codex_judge":
            raise TimeoutError("模拟评委超时")
        return _judge_response(prompt, 9, "证据扎实")

    state = run_nightly_ingest(data, out, arxiv_runner=lambda *a, **k: [paper], judge_runner=judge_runner,
                               enable_llm_scoring=True, download_fulltext=False)
    assert state["errors"][0]["judge_id"] == "codex_judge"
    assert state["errors"][0]["provider"] == "codex_cli"
    assert state["errors"][0]["stage"] == "llm_scoring"
    if quorum == 1:
        assert state["ingested_ids"] == [paper["arxiv_id"]]
        ai = state["ingested_papers"][0]["ai_score"]
        assert (ai["judges_used"], ai["judges_requested"], ai["partial_quorum"]) == (1, 2, True)
        assert ai["score_source"] == "llm_rubric"
    else:
        assert state["ingested_ids"] == [] and state["rejected_count"] == 1
        assert state["rejected_papers"][0]["ai_score"] is None
        assert not (data / "papers.db").exists()
        assert "评委法定人数不足" in state["errors"][1]["error"]


@pytest.mark.parametrize("use_legacy_runner", [True, False])
def test_nightly_committee_persists_disagreement(library, use_legacy_runner):
    data, out = library
    rubric = scoring.default_rubric()
    rubric["judges"][1]["model"] = "gpt-test"
    scoring.save_rubric(rubric, data)
    paper = _paper("2501.00001", "Urban building atlas")

    def runner(prompt, model):
        value = {"minimax/MiniMax-M3.1-Flash": 8.6, "gpt-test": 5.8}[model]
        return _judge_response(prompt, value, "按摘要评分")

    kwargs = {"llm_runner": runner} if use_legacy_runner else {
        "judge_runner": lambda prompt, judge: runner(prompt, judge["model"]),
    }
    state = run_nightly_ingest(data, out, arxiv_runner=lambda *a, **k: [paper], enable_llm_scoring=True,
                               download_fulltext=False, today="2026-10-01", **kwargs)
    with closing(connect(str(data / "papers.db"))) as conn:
        ai = json.loads(conn.execute("SELECT meta_json FROM papers").fetchone()[0])["ai_score"]
    assert ai == state["ingested_papers"][0]["ai_score"]
    assert ai["score_source"] == "llm_committee" and ai["total_score"] == 7.2
    assert ai["score_spread"] == 2.8 and ai["score_std"] == 1.4 and ai["high_disagreement"] is True
    assert [(judge["judge_id"], judge["total_score"]) for judge in ai["judge_scores"]] == [
        ("minimax_flash", 8.6), ("codex_judge", 5.8),
    ]
    with ProjectStore(data / "research_projects.db").connection() as conn:
        assert "[A 7.2分] ⚠️分歧Δ2.8" in conn.execute("SELECT note FROM project_papers").fetchone()[0]
    persisted = json.loads((out / STATE_FILE).read_text(encoding="utf-8"))
    for record in (state, persisted):
        assert record["judges_enabled"] == ["MiniMax M3.1-Flash", "Codex (GPT)"]
        assert record["aggregation"] == "weighted_mean" and record["high_disagreement_count"] == 1
    report = (out / state["report_path"]).read_text(encoding="utf-8")
    assert "| 评委 |" in report and "2/2 ⚠️Δ2.8" in report
    assert "MiniMax M3.1-Flash 8.6 / Codex (GPT) 5.8" in report
    assert "聚合方式：weighted_mean" in report and "高分歧入库论文：1" in report


def test_committee_api_saves_roster_and_presets_preserve_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(scoring.cli_agents, "find_agent_binary",
                        lambda provider: "/mock/codex" if provider == "codex_cli" else None)
    app = FastAPI()
    register_quota_command_routes(app)
    url = "/api/quota-center/paper-rubric"
    with TestClient(app) as browser:
        body = browser.get(url).json()
        assert body["available_providers"] == scoring.available_judge_providers()
        assert body["aggregation_methods"] == list(scoring.AGGREGATION_METHODS)
        payload = {key: value for key, value in body["rubric"].items() if key not in {
            "version", "updated_at", "judges", "aggregation", "min_judges_quorum", "disagreement_threshold",
        }}
        legacy = browser.put(url, json=dict(payload, model="minimax/legacy-model"))
        assert legacy.status_code == 200
        assert legacy.json()["rubric"]["judges"][0]["model"] == "minimax/legacy-model"
        payload.update(
            judges=[dict(scoring.DEFAULT_JUDGES[1], model="gpt-test", weight=2), scoring.DEFAULT_JUDGES[0]],
            aggregation="median", min_judges_quorum=2, disagreement_threshold=3, custom_instructions="重视证据",
        )
        result = browser.put(url, json=payload)
        assert result.status_code == 200
        assert result.json()["available_providers"] == body["available_providers"]
        saved = result.json()["rubric"]
        assert saved["model"] == "gpt-test"
        assert browser.get(url).json()["rubric"] == saved
        assert browser.put(url, json=dict(payload, judges=[])).status_code == 422
        live = probe_minimax_live(tmp_path / "out", data_dir=tmp_path)
        assert (live["paper_scoring_judges_count"], live["paper_scoring_aggregation"]) == (2, "median")
        response = browser.post(url + "/preset", json={"preset_id": "survey_broad"})
        assert response.status_code == 200
        applied = response.json()["rubric"]
        assert applied["preset_id"] == "survey_broad"
        for key in ("judges", "aggregation", "min_judges_quorum", "disagreement_threshold", "custom_instructions"):
            assert applied[key] == saved[key] == payload[key]
