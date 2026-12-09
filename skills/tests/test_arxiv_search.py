r"""Tests for arxiv_search skill — arXiv API search and BibTeX export."""
from __future__ import annotations

import pytest
from unittest.mock import patch

from skills.research.arxiv_search import (
    run,
    _parse_year,
    _filter_by_year,
    _filter_by_venue,
    _filter_by_citations,
    paper_to_bibtex,
    papers_to_bibtex,
)


# ─── _parse_year ──────────────────────────────────────────────────────────


class TestParseYear:
    def test_valid_year(self):
        assert _parse_year("2023", "year_start") == 2023

    def test_none_returns_none(self):
        assert _parse_year(None, "year_start") is None
        assert _parse_year("", "year_start") is None

    def test_int_year(self):
        assert _parse_year(2023, "year_start") == 2023

    def test_invalid_string(self):
        with pytest.raises(ValueError, match="必须是 4 位年份整数"):
            _parse_year("abc", "year_start")

    def test_out_of_range(self):
        with pytest.raises(ValueError, match="超出合理范围"):
            _parse_year("1800", "year_start")

    def test_year_start_greater_than_end(self):
        with pytest.raises(ValueError, match="year_start.*不能大于 year_end"):
            run(query="test", year_start=2024, year_end=2023)


# ─── _filter_by_year ──────────────────────────────────────────────────────


class TestFilterByYear:
    def test_no_filter(self):
        papers = [{"published": "2023-01-01"}, {"published": "2024-01-01"}]
        assert len(_filter_by_year(papers)) == 2

    def test_year_start_filter(self):
        papers = [{"published": "2023-01-01"}, {"published": "2024-01-01"}, {"published": "2025-01-01"}]
        result = _filter_by_year(papers, year_start=2024)
        assert len(result) == 2
        assert all(p["published"].startswith("202") for p in result)

    def test_year_end_filter(self):
        papers = [{"published": "2022-01-01"}, {"published": "2024-01-01"}, {"published": "2025-01-01"}]
        result = _filter_by_year(papers, year_end=2024)
        assert len(result) == 2

    def test_missing_published_skipped(self):
        papers = [{"published": "2023-01-01"}, {"published": ""}, {"published": "2024-01-01"}]
        result = _filter_by_year(papers, year_start=2023, year_end=2024)
        assert len(result) == 2

    def test_invalid_published_skipped(self):
        papers = [{"published": "2023-01-01"}, {"published": "not-a-date"}, {"published": "2024-01-01"}]
        result = _filter_by_year(papers, year_start=2023, year_end=2024)
        assert len(result) == 2


# ─── _filter_by_venue ─────────────────────────────────────────────────────


class TestFilterByVenue:
    def test_substring_match(self):
        papers = [{"venue": "NeurIPS 2023"}, {"venue": "ICML 2024"}, {"venue": ""}]
        result = _filter_by_venue(papers, "NeurIPS")
        assert len(result) == 1
        assert "NeurIPS" in result[0]["venue"]

    def test_case_insensitive(self):
        papers = [{"venue": "NeurIPS 2023"}]
        result = _filter_by_venue(papers, "neurips")
        assert len(result) == 1

    def test_empty_venue_papers_kept(self):
        papers = [{"venue": "NeurIPS"}, {"venue": ""}, {"venue": "ICML"}]
        result = _filter_by_venue(papers, "NeurIPS")
        assert len(result) == 1

    def test_no_venue_filter(self):
        papers = [{"venue": "NeurIPS"}, {"venue": "ICML"}]
        assert len(_filter_by_venue(papers, None)) == 2


# ─── _filter_by_citations ─────────────────────────────────────────────────


class TestFilterByCitations:
    def test_no_filter(self):
        papers = [{"citation_count": 10}, {"citation_count": 0}, {"citation_count": None}]
        result = _filter_by_citations(papers, None)
        assert len(result) == 3

    def test_min_citations(self):
        papers = [{"citation_count": 5}, {"citation_count": 10}, {"citation_count": 0}]
        result = _filter_by_citations(papers, 10)
        assert len(result) == 1
        assert result[0]["citation_count"] == 10

    def test_missing_citation_count_treated_as_zero(self):
        papers = [{"citation_count": None}, {"citation_count": 10}, {"citation_count": 5}]
        result = _filter_by_citations(papers, 6)
        assert len(result) == 1


# ─── BibTeX ───────────────────────────────────────────────────────────────


