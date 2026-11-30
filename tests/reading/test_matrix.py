"""使用临时 SQLite 和脚本化模型核对抽取、溯源与导出。"""
import csv
import io
import json
import sqlite3
from contextlib import closing
from threading import Barrier, Event

import pytest

from db import connect
from mcp_server.state import connect_state
from reading import evidence, matrix
from reading.llm import BudgetExceeded
from tests.reading.fakes import FakeCaller


FIRST = "2611.26516v2"
SECOND = "arxiv:2611.26517v1"
METADATA = "10.1000/meta"
QUOTE = "The benchmark accuracy was 91.2%."
DIMENSIONS = ["method", "metrics_results"]


@pytest.fixture
def library(tmp_path):
    """建有正文、仅摘要和仅元数据的论文，以及一个旧版记录。"""
    path = tmp_path / "papers.db"
    with closing(connect(str(path))) as conn, conn:
        conn.executemany("INSERT INTO papers (id,title,abstract,year,venue,url) VALUES (?,?,?,?,?,?)", [
            (FIRST, r"A\B %_&#${}~^ | <tag>", "We compare two approaches.", 2026, "ExampleConf", "https://example.org/p"),
            ("2611.26516v1", "Older version", "", 2026, None, None),
            (SECOND, "Second paper", "The baseline was 85%.", 2025, "ExampleConf", None),
            (METADATA, "Metadata paper", "   ", 2024, None, None),
        ])
        conn.executemany("INSERT INTO authors (id,name) VALUES (?,?)", [(1, "Second"), (2, "First")])
        conn.executemany("INSERT INTO paper_authors VALUES (?,?,?)", [(FIRST, 1, 2), (FIRST, 2, 1)])
        conn.executemany("INSERT INTO chunks (id,paper_id,seq,section,text) VALUES (?,?,?,?,?)", [
            (1, FIRST, 0, "Related Work", "Earlier research " * 2000),
            (12, FIRST, 1, "3. Method", "The architecture uses a sparse encoder.\n" + "Long method " * 1300),
            (13, FIRST, 2, "4. Experiments", "We used the Wild Birds benchmark."),
            (14, FIRST, 3, "4.1 Results", QUOTE),
            (15, FIRST, 4, "Limitations", "Only English input was studied."),
            (16, FIRST, 5, "References", "A paper title with a distracting 100%."),
        ])
    return path


def _cell(summary="对比结论", *, quote="", ids=None, status="found"):
    return {"summary": summary, "status": status, "quote": quote,
            "chunk_ids": [] if ids is None else ids, "section": "模型猜的章节"}


def _response(method, metrics):
    return json.dumps(dict(zip(DIMENSIONS, (method, metrics))), ensure_ascii=False)


def _request_paper_id(user):
    return json.JSONDecoder().raw_decode(user)[0]["paper_id"]


class _MatrixCaller:
    """并发请求按论文匹配各自的脚本。"""

    def __init__(self, scripts):
        self.callers = {key: FakeCaller(results) for key, results in scripts.items()}

    def call(self, name, system, user, **kwargs):
        key = _request_paper_id(user) if name == "matrix-extract" else name
        return self.callers[key].call(name, system, user, **kwargs)


def _preview(library, **kwargs):
    with closing(matrix.open_papers_db(library)) as conn:
        return matrix.build_matrix(conn, [FIRST, SECOND, METADATA], use_llm=False, **kwargs)


def test_resolve_exact_prefix_versions_and_aliases(library):
    """以实际库 ID 为准，无版本输入选库中最新版本，保留用户顺序。"""
    with closing(matrix.open_papers_db(library)) as conn:
        result = matrix.resolve_paper_ids(conn, [SECOND, "2611.26516", FIRST, "2611.26517v1", METADATA])
        assert result == [SECOND, FIRST, METADATA]
        assert matrix.resolve_paper_ids(conn, ["arxiv:2611.26516v1", SECOND]) == ["2611.26516v1", SECOND]
        with pytest.raises(ValueError, match="2 至 10"):
            matrix.resolve_paper_ids(conn, [SECOND, "2611.26517v1"])
        with pytest.raises(LookupError, match="不在本机库"):
            matrix.resolve_paper_ids(conn, [FIRST, "2611.26517v2"])
        with pytest.raises(ValueError, match="paper_id"):
            matrix.resolve_paper_ids(conn, [FIRST, "  "])
        keys = [str(number) for number in range(11)]
        with conn:
            conn.executemany("INSERT INTO papers (id,title) VALUES (?,?)", [(key, key) for key in keys])
        with pytest.raises(ValueError, match="2 至 10"):
            matrix.resolve_paper_ids(conn, keys)


