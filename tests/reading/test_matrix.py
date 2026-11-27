"""使用临时 SQLite 和脚本化模型核对抽取、溯源与导出。"""
import csv
import io
import json
import sqlite3
from contextlib import closing

import pytest

from db import connect
from mcp_server.state import connect_state
from reading import matrix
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
    hallucinated = matrix.verify_cell_evidence(_cell(quote=QUOTE, ids=[999]), chunks, "")
    assert hallucinated["chunk_ids"] == [] and hallucinated["evidence_verified"] is False
    abstract = matrix.verify_cell_evidence(_cell(quote=QUOTE, ids=[12]), chunks, QUOTE)
    assert abstract["section"] == "Abstract" and abstract["chunk_ids"] == []
    assert abstract["evidence_verified"] is True
    missing = matrix.verify_cell_evidence(
        _cell(summary="原文未提及更多数据", quote=QUOTE, ids=[14]), chunks, "",
    )
    assert missing["status"] == "not_mentioned" and missing["evidence_verified"] is True
    assert not missing["chunk_ids"] and not missing["quote"]


def test_model_json_retries_and_synthesis(library):
    """重试截断和结构错误，并用跨篇摘录完成带类别的洞察。"""
    first = _response(_cell(quote="The architecture uses a sparse encoder.", ids=[12]),
                      _cell("准确率 91.2%", quote=QUOTE, ids=[14, 991]))
    second = _response(_cell(status="not_mentioned"), _cell("85%", quote="The baseline was 85%."))
    points = ["【作者】两篇报告的数值不同。", "【判断】当前材料中的条件可比性待核对。", "【建议】补齐同预算实验。"]
    fake = FakeCaller([{"text": first, "truncated": True}, "[]",
                       f"<think>内部内容</think>\n```json\n{first}\n```",
                       second, json.dumps(points)])
    with closing(matrix.open_papers_db(library)) as conn:
        result = matrix.build_matrix(conn, [FIRST, SECOND], DIMENSIONS, caller=fake)
    assert [request[0] for request in fake.requests] == ["matrix-extract"] * 4 + ["matrix-synthesis"]
    assert "[chunk:14 | §4.1 Results]" in fake.requests[0][2]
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


@pytest.mark.parametrize(("results", "message", "calls"), [
    (["{}", "[]", "malformed"], "连续三次", 3),
    ([BudgetExceeded("budget")], "超过预算", 1),
    ([ConnectionError("internal details")], "ConnectionError", 1),
])
def test_model_failure_does_not_create_a_matrix(library, results, message, calls):
    """三次格式尝试或明确的调用错误均导致抽取失败。"""
    fake = FakeCaller(results)
    with closing(matrix.open_papers_db(library)) as conn:
        with pytest.raises(matrix.MatrixModelError, match=message):
            matrix.build_matrix(conn, [FIRST, SECOND], DIMENSIONS, caller=fake)
    assert len(fake.requests) == calls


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
