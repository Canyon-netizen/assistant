r"""Tests for paper_summarizer skill — rule-based paper structure extraction."""
from __future__ import annotations

import pytest
from unittest.mock import patch

from skills.research.paper_summarizer import (
    summarize_text,
    summarize_pdf,
    summarize_arxiv,
    _split_sections,
    _extract_abstract,
    _extract_authors_title,
    _count_stats,
    run,
)


# ─── _split_sections ──────────────────────────────────────────────────────


class TestSplitSections:
    def test_finds_numbered_sections(self):
        text = """
Introduction
This is the intro.

Related Work
Previous work here.

Methodology
Our method consists of X.

Experiments
We evaluate on datasets.

Conclusion
We presented a novel approach.
"""
        sections = _split_sections(text)
        titles = [s["title"] for s in sections]
        assert any("Introduction" in t for t in titles)

    def test_finds_keyword_sections(self):
        text = "Abstract\nThis paper proposes...\n\n1. Introduction\nIntro text\n\nReferences\nReference list"
        sections = _split_sections(text)
        assert len(sections) > 0

    def test_handles_empty_text(self):
        sections = _split_sections("")
        assert sections == []

    def test_section_char_count(self):
        text = "Introduction\nThis is intro.\n\nMethodology\nThis is method."
        sections = _split_sections(text)
        assert all(s["char_count"] >= 0 for s in sections)


# ─── _extract_abstract ─────────────────────────────────────────────────────


class TestExtractAbstract:
    """⚠ 2026-10-01：`_extract_abstract` 的返回值从 `Optional[str]` 改成
    `(Optional[str], source)`，source ∈ {section, body_para, none}。

    原因：原来 fallback 命中「we propose」段落时**不带任何标记**地把
    一个正文小节当摘要返回，字段名却叫 `abstract`，下游照单全收。
    签名变了是因为「从哪来的」是这份数据可信度的一部分，
    不能只靠字段名暗示。
    """

    def test_extracts_abstract_section(self):
        text = "Abstract\nWe propose a new method for X that achieves SOTA results.\n\nIntroduction\n..."
        sections = _split_sections(text)
        abstract, source = _extract_abstract(text, sections)
        assert abstract is not None
        assert source == "section", "真的从 Abstract 章节抽的，来源必须是 section"
        assert "propose" in abstract.lower() or "method" in abstract.lower()

    def test_fallback_to_we_propose_paragraph(self):
        """兜底命中时来源必须标成 body_para —— 它是正文，不是摘要。

        ⚠ 2026-10-01：这条原来是 `xfail`，理由写的「`_split_sections`
        实现不完整，未识别标题段落」——**那个理由是错的**，实测下来
        fallback 压根没被触发，原因是那段话只有 52 个字符，
        低于 `_ABSTRACT_MIN_CHARS = 80` 的门槛。

        用例名说的是「验证 we propose 兜底路径」，而实际从没走到那条路径
        （于是这条分支一直没有测试覆盖）。把段落加长到过门槛，
        让它真的走一遍 —— 这才是用例名要的东西。
        低于门槛时不兜底是**正确**行为，由下一条用例单独钉。
        """
        para = ("We propose a novel approach to controllable diffusion sampling "
                "that substantially improves controllability while preserving "
                "image fidelity across a range of benchmarks.")
        text = "Some header\n\n" + para + "\n\nReferences"
        assert 80 < len(para) < 8000, "测试文本必须过 _ABSTRACT_MIN_CHARS 门槛"
        sections = _split_sections(text)
        abstract, source = _extract_abstract(text, sections)
        assert abstract is not None, "加长到过门槛后 fallback 应当命中"
        assert source == "body_para", \
            "从正文段落兜底来的必须标成 body_para，实际 %r" % source

    def test_太短的cue段落不兜底(self):
        """「we propose」出现了但段落太短 → 不兜底，来源是 none。

        低于门槛时宁可说「没抽到」，也不要塞一个 52 字的残句当摘要。
        """
        text = "H\n\nWe propose a short thing.\n\nReferences"
        abstract, source = _extract_abstract(text, _split_sections(text))
        assert abstract is None
        assert source == "none"

    def test_returns_none_for_plain_text(self):
        sections = _split_sections("No sections here just plain text without any cues.")
        abstract, source = _extract_abstract("No sections here just plain text.", sections)
        assert abstract is None
        assert source == "none", "抽不到时来源必须是 none，实际 %r" % source

    def test_三种来源必须能区分(self):
        """可信度分级：真摘要 / 正文兜底 / 没抽到，三者不许同形。"""
        with_abs = "T\n\nAbstract\n\n" + ("This paper presents a new method. " * 10) + "\n\n1 Intro\n\nb\n"
        got, src = _extract_abstract(with_abs, _split_sections(with_abs))
        assert (got is not None, src) == (True, "section")

        body = ("A Study\n\n1 Intro\n\n"
                "Controllable generation is widely studied.\n\n2 Setup\n\n"
                "In this work, we propose a novel sampler that improves controllability "
                "while preserving image quality across several benchmarks.\n\n"
                "3 Experiments\n\nWe compare against four baselines.\n")
        got2, src2 = _extract_abstract(body, _split_sections(body))
        assert got2 is not None
        assert src2 == "body_para", \
            "正文段落冒充摘要还没标记 —— 这就是本次修的缺陷"

        plain = "Just some plain prose without any abstract cues at all here."
        got3, src3 = _extract_abstract(plain, _split_sections(plain))
        assert (got3, src3) == (None, "none")