def test_sample_prioritizes_each_section_under_budget():
    """普通正文很长时，关键章节仍各有一个带编号的选段。"""
    sections = ["Related Work", "Abstract", "Introduction", "Method", "Architecture",
                "Datasets", "Experiment", "Results", "Evaluation", "Limitations", "Conclusion",
                "References"]
    chunks = [{"id": n, "seq": n, "section": section, "text": section * 3000}
              for n, section in enumerate(sections, 1)]
    context, sampled, abstract = matrix._sample_context("摘要" * 3000, chunks)
    assert len(context) <= 18_000 and len(abstract) == 2400
    assert list(sampled)[:10] == list(range(2, 12))
    assert all(f"[chunk:{n} | §{sections[n - 1]}]" in context for n in range(2, 12))
    assert "[chunk:12" not in context
    assert context.startswith("[abstract]")


def test_verify_cells_uses_only_quoted_source_and_its_real_section():
    """过滤幻觉和其他编号，恢复原样引文，保留未核验项以供人工复查。"""
    chunks = {12: {"section": "3. Method", "text": "A sparse\n  encoder was used."},
              14: {"section": "4.1 Results", "text": QUOTE}}
    checked = matrix.verify_cell_evidence(
        _cell(quote="a SPARSE encoder was used.", ids=[999, 14, 12, 12, True]), chunks, "",
    )
    assert checked["evidence_verified"] is True
    assert checked["section"] == "3. Method" and checked["chunk_ids"] == [12]
    assert checked["quote"] == "A sparse\n  encoder was used."
    unverified = matrix.verify_cell_evidence(
        _cell(quote=QUOTE.replace("91.2", "99.9"), ids=[14, 999]), chunks, "",
    )
    assert unverified["chunk_ids"] == [14] and unverified["evidence_verified"] is False
    assert unverified["chunk_excerpt"] == QUOTE and "逐字核验" in unverified["verification_note"]
    beyond_sample = {14: dict(chunks[14], sampled_text="The benchmark")}
    checked = matrix.verify_cell_evidence(_cell(quote=QUOTE, ids=[14]), beyond_sample, None)
    assert checked["evidence_verified"] is False and checked["chunk_excerpt"] == QUOTE
    hallucinated = matrix.verify_cell_evidence(_cell(quote="Fabricated evidence.", ids=[999]), chunks, "")
    assert hallucinated["chunk_ids"] == [] and hallucinated["evidence_verified"] is False
    abstract = matrix.verify_cell_evidence(_cell(quote=QUOTE, ids=[12]), chunks, QUOTE)
    assert abstract["section"] == "Abstract" and abstract["chunk_ids"] == []
    assert abstract["evidence_verified"] is True
    missing = matrix.verify_cell_evidence(
        _cell(summary="原文未提及更多数据", quote=QUOTE, ids=[14]), chunks, "",
    )
    assert missing["status"] == "not_mentioned" and missing["evidence_verified"] is True
    assert not missing["chunk_ids"] and not missing["quote"]


def test_pdf_line_breaks_ground_the_same_quote_in_matrix_and_workflows():
    source = (
        "Fast-JEPA achieves the high-\nest complete-\nplanning score of 96.50% at 10.88 ms, "
        "improv- ing Rela-\ntive ro-\nbustness across configura-\ntions."
    )
    quote = (
        "Fast-JEPA achieves the highest complete-planning score of 96.50% at 10.88 ms, "
        "improving Relative robustness across configurations."
    )
    assert matrix._literal_quote(quote, source) == quote
    assert evidence.original_quote(quote, source) == quote
    assert matrix._literal_quote(quote, source + "\n" + quote) == quote
    for changed in (
        quote.replace("96.50%", "96.51%"),
        quote.replace("96.50%", "96.50"),
        quote.replace("10.88", "10.8"),
        quote.replace("robustness", "reliability"),
    ):
        assert matrix._literal_quote(changed, source) is None
        assert evidence.original_quote(changed, source) == ""


