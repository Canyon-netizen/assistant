"""LaTeX / BibTeX 解析、论文匹配、数字预检和模型原文核验的离线闭环。"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event

import pytest

from db import connect
from mcp_server.state import connect_state
from reading import latex_citation_audit as audit
from reading.llm import BudgetExceeded, Caller
from tests.reading.fakes import StreamClient


PID = "2611.26516v2"
QUOTE = "On GraphBench, the encoder reached 91.5% accuracy on the held-out test split."
OTHER_QUOTE = "This other paper used a different task and scored 76.2%."
APPENDIX_QUOTE = "The auxiliary material describes three auxiliary configurations."
TEX = r"""
\documentclass{article}
\begin{document}
\section{Evaluation}
% \cite{nope}
On GraphBench, the encoder reached
91.5\% accuracy on the held-out test split \citep[see][p. 4]{real}.
On GraphBench, the encoder reached 99.1\% accuracy on that split \citet{real}.
The authors measured wall-clock latency \autocite{real}.
\subsection[Other]{Other {Findings}}
The protocol is also discussed in \parencite{suspicious, invented, missing}.
\end{document}
"""
BIB = r"""
@string{short = "GraphBench"}
@article{real,
  title = {{Graph} {Encoders} for {Robust} Prediction},
  author = {Garc{\'i}a, Ana and {de la Cruz}, Javier},
  year = 2026,
  eprint = {2611.26516},
  journal = short # " Proceedings"
}
@inproceedings(suspicious,
  title = "A Practical Benchmark for Long-Horizon Evaluation",
  author = "Brown, Zoe",
  year = {2024},
  doi = {https://doi.org/10.54321/benchmark_2026}
)
@misc{invented, title = {QZXWQQZZQQ}}
@comment{ignore me @misc{hidden, title={Ignored}}}
@misc{unused, title = {Not used}}
"""


@pytest.fixture
def library(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, sqlite3.Connection]]:
    """构造同文多块、错误论文块以及仅以摘要入库的可信区别。"""
    with closing(connect(str(tmp_path / "papers.db"))) as papers, closing(
        connect_state(tmp_path / "assistant_state.db")
    ) as state:
        with papers:
            papers.executemany("INSERT INTO papers(id,title,abstract,year,meta_json) VALUES (?,?,?,?,?)", [
                (PID, "Graph Encoders for Robust Prediction", "Graph abstract.", 2026, "{}"),
                ("benchmark", "A Practical Benchmark for Long-Horizon Evaluation", "Benchmark abstract.", 2026,
                 '{"doi":"10.54321/benchmark_2026","chunk_basis":"api"}'),
                ("another", "Analysis of Molecular Interaction", "", 2025, "{}"),
            ])
            papers.execute("INSERT INTO authors(id,name) VALUES (1,'Ana García'),(2,'Ming Xu')")
            papers.executemany("INSERT INTO paper_authors(paper_id,author_id,position) VALUES (?,?,0)",
                               [(PID, 1), ("benchmark", 2)])
            papers.executemany("INSERT INTO chunks(id,paper_id,seq,section,text) VALUES (?,?,?,?,?)", [
                *((i, PID, i, "Method", f"GraphBench uses split {i} for encoder accuracy testing.")
                  for i in range(1, 7)),
                (7, PID, 7, "Results", "General overview. " * 250 + QUOTE),
                (8, "benchmark", 0, "", "Benchmark abstract."),
                (9, "another", 0, "Results", OTHER_QUOTE),
                (10, PID, 8, "References", "Wall-clock latency measured 99.1% for unrelated work."),
                (11, PID, 10, "Appendix", APPENDIX_QUOTE),
            ])
        yield papers, state


def _model(tmp_path: Path, results: list[dict]) -> tuple[Caller, StreamClient]:
    fake = StreamClient([{"text": json.dumps(result, ensure_ascii=False)} for result in results])
    return Caller(fake, tmp_path / "assistant_state.db", "draft-test", budget_tokens=80_000), fake


def test_parsers_capture_positions_and_nested_fields() -> None:
    """注释、跨行、可选参数、重复引用、多键、小节和重音正确取值。"""
    entries = audit.parse_bibtex(BIB)
    assert list(entries) == ["real", "suspicious", "invented", "unused"]
    assert entries["real"]["title"] == "Graph Encoders for Robust Prediction"
    assert entries["real"]["authors"] == ["García, Ana", "de la Cruz, Javier"]
    assert entries["real"]["venue"] == "GraphBench Proceedings"
    assert entries["suspicious"]["entry_type"] == "inproceedings"
    occurrences = audit.parse_tex_citations(TEX)
    assert [item["cite_key"] for item in occurrences] == ["real", "real", "real", "suspicious", "invented", "missing"]
    assert occurrences[0]["line"] == 7 and occurrences[0]["section"] == "Evaluation"
    assert occurrences[0]["sentence"].startswith("On GraphBench, the encoder reached 91.5")
    assert occurrences[0]["extracted_numbers"] == [r"91.5\%"]
    assert occurrences[3]["section"] == "Other Findings"
    assert not occurrences[2]["has_numbers"]
    extra = audit.parse_tex_citations(
        r"\section*{A \textbf{Section}}" + "\n"
        + r"\verb|\cite{example}| Gain 30\%. \citealp{real2026} \\%\cite{comment}" + "\n"
        + r"A later \citeyear{year} says 1,234 items \citealt[with {nested [a]}]{nested}.",
    )
    assert [item["cite_key"] for item in extra] == ["real2026", "year", "nested"]
    assert extra[0]["section"] == "A Section" and extra[0]["extracted_numbers"] == [r"30\%"]
    assert extra[1]["extracted_numbers"] == ["1,234"]


def test_document_body_excludes_preamble_literal_and_comments() -> None:
    """正文边界及 LaTeX 字面环境不会误报引用宏。"""
    tex = r"""
\newcommand{\example}{\cite{preamble}}
\begin{document}
% \begin{verbatim}
The method reached 92\% \textcite{real}.
\begin{verbatim}
Literal \cite{code}.
\end{verbatim}
The final \citeauthor{last} described another setting.
\end{document}
\cite{after}
"""
    result = audit.parse_tex_citations(tex)
    assert [(item["cite_key"], item["line"]) for item in result] == [("real", 5), ("last", 9)]
    assert result[0]["extracted_numbers"] == [r"92\%"]


def test_end_to_end_six_cases_and_history(library: tuple, tmp_path: Path) -> None:
    """检查三种声明判定、元数据偏差、查无此文、缺失条目与历史。"""
    papers, state = library
    responses = {
        (r"91.5\%",): dict(verdict="supported", reason="原文给出 91.5% 的准确率。", chunk_id=7, quote=QUOTE),
        (r"99.1\%",): dict(verdict="contradicted", reason="请将 99.1% 核对为原文的 91.5%。", chunk_id=7, quote=QUOTE),
        (): dict(verdict="unsupported", reason="未检出延迟。", chunk_id=None, quote=""),
    }
    started = Barrier(3)
    last_completed = Event()
    requests = {}

    class ClaimsClient:
        model = "fake-model"

        def chat_full(self, system, user, **kwargs):
            payload = json.loads(user)
            numbers = tuple(payload["numbers"])
            requests[numbers] = payload
            started.wait(timeout=5)
            if numbers:
                assert last_completed.wait(timeout=5)
            else:
                last_completed.set()
            return {"text": json.dumps(responses[numbers])}

    caller = Caller(ClaimsClient(), tmp_path / "assistant_state.db", "draft-test", budget_tokens=80_000)
    report = audit.build_audit(papers, state, TEX, BIB, caller=caller)
    assert [item["bib_status"] for item in report["references"]] == [
        "verified", "suspicious", "not_found", "missing_bib_entry",
    ]
    assert [item["claim_verdict"] for item in report["citations"]] == [
        "supported", "contradicted", "unsupported", "not_checked", "not_checked", "not_checked",
    ]
    assert report["references"][0]["match_method"] == "arxiv"
    assert report["references"][1]["match_method"] == "doi"
    assert "bib=2024 vs db=2026" in report["references"][1]["metadata_issues"][0]
    assert "姓氏无重叠" in report["references"][1]["metadata_issues"][1]
    assert "无正文" in report["citations"][3]["reason"]
    assert report["uncited_bib_keys"] == ["unused"]
    evidence = report["citations"][0]
    assert evidence["chunk_id"] == 7 and evidence["chunk_section"] == "Results" and evidence["quote_verified"]
    assert evidence["section"] == "Evaluation"
    assert len(evidence["retrieved_chunk_ids"]) == 5 and evidence["retrieved_chunk_ids"][0] == 7
    assert 10 not in evidence["retrieved_chunk_ids"]
    assert QUOTE in requests[(r"91.5\%",)]["chunks"][0]["text"]
    assert audit.save_audit(state, report) == report["audit_id"]
    assert audit.get_audit(state, report["audit_id"]) == report
    assert audit.list_audits(state)[0]["summary"]["citations"] == 6
    report_md = audit.render_markdown(report)
    assert "**冲突**" in report_md and "**缺 Bib 条目**" in report_md and QUOTE in report_md


@pytest.mark.parametrize(("chunk_id", "quote", "verified"), [
    (7, "On GraphBench the encoder reached 99.1% accuracy.", False),
    (9, OTHER_QUOTE, False),
    (11, APPENDIX_QUOTE, False),
    (9, QUOTE, True),
    (7, QUOTE, True),
])
def test_fabricated_or_insufficient_evidence_is_not_checked(
    library: tuple, tmp_path: Path, chunk_id: int, quote: str, verified: bool,
) -> None:
    """错误块、伪造摘录和缺少草稿数字的真实摘录都不能背书。"""
    papers, state = library
    caller, _ = _model(tmp_path, [dict(verdict="supported", reason="原文相符。", chunk_id=chunk_id, quote=quote)])
    tex = r"The encoder reached 99.1\% accuracy on GraphBench \cite{real}."
    item = audit.build_audit(papers, state, tex, BIB, caller=caller)["citations"][0]
    assert item["claim_verdict"] == "not_checked"
    assert item["quote_verified"] is verified
    assert item["quote"] == (QUOTE if verified else "")
    assert item["chunk_excerpt"] and "99.1%" not in item["chunk_excerpt"]
    assert 11 not in item["retrieved_chunk_ids"]


@pytest.mark.parametrize(("location", "verified", "section"), [
    ("abstract", True, "Abstract"),
    ("body", True, "Results"),
    ("other_paper", False, "Results"),
    ("abstract_only", False, ""),
])
def test_quote_falls_back_to_its_papers_abstract_when_body_is_available(
    library: tuple, tmp_path: Path, location: str, verified: bool, section: str,
) -> None:
    papers, state = library
    quote = "The encoder delivered 5.04× inference throughput over the baseline."
    with papers:
        paper_id = "another" if location == "other_paper" else PID
        papers.execute("UPDATE papers SET abstract=? WHERE id=?", (quote, paper_id))
        if location == "body":
            papers.execute("UPDATE chunks SET text=? WHERE id=7", (QUOTE + " " + quote,))
        if location == "abstract_only":
            papers.execute("DELETE FROM chunks WHERE paper_id=?", (PID,))
    caller, fake = _model(tmp_path, [dict(
        verdict="supported", chunk_id=7, quote=quote.replace("×", r"$\times$"),
    )])
    tex = r"The encoder delivered 5.04$\times$ inference throughput \cite{real}."
    report = audit.build_audit(papers, state, tex, BIB, caller=caller)
    item = report["citations"][0]
    assert item["claim_verdict"] == ("supported" if verified else "not_checked")
    assert item["quote_verified"] is verified
    assert item["quote"] == (quote if verified else "")
    assert item["chunk_section"] == section
    assert item["chunk_id"] == (7 if section == "Results" else None)
    if location == "abstract":
        assert item["chunk_excerpt"] == quote
        assert f"{PID} · Abstract · {quote}" in audit.render_markdown(report)
    if location == "abstract_only":
        assert not fake.requests and not item["retrieved_chunk_ids"]


@pytest.mark.parametrize(("verdict", "chunk_id", "claim", "reason_suffix"), [
    ("supported", "811", r"Fast-JEPA reaches 96.50\% at 10.88 ms", ""),
    ("contradicted", "#811", r"Fast-JEPA reaches 72.40\% at 45.20 ms", ""),
    ("unsupported", "7", "Fast-JEPA reports a different task", ""),
    ("unsupported", None, "Fast-JEPA reports a different task", ""),
    ("unsupported", "7", "Fast-JEPA reports a different task", "共做了 777 次额外试验。"),
])
def test_pdf_quote_and_reason_are_grounded_in_the_retrieved_chunk(
    library: tuple, tmp_path: Path, verdict: str, chunk_id: str | None, claim: str, reason_suffix: str,
) -> None:
    papers, state = library
    section = "5.1. Main Results on Four Tasks"
    raw = "It reaches the high-\nest complete-\nplanning score of 96.50% at 10.88 ms, improv- ing success."
    quote = "It reaches the highest complete-planning score of 96.50% at 10.88 ms, improving success."
    with papers:
        papers.execute(
            "INSERT INTO chunks(id,paper_id,seq,section,text) VALUES (?,?,?,?,?)",
            (811, PID, 9, section, raw + " Table 3 aggregates 2048 trials."),
        )
    reason = "原文在 Section 5.1 的块 #811 报告这项结果，Table 3 汇总了 2048 次试验。"
    caller, _ = _model(tmp_path, [dict(verdict=verdict, chunk_id=chunk_id, quote=quote, reason=reason + reason_suffix)])
    item = audit.build_audit(papers, state, claim + r" \cite{real}.", BIB, caller=caller)["citations"][0]
    assert item["claim_verdict"] == verdict
    assert item["chunk_id"] == 811 and item["chunk_section"] == section
    assert item["quote_verified"] and item["quote"] == quote
    if reason_suffix:
        assert item["reason"].startswith("本次召回的选段未提及该说法")
    else:
        assert item["reason"] == reason


@pytest.mark.parametrize("error", [BudgetExceeded("budget"), ConnectionError("offline")])
def test_audit_stops_new_batches_after_model_becomes_unavailable(library: tuple, error: Exception) -> None:
    papers, state = library
    started = Barrier(4)
    requests = []
    if isinstance(error, ConnectionError):
        error.infra_error = True

    class FailingCaller:
        def call(self, name, system, user, **kwargs):
            number, = json.loads(user)["numbers"]
            requests.append(number)
            started.wait(timeout=5)
            if number == "31":
                raise error
            return {"text": json.dumps(dict(verdict="unsupported", chunk_id=None, quote=""))}

    tex = "\n".join(rf"Trial {number} \cite{{real}}." for number in range(31, 37))
    report = audit.build_audit(papers, state, tex, BIB, caller=FailingCaller())
    assert sorted(requests) == ["31", "32", "33", "34"]
    assert [item["claim_verdict"] for item in report["citations"]] == [
        "not_checked", "unsupported", "unsupported", "unsupported", "not_checked", "not_checked",
    ]
    assert "后续引用仅做确定性预检" in report["verification_scope"]["model_note"]
    assert all("确定性预检" in item["reason"] for item in report["citations"][-2:])


def test_numeric_precheck_and_title_thresholds(library: tuple) -> None:
    """离线数字命中和命不中均保持未核查，标题弱匹配仅列为可疑。"""
    papers, state = library
    report = audit.build_audit(papers, state, TEX, BIB, use_llm=False)
    assert report["citations"][0]["numeric_precheck"]["status"] == "numbers_present"
    assert report["citations"][1]["numeric_precheck"] == {
        "status": "needs_manual_check", "missing_numbers": [r"99.1\%"],
    }
    assert all(item["claim_verdict"] == "not_checked" for item in report["citations"])
    titles = audit.build_audit(
        papers, state, r"Claim \cite{exact, mixed, incomplete}.",
        """@misc{exact,title={Graph Encoders: for Robust Prediction}}
        @misc{mixed,title={Graph Encoders for Predictive Mappings}}
        @misc{incomplete,year={2020}}""", use_llm=False,
    )
    exact, mixed, incomplete = titles["references"]
    assert exact["bib_status"] == "verified" and exact["match_method"] == "title"
    assert mixed["bib_status"] == "suspicious" and 0.50 <= mixed["title_similarity"] < 0.80
    assert incomplete["bib_status"] == "cannot_verify"
    assert audit.build_audit(None, state, TEX, BIB, use_llm=False)["references"][0]["bib_status"] == "cannot_verify"


def test_file_bib_discovery(tmp_path: Path) -> None:
    """同时发现经典 bibliography 和 biblatex 声明，记录缺失文件。"""
    draft = tmp_path / "main.tex"
    draft.write_text(r"\bibliography{one,two,missing}" + "\n" + r"\addbibresource[location=local]{other.bib}")
    for name in ("one", "two", "other"):
        (tmp_path / (name + ".bib")).write_text(f"@misc{{{name},title={{Reference}}}}")
    _, bib, inputs = audit.load_draft(tex_path=draft)
    assert list(audit.parse_bibtex(bib)) == ["one", "two", "other"]
    assert inputs["bib"] == ["one.bib", "two.bib", "other.bib"]
    assert "missing" in inputs["gaps"][0]