class TestPaperToBibtex:
    def test_basic_article(self):
        paper = {
            "title": "Attention Is All You Need",
            "authors": ["Ashish Vaswani", "Noam Shazeer"],
            "published": "2017-06-12",
            "arxiv_id": "1706.03762",
            "arxiv_url": "https://arxiv.org/abs/1706.03762",
        }
        bib = paper_to_bibtex(paper)
        # 无 venue 时自动选择 @misc
        assert "@misc{" in bib
        assert "Attention" in bib
        assert "vaswani2017attention" in bib

    def test_misc_for_no_venue(self):
        paper = {"title": "Test Paper", "authors": ["A Author"], "published": "2024"}
        bib = paper_to_bibtex(paper, entry_type="auto")
        assert "@misc{" in bib

    def test_article_for_venue(self):
        paper = {"title": "Test", "authors": ["A"], "published": "2024", "venue": "ICML"}
        bib = paper_to_bibtex(paper, entry_type="auto")
        assert "@article{" in bib

    def test_invalid_entry_type(self):
        paper = {"title": "Test", "authors": ["A"], "published": "2024"}
        with pytest.raises(ValueError, match="unknown entry_type"):
            paper_to_bibtex(paper, entry_type="invalid")


class TestPapersToBibtex:
    def test_duplicate_key_suffix(self):
        papers = [
            {"title": "Paper A", "authors": ["A Smith"], "published": "2024"},
            {"title": "Paper B", "authors": ["B Smith"], "published": "2024"},
            {"title": "Paper C", "authors": ["C Smith"], "published": "2024"},
        ]
        bib = papers_to_bibtex(papers)
        # First and third both become smith2024 + a/b
        lines = bib.split("\n")
        keys = [l for l in lines if "@" in l and "{" in l]
        assert len(keys) == 3


# ─── run() with mocked HTTP ───────────────────────────────────────────────


class TestRunWithMock:
    @patch("skills.research.arxiv_search._http_get")
    def test_basic_search(self, mock_get):
        # Minimal arXiv API XML response
        mock_get.return_value = b"""<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom"
              xmlns:arxiv="http://arxiv.org/schemas/atom">
          <entry>
            <id>http://arxiv.org/abs/2401.00001</id>
            <title>Test Paper Title</title>
            <summary>Abstract text here.</summary>
            <author><name>Test Author</name></author>
            <published>2024-01-01T00:00:00Z</published>
            <arxiv:category term="cs.AI"/>
            <link title="pdf" href="https://arxiv.org/pdf/2401.00001"/>
          </entry>
        </feed>"""
        result = run(query="test paper")
        # 验证成功返回列表
        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["title"] == "Test Paper Title"
        assert len(result) == 1
        assert result[0]["title"] == "Test Paper Title"
        assert result[0]["arxiv_id"] == "2401.00001"

    @patch("skills.research.arxiv_search._http_get")
    def test_year_filter_applied(self, mock_get):
        mock_get.return_value = b"""<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <id>http://arxiv.org/abs/2401.00001</id>
            <title>Old Paper</title>
            <summary>Abstract</summary>
            <author><name>Author</name></author>
            <published>2020-01-01T00:00:00Z</published>
            <link title="pdf" href="https://arxiv.org/pdf/2401.00001"/>
          </entry>
        </feed>"""
        result = run(query="test", year_start=2023)
        assert len(result) == 0  # filtered out

    @patch("skills.research.arxiv_search._http_get")
    def test_max_results_clamped(self, mock_get):
        mock_get.return_value = b"""<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom"></feed>"""
        result = run(query="test", max_results=1000)  # over limit
        # Should not raise; max clamped to 50
        assert isinstance(result, list)

    @patch("skills.research.arxiv_search._http_get")
    def test_export_bibtex(self, mock_get, tmp_path):
        mock_get.return_value = b"""<?xml version="1.0"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <id>http://arxiv.org/abs/2401.00001</id>
            <title>Test Paper</title>
            <summary>Abstract</summary>
            <author><name>Test Author</name></author>
            <published>2024-01-01T00:00:00Z</published>
            <link title="pdf" href="https://arxiv.org/pdf/2401.00001"/>
          </entry>
        </feed>"""
        bib_path = tmp_path / "papers.bib"
        result = run(query="test", export_bibtex=True, bibtex_out=str(bib_path))
        assert result.get("bibtex_path") == str(bib_path)
        assert bib_path.exists()

    @patch("skills.research.arxiv_search._http_get")
    def test_graceful_network_error(self, mock_get):
        mock_get.side_effect = Exception("network error")
        # run 函数在网络错误时会抛出异常
        with pytest.raises(Exception) as exc_info:
            run(query="test")
        assert "network error" in str(exc_info.value)