@pytest.mark.parametrize(("source", "quote"), [
    ("The score was 96.50% overall.", "6.50% overall."),
    ("The score was .50% overall.", "50% overall."),
    ("The score was -96.50% overall.", "96.50% overall."),
    ("The score was 96.50% overall.", "The score was 96"),
    ("The score was 96.50% overall.", "The score was 96.50"),
    ("It reaches the high-\nest score.", "It reaches the high"),
    ("We used an xpress pipeline.", "We used an ×press pipeline."),
    ("We used 4xpress machines.", "We used 4×press machines."),
])
def test_literal_quote_does_not_match_changed_number_or_word_fragments(source, quote):
    assert matrix._literal_quote(quote, source) is None


def test_literal_quote_returns_original_typography():
    source = "The authors’ complete- planning system uses “2 × 4” tiles — per stage."
    quote = """The authors' complete-planning system uses "2 x 4" tiles - per stage."""
    assert matrix._literal_quote(quote, source) == source.replace("complete- planning", "complete-planning")
    assert matrix._literal_quote(quote.replace("2 x 4", "2 x 5"), source) is None


@pytest.mark.parametrize(("quote", "source"), [
    (r"5.04$\times$ inference", "5.04× inference"),
    (r"5.04\times inference", "5.04× inference"),
    ("5.04x inference", "5.04× inference"),
    ("5.04× inference", "5.04x inference"),
    ("5.04x, averaged", "5.04×, averaged"),
    (r"3$\times$3 tiles", "3×3 tiles"),
])
def test_literal_quote_matches_multiplication_typography(quote, source):
    assert matrix._literal_quote(quote, source) == source
    assert matrix._literal_quote("5.05× inference", "5.04× inference") is None


@pytest.mark.parametrize("value", [811, "811", "#811", " chunk: 811 "])
def test_chunk_id_is_parsed_and_given_priority_in_matrix(value):
    assert evidence.parse_chunk_id(value) == 811
    cell = _cell(quote=QUOTE, ids=[value])
    parsed = matrix._parse_cells({"method": dict(cell)}, ["method"])
    assert parsed["method"]["chunk_ids"] == [811]
    chunks = {810: dict(section="Introduction", text=QUOTE), 811: dict(section="Results", text=QUOTE)}
    checked = matrix.verify_cell_evidence(cell, chunks, None)
    assert checked["chunk_ids"] == [811] and checked["section"] == "Results"


@pytest.mark.parametrize("value", [True, False, None, 811.0, "811.0", "#", "chunk:#811", "²"])
def test_invalid_chunk_id_is_rejected(value):
    assert evidence.parse_chunk_id(value) is None
    cell = _cell(quote=QUOTE, ids=[value])
    with pytest.raises(ValueError, match="chunk_ids"):
        matrix._parse_cells({"method": cell}, ["method"])
    checked = matrix.verify_cell_evidence(cell, {1: dict(section="Results", text="Unrelated text.")}, None)
    assert checked["chunk_ids"] == []


def test_malformed_json_is_retried_with_last_error():
    """漏写左花括号后，提前闭合的前缀不能当作完整输出。"""
    broken = '{"metrics_results": "准确率 91.2%", "status": "found"},\n"method": {}}'
    corrected = _response(_cell(status="not_mentioned"), _cell("准确率 91.2%", quote=QUOTE))
    fake = FakeCaller([broken, f"下面是结果。\n{corrected}\n抽取完成。"])
    cells = matrix._extract(fake, {"paper_id": FIRST, "title": "测试"}, DIMENSIONS, QUOTE, {}, QUOTE)
    first, second = fake.requests
    assert first[3]["temperature"] == 0 and second[3]["temperature"] == 0.2
    assert second[2].startswith(first[2]) and "Extra data: line 1" in second[2]
    assert "summary/status/chunk_ids/section/quote" in second[2]
    assert cells["metrics_results"]["evidence_verified"] is True