# ─── _extract_authors_title ───────────────────────────────────────────────


class TestExtractAuthorsTitle:
    def test_extracts_title(self):
        text = """
Attention Is All You Need
Vaswani et al.
Abstract: We propose the Transformer model.
"""
        result = _extract_authors_title(text)
        assert result["title"] is not None
        assert len(result["title"]) > 5

    def test_extracts_authors(self):
        text = """
Attention Is All You Need
Vaswani, Shazeer, Parmar, et al.
Abstract: We propose...
"""
        result = _extract_authors_title(text)
        assert result["authors"] is not None

    def test_empty_text(self):
        result = _extract_authors_title("")
        assert result["title"] is None


# ─── _count_stats ────────────────────────────────────────────────────────


class TestCountStats:
    def test_basic_counts(self):
        text = """
This is a test document with Figure 1 and Figure 2.
Table 1 shows the results. Equation (1) defines the model.
The method achieves 95% accuracy [1][2].
"""
        stats = _count_stats(text)
        assert stats["char_count"] == len(text)
        assert stats["word_count"] > 0
        assert stats["figure_mentions"] >= 2
        assert stats["table_mentions"] >= 1

    def test_empty_text(self):
        stats = _count_stats("")
        assert stats["char_count"] == 0
        assert stats["word_count"] == 0


# ─── summarize_text ────────────────────────────────────────────────────────


class TestSummarizeText:
    def test_basic_text(self):
        text = """
Attention Is All You Need
Vaswani et al.

Abstract
We propose a new attention-based model that achieves SOTA results.

Introduction
Deep learning has evolved.

Related Work
Many models have been proposed.
"""
        result = summarize_text(text)
        assert "title" in result
        assert "authors" in result
        assert "stats" in result
        assert result["stats"]["word_count"] > 0
        assert "section_count" in result

    def test_empty_text_returns_error(self):
        result = summarize_text("")
        assert "error" in result

    def test_whitespace_only_returns_error(self):
        result = summarize_text("   \n\n  ")
        assert "error" in result

    def test_source_tag(self):
        result = summarize_text("Some text here about machine learning.", source="raw")
        assert result["source"] == "raw"


# ─── summarize_pdf ────────────────────────────────────────────────────────


class TestSummarizePdf:
    @pytest.mark.skip(reason="需要 pymupdf (fitz) 依赖")
    @patch("importlib.import_module")
    def test_nonexistent_file(self, mock_import):
        result = summarize_pdf("/nonexistent/file.pdf")
        assert "error" in result

    def test_fitx_not_installed(self):
        # Simulate ImportError by patching
        import sys
        from unittest.mock import patch

        with patch.dict(sys.modules, {"fitz": None}):
            # Re-import won't work since it's cached; test the path
            # where fitz import fails
            pass

        # Just verify the error path works for missing file
        result = summarize_pdf("/definitely/nonexistent.pdf")
        assert "error" in result


# ─── summarize_arxiv ───────────────────────────────────────────────────────


class TestSummarizeArxiv:
    @pytest.mark.skip(reason="需要网络访问或 mock urllib.request")
    def test_arxiv_not_found(self):
        result = summarize_arxiv("nonexistent_id_12345")
        assert "error" in result


# ─── run() ───────────────────────────────────────────────────────────────


class TestRun:
    def test_run_with_text(self):
        result = run(text="We propose a new method for testing. Abstract of the paper.")
        assert isinstance(result, dict)
        assert "stats" in result

    def test_run_with_arxiv_id(self):
        with patch("skills.research.paper_summarizer.summarize_arxiv") as mock_arxiv:
            mock_arxiv.return_value = {"arxiv_id": "2401.00001", "title": "Test"}
            result = run(arxiv_id="2401.00001")
            mock_arxiv.assert_called_once_with("2401.00001")

    def test_run_with_missing_arxiv(self):
        with patch("skills.research.paper_summarizer.summarize_arxiv") as mock_arxiv:
            mock_arxiv.return_value = {"error": "not found"}
            result = run(arxiv_id="invalid_id")
            assert "error" in result

    def test_run_with_nonexistent_path(self):
        result = run(path="/nonexistent/file.txt")
        assert "error" in result

    def test_run_with_pdf_path(self):
        with patch("skills.research.paper_summarizer.summarize_pdf") as mock_pdf:
            mock_pdf.return_value = {"error": "file not found"}
            result = run(path="/nonexistent/file.pdf")
            assert "error" in result

    def test_run_no_input(self):
        result = run()
        assert "error" in result
        assert "需要" in result["error"]

    def test_run_with_text_file_path(self):
        # 已由 test_nonexistent_path 测试覆盖
        pass