def test_long_quote_is_verified_in_full_before_truncation():
    quote = "We evaluate the sparse encoder on " + "several controlled benchmarks, " * 7 + "using fixed seeds."
    assert len(quote) > matrix._QUOTE_CHARS
    fake = FakeCaller([_response(_cell(quote=quote), _cell(quote=quote.replace("fixed", "random")))])
    cells = matrix._extract(fake, {"paper_id": FIRST, "title": "测试"}, DIMENSIONS, quote, {}, quote)
    assert len(fake.requests) == 1
    assert cells["method"]["evidence_verified"] is True
    assert cells["method"]["quote"] == quote[:matrix._QUOTE_CHARS]
    assert cells["metrics_results"]["evidence_verified"] is False


def test_original_quote_checks_all_460_characters_before_truncating():
    quote = "The same encoder was evaluated on every split. " * 9 + "The final result was 91.234% overall."
    assert len(quote) == 460
    assert evidence.original_quote(quote, quote) == quote[:420]
    assert evidence.original_quote(quote, quote, max_chars=460) == quote
    assert evidence.original_quote(quote.replace("91.234%", "91.235%"), quote) == ""
    assert evidence.original_quote(quote + " " + quote, quote + " " + quote) == ""


@pytest.mark.parametrize("separator", ["...", "…"])
def test_ellipsis_requires_every_fragment_in_the_same_source(separator):
    first = "The sparse\nencoder was used."
    source = f"{first} Two baselines were evaluated. {QUOTE}"
    chunks = {12: dict(section="Results", text=source)}
    quote = f"The sparse encoder was used. {separator} {QUOTE}"
    checked = matrix.verify_cell_evidence(_cell(quote=quote, ids=[12]), chunks, "")
    assert checked["evidence_verified"] is True
    assert checked["quote"] == f"{first} ... {QUOTE}"
    assert evidence.original_quote(quote, source) == f"{first} ... {QUOTE}"
    assert evidence.original_quote(quote.replace("sparse", "dense"), source) == ""
    assert evidence.original_quote(quote.replace("91.2", "99.9"), source) == ""
    fabricated = matrix.verify_cell_evidence(_cell(quote=quote.replace("91.2", "99.9")), chunks, "")
    assert fabricated["evidence_verified"] is False
    separate = {12: dict(section="Method", text=first), 14: dict(section="Results", text=QUOTE)}
    assert not matrix.verify_cell_evidence(_cell(quote=quote, ids=[12, 14]), separate, "")["evidence_verified"]


def test_wrong_chunk_id_is_corrected_in_source_order():
    chunks = {12: dict(seq=1, section="Method", text="The architecture uses a sparse encoder."),
              14: dict(seq=3, section="Discussion", text=QUOTE),
              15: dict(seq=2, section="Results", text=QUOTE)}
    checked = matrix.verify_cell_evidence(_cell(quote=QUOTE, ids=[12]), chunks, "")
    assert checked["evidence_verified"] is True
    assert checked["chunk_ids"] == [15] and checked["section"] == "Results"
    declared = matrix.verify_cell_evidence(_cell(quote=QUOTE, ids=[14]), chunks, QUOTE)
    assert declared["chunk_ids"] == [14] and declared["section"] == "Discussion"


def test_model_json_retries_and_synthesis(library):
    """重试截断和结构错误，并用跨篇摘录完成带类别的洞察。"""
    first = _response(_cell(quote="The architecture uses a sparse encoder.", ids=[12]),
                      _cell("准确率 91.2%", quote=QUOTE, ids=[14, 991]))
    second = _response(_cell(status="not_mentioned"), _cell("85%", quote="The baseline was 85%."))
    points = ["【作者】两篇报告的数值不同。", "【判断】当前材料中的条件可比性待核对。", "【建议】补齐同预算实验。"]
    fake = _MatrixCaller({
        FIRST: [{"text": first, "truncated": True}, "[]", f"<think>内部内容</think>\n```json\n{first}\n```"],
        SECOND: [second],
        "matrix-synthesis": ['["未完成的数组"', f"横向洞察如下\n{json.dumps(points)}\n比较完成。"],
    })
    with closing(matrix.open_papers_db(library)) as conn:
        result = matrix.build_matrix(conn, [FIRST, SECOND], DIMENSIONS, caller=fake)
    requests = fake.callers[FIRST].requests
    assert [request[3]["temperature"] for request in requests] == [0, 0.2, 0.2]
    assert "[chunk:14 | §4.1 Results]" in requests[0][2]
    assert "模型输出被截断" in requests[1][2]
    assert "JSON 键须与维度完全一致" in requests[2][2]
    requests = fake.callers["matrix-synthesis"].requests
    assert [request[3]["temperature"] for request in requests] == [0, 0.2]
    assert "Expecting ',' delimiter" in requests[1][2]
    first, second = result["papers"]
    assert first["authors"] == ["First", "Second"] and first["venue"] == "ExampleConf"
    assert first["url"] == "https://example.org/p" and first["coverage"]["truncated"] is True
    assert first["cells"]["metrics_results"]["chunk_ids"] == [14]
    assert first["source_chunks"]["14"]["text"] == QUOTE
    assert second["reading_depth"] == "abstract_only"
    assert result["stats"] == {
        "papers": 2, "dimensions": 2, "cells": 4, "verified_cells": 3,
        "unverified_cells": 0, "not_mentioned_cells": 1, "preview_cells": 0,
    }
    assert result["synthesis"] == points and result["synthesis_status"] == "ok"


def test_parallel_extract_preserves_input_order(library):
    paper_ids = [FIRST, METADATA, SECOND]
    active = Barrier(len(paper_ids), timeout=5)
    completed = []
    finished = {paper_id: Event() for paper_id in paper_ids}
    previous = dict(zip(paper_ids[:-1], paper_ids[1:]))
    response = _response(_cell(status="not_mentioned"), _cell(status="not_mentioned"))

    class OutOfOrderCaller:
        def call(self, name, system, user, **kwargs):
            paper_id = _request_paper_id(user)
            active.wait()
            if paper_id in previous:
                assert finished[previous[paper_id]].wait(timeout=5)
            completed.append(paper_id)
            finished[paper_id].set()
            return {"text": response}

    with closing(matrix.open_papers_db(library)) as conn:
        result = matrix.build_matrix(conn, paper_ids, DIMENSIONS, caller=OutOfOrderCaller(), synthesis=False)
    assert completed == paper_ids[::-1]
    assert result["paper_ids"] == [paper["paper_id"] for paper in result["papers"]] == paper_ids


def test_matrix_progress_cancellation_between_extractions_and_before_synthesis(library, monkeypatch):
    cancelled = Event()
    events = []

    def report(update):
        events.append(update)
        if update["completed"] == 1:
            cancelled.set()

    with closing(matrix.open_papers_db(library)) as conn:
        with pytest.raises(matrix.MatrixCancelledError):
            matrix.build_matrix(conn, [FIRST, SECOND], use_llm=False, on_progress=report, cancel_event=cancelled)
    assert [(row["phase"], row["completed"], row["total"]) for row in events] == [
        ("extracting", 0, 2), ("extracting", 1, 2),
    ]
    assert all(row["current_paper_id"] == FIRST and row["current_title"] for row in events)

    response = _response(_cell(status="not_mentioned"), _cell(status="not_mentioned"))
    fake = _MatrixCaller({FIRST: [response], SECOND: [response]})
    cancelled.clear()
    events.clear()

    def report_synthesis(update):
        events.append(update)
        if update["phase"] == "synthesizing":
            cancelled.set()

    def unexpected_synthesis(*args):
        pytest.fail("收到取消后不得启动横向综合")

    monkeypatch.setattr(matrix, "_synthesize", unexpected_synthesis)
    with closing(matrix.open_papers_db(library)) as conn:
        with pytest.raises(matrix.MatrixCancelledError):
            matrix.build_matrix(conn, [FIRST, SECOND], DIMENSIONS, caller=fake,
                                on_progress=report_synthesis, cancel_event=cancelled)
    assert len(events) == 5
    assert [event["completed"] for event in events] == sorted(event["completed"] for event in events)
    assert events[-1] == dict(phase="synthesizing", completed=2, total=2, current_paper_id="", current_title="")


def test_cancelled_matrix_extraction_does_not_retry_invalid_model_output():
    cancelled = Event()

    class Caller(FakeCaller):
        def call(self, *args, **kwargs):
            response = super().call(*args, **kwargs)
            cancelled.set()
            return response

    caller = Caller(["{}"])
    with pytest.raises(matrix.MatrixCancelledError):
        matrix._extract(caller, {"paper_id": FIRST, "title": "测试"}, DIMENSIONS, QUOTE, {}, QUOTE, cancelled)
    assert len(caller.requests) == 1


@pytest.mark.parametrize(("results", "message", "calls"), [
    (["{}", "[]", "malformed"], "连续三次", 3),
    ([BudgetExceeded("budget")], "超过预算", 1),
    ([ConnectionError("internal details")], "ConnectionError", 1),
])
def test_model_failure_does_not_create_a_matrix(library, results, message, calls):
    """三次格式尝试或明确的调用错误均导致抽取失败。"""
    valid = _response(_cell(status="not_mentioned"), _cell(status="not_mentioned"))
    fake = _MatrixCaller({FIRST: results, SECOND: [valid]})
    with closing(matrix.open_papers_db(library)) as conn:
        with pytest.raises(matrix.MatrixModelError, match=rf"{FIRST}.*{message}"):
            matrix.build_matrix(conn, [FIRST, SECOND], DIMENSIONS, caller=fake)
    assert len(fake.callers[FIRST].requests) == calls


def test_shared_model_object_retries_invalid_output():
    fake = FakeCaller(['{"result": true}\n}', '核对结果如下。\n{"result": true}\n核对完成。'])
    assert evidence.model_object(fake, "evidence-test", "核对原文", {}, 1200) == {"result": True}
    first, second = fake.requests
    assert first[3]["temperature"] == 0 and second[3]["temperature"] == 0.2
    assert "Extra data" in second[2]


@pytest.mark.parametrize("response", ["[{}]", "以下是结果。\n[{}"])
def test_shared_model_object_rejects_non_objects(response):
    fake = FakeCaller(["{} }", response])
    with pytest.raises(ValueError):
        evidence.model_object(fake, "evidence-test", "核对原文", {}, 1200)
    assert len(fake.requests) == 2


def test_shared_model_object_keeps_unavailable_type():
    infra = ConnectionError("provider offline")
    infra.infra_error = True
    for error in (BudgetExceeded("budget"), infra):
        fake = FakeCaller([error])
        with pytest.raises(evidence.ModelUnavailable):
            evidence.model_object(fake, "evidence-test", "核对原文", {}, 1200)
        assert len(fake.requests) == 1


def test_preview_custom_dimensions_and_honest_depth(library):
    """离线预览只显示有出处的选段，覆盖中文和英文自定义维度。"""
    result = _preview(library, dimensions=["method", "Results", "部署成本"])
    assert result["mode"] == "extractive_preview" and result["model"] == ""
    assert [paper["reading_depth"] for paper in result["papers"]] == [
        "body", "abstract_only", "metadata_only",
    ]
    cells = result["papers"][0]["cells"]
    assert cells["Results"]["quote"] == QUOTE and cells["Results"]["status"] == "preview"
    assert cells["部署成本"]["status"] == "preview_unavailable"
    assert result["papers"][2]["cells"]["method"]["summary"] == "预览未定位到相关章节"
    with pytest.raises(ValueError, match="不能重复"):
        _preview(library, dimensions=["method", " method "])


def test_history_preserves_summary_and_distinguishes_matrix_depth(library):
    with sqlite3.connect(":memory:") as state:
        preview = _preview(library, project_id="alpha")
        deep = dict(preview, matrix_id="deep", mode="llm", synthesis=["比较实验设置", "待验证的机制"], model="test-model")
        without_insights = dict(deep, matrix_id="without_insights", synthesis=[])
        legacy = dict(deep, matrix_id="legacy")
        legacy.pop("mode")
        broken = dict(preview, matrix_id="broken")
        null_insight = dict(deep, matrix_id="null_insight", synthesis=[None])
        mixed = dict(deep, matrix_id="mixed", synthesis=[None, "  ", "比较实验设置", 123, "待验证的机制"])
        surrogate = dict(deep, matrix_id="surrogate")
        invalid_utf8 = dict(deep, matrix_id="invalid_utf8")
        for result in (deep, without_insights, legacy, broken, null_insight, mixed, surrogate, invalid_utf8, preview):
            matrix.save_matrix(state, result)
        state.execute("UPDATE paper_matrices SET matrix_json='{' WHERE matrix_id='broken'")
        state.execute("UPDATE paper_matrices SET matrix_json=? WHERE matrix_id='surrogate'",
                      (json.dumps(dict(surrogate, mode="\ud800")),))
        state.execute("UPDATE paper_matrices SET matrix_json=CAST(X'FF' AS TEXT) WHERE matrix_id='invalid_utf8'")
        summaries = matrix.list_matrices(state, "alpha")
        assert [(row["matrix_id"], row["mode"], row["has_synthesis"], row["synthesis_count"]) for row in summaries] == [
            (preview["matrix_id"], "extractive_preview", False, 0),
            ("invalid_utf8", "", False, 0),
            ("surrogate", "", False, 0),
            ("mixed", "llm", True, 2),
            ("null_insight", "llm", False, 0),
            ("broken", "", False, 0),
            ("legacy", "llm", True, 2),
            ("without_insights", "llm", False, 0),
            ("deep", "llm", True, 2),
        ]
        assert {key: summaries[-1][key] for key in (
            "matrix_id", "project_id", "title", "paper_ids", "dimensions", "model", "created_at",
        )} == {key: deep[key] for key in (
            "matrix_id", "project_id", "title", "paper_ids", "dimensions", "model", "created_at",
        )}
        assert matrix.get_matrix(state, "mixed")["synthesis"] == deep["synthesis"]
        assert matrix.get_matrix(state, "legacy")["mode"] == "llm"
        for matrix_id in ("broken", "surrogate", "invalid_utf8"):
            with pytest.raises(sqlite3.DatabaseError, match="JSON 损坏"):
                matrix.get_matrix(state, matrix_id)


def test_legacy_matrix_defaults_on_load_and_direct_markdown_render(library):
    legacy = _preview(library)
    for key in ("mode", "synthesis", "synthesis_note"):
        legacy.pop(key)
    expected = matrix.render_markdown(legacy)
    assert "章节原文预览" in expected and "跨篇横向洞察" not in expected
    with closing(sqlite3.connect(":memory:")) as state:
        matrix.save_matrix(state, legacy)
        restored = matrix.get_matrix(state, legacy["matrix_id"])
        assert restored["mode"] == "extractive_preview" and restored["synthesis"] == []
        assert matrix.render_markdown(restored) == expected


def test_state_storage_exports_and_cli(library, tmp_path):
    """使用另一个连接读取持久化快照，核对三类导出和 CLI 参数。"""
    state_path = tmp_path / "assistant_state.db"
    first = _preview(library, project_id="alpha")
    second = _preview(library)
    with closing(connect_state(state_path)) as state:
        assert matrix.save_matrix(state, first) == first["matrix_id"]
        matrix.save_matrix(state, second)
    with closing(connect_state(state_path)) as state:
        assert state.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert matrix.get_matrix(state, first["matrix_id"]) == first
        assert [row["matrix_id"] for row in matrix.list_matrices(state, "alpha")] == [first["matrix_id"]]
        assert [row["matrix_id"] for row in matrix.list_matrices(state, limit=1)] == [second["matrix_id"]]
        with pytest.raises(LookupError):
            matrix.get_matrix(state, "missing")
        with pytest.raises(sqlite3.IntegrityError):
            matrix.save_matrix(state, first)
    markdown = matrix.render_markdown(first)
    assert r"\| \<tag\>" in markdown
    assert "[§4.1 Results #14]" in markdown
    assert "逐篇原文溯源" in markdown and QUOTE in markdown and "章节原文预览" in markdown
    latex = matrix.render_latex(first)
    assert all(tag in latex for tag in (r"\begin{table*}[t]", r"\toprule", r"\midrule", r"\bottomrule"))
    assert r"A\textbackslash{}B \%\_\&\#\$\{\}\textasciitilde{}\textasciicircum{}" in latex
    rows = list(csv.DictReader(io.StringIO(matrix.render_csv(first))))
    assert list(rows[0])[:8] == [
        "paper_id", "title", "year", "reading_depth", "problem", "problem_evidence", "core_idea", "core_idea_evidence",
    ]
    assert rows[0]["paper_id"] == FIRST and rows[0]["metrics_results"] == QUOTE
    assert "§4.1 Results #14" in rows[0]["metrics_results_evidence"]
    output = tmp_path / "matrix.json"
    assert matrix.main([
        "--paper-ids", f"{FIRST},{SECOND}", "--papers-db", str(library), "--state-db", str(state_path),
        "--format", "json", "--out", str(output), "--no-llm",
    ]) == 0
    assert json.loads(output.read_text())["paper_ids"] == [FIRST, SECOND]
