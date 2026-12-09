r"""Tests for semantic_scholar skill — Semantic Scholar Graph API wrapper."""
from __future__ import annotations

import pytest
from unittest.mock import patch

from skills.research.semantic_scholar import (
    run,
    search,
    get_paper,
    get_citations,
    get_references,
    _normalize_paper,
)


# ─── _normalize_paper ───────────────────────────────────────────────────────


class TestNormalizePaper:
    def test_basic_fields(self):
        raw = {
            "paperId": "abc123",
            "title": "Attention Is All You Need",
            "abstract": "The dominant sequence transduction models...",
            "authors": [{"name": "Ashish Vaswani"}, {"name": "Noam Shazeer"}],
            "year": 2017,
            "venue": "NeurIPS",
            "citationCount": 90000,
            "referenceCount": 50,
            "externalIds": {"ArXiv": "1706.03762", "DOI": "10.48550/arXiv.1706.03762"},
            "url": "https://www.semanticscholar.org/...",
        }
        result = _normalize_paper(raw)
        assert result["paper_id"] == "abc123"
        assert result["title"] == "Attention Is All You Need"
        assert result["arxiv_id"] == "1706.03762"
        assert result["doi"] == "10.48550/arXiv.1706.03762"
        assert result["citation_count"] == 90000
        assert result["authors"] == ["Ashish Vaswani", "Noam Shazeer"]

    def test_missing_external_ids(self):
        raw = {"paperId": "x", "title": "Test", "authors": []}
        result = _normalize_paper(raw)
        assert result["arxiv_id"] is None
        assert result["doi"] is None

    def test_authors_with_none_name(self):
        raw = {
            "paperId": "x",
            "title": "Test",
            "authors": [{"name": "A. Author"}, {"name": None}],
        }
        result = _normalize_paper(raw)
        assert result["authors"] == ["A. Author"]


# ─── search ────────────────────────────────────────────────────────────────


class TestSearch:
    @patch("skills.research.semantic_scholar._http_get")
    def test_search_returns_results(self, mock_get):
        mock_get.return_value = {
            "total": 1,
            "data": [
                {
                    "paperId": "p1",
                    "title": "Test Paper",
                    "abstract": "Abstract",
                    "authors": [{"name": "A. Author"}],
                    "year": 2024,
                    "venue": "ICML",
                    "citationCount": 100,
                    "referenceCount": 20,
                    "externalIds": {},
                    "url": "http://example.com",
                }
            ],
        }
        result = search("test query", limit=5)
        assert result["total"] == 1
        assert len(result["data"]) == 1
        assert result["data"][0]["title"] == "Test Paper"

    @patch("skills.research.semantic_scholar._http_get")
    def test_search_limit_clamped(self, mock_get):
        mock_get.return_value = {"total": 0, "data": []}
        search("test", limit=200)  # over 100 max
        call_url = mock_get.call_args[0][0]
        assert "limit=100" in call_url

    @patch("skills.research.semantic_scholar._http_get")
    def test_search_year_filter(self, mock_get):
        mock_get.return_value = {"total": 0, "data": []}
        result = search("test", year="2024")
        call_url = mock_get.call_args[0][0]
        assert "year=2024" in call_url


# ─── get_paper ───────────────────────────────────────────────────────────


class TestGetPaper:
    @patch("skills.research.semantic_scholar._http_get")
    def test_get_by_arxiv_id(self, mock_get):
        mock_get.return_value = {"paperId": "p1", "title": "Test", "authors": []}
        result = get_paper("arxiv:1706.03762")
        call_url = mock_get.call_args[0][0]
        # URL 编码可能是 arXiv 或 arxiv，检查大小写不敏感
        assert "arxiv" in call_url.lower() and "1706" in call_url

    @patch("skills.research.semantic_scholar._http_get")
    def test_get_by_doi(self, mock_get):
        mock_get.return_value = {"paperId": "p1", "title": "Test", "authors": []}
        result = get_paper("10.48550/arXiv.1706.03762")
        call_url = mock_get.call_args[0][0]
        assert "DOI%3A" in call_url

    @patch("skills.research.semantic_scholar._http_get")
    def test_get_by_raw_id(self, mock_get):
        mock_get.return_value = {"paperId": "p1", "title": "Test", "authors": []}
        result = get_paper("p1")
        call_url = mock_get.call_args[0][0]
        assert "p1" in call_url


# ─── get_citations ───────────────────────────────────────────────────────


class TestGetCitations:
    @patch("skills.research.semantic_scholar._http_get")
    def test_get_citations(self, mock_get):
        mock_get.return_value = {
            "data": [
                {
                    "citingPaper": {
                        "paperId": "c1",
                        "title": "Citing Paper",
                        "authors": [{"name": "C. Citer"}],
                        "year": 2024,
                        "venue": "ICLR",
                        "citationCount": 10,
                        "referenceCount": 5,
                        "externalIds": {},
                        "url": "http://example.com",
                        "isInfluential": False,
                    },
                    "isInfluential": False,
                }
            ]
        }
        result = get_citations("p1", limit=50)
        assert result["paper_id"] == "p1"
        assert len(result["data"]) == 1
        assert result["data"][0]["paper_id"] == "c1"
        assert result["count"] == 1

    @patch("skills.research.semantic_scholar._http_get")
    def test_citations_limit(self, mock_get):
        mock_get.return_value = {"data": []}
        get_citations("p1", limit=1000)
        call_url = mock_get.call_args[0][0]
        assert "limit=1000" in call_url


# ─── get_references ─────────────────────────────────────────────────────


class TestGetReferences:
    @patch("skills.research.semantic_scholar._http_get")
    def test_get_references(self, mock_get):
        mock_get.return_value = {
            "data": [
                {
                    "paperId": "r1",
                    "title": "Referenced Paper",
                    "authors": [{"name": "R. Ref"}],
                    "year": 2023,
                    "venue": "NeurIPS",
                    "citationCount": 50,
                    "referenceCount": 10,
                    "externalIds": {},
                    "url": "http://example.com",
                    "isInfluential": True,
                }
            ]
        }
        result = get_references("p1", limit=50)
        assert result["paper_id"] == "p1"
        assert len(result["data"]) == 1
        assert result["data"][0]["is_influential"] is True


# ─── run() ──────────────────────────────────────────────────────────────


class TestRun:
    @patch("skills.research.semantic_scholar.search")
    def test_run_search_action(self, mock_search):
        mock_search.return_value = {"total": 0, "data": [], "query": "test"}
        result = run(query="test", action="search")
        mock_search.assert_called_once()
        assert "data" in result

    def test_run_search_missing_query(self):
        result = run(query=None, action="search")
        assert "error" in result

    @patch("skills.research.semantic_scholar.get_paper")
    def test_run_get_action(self, mock_get):
        mock_get.return_value = {"paper_id": "p1", "title": "Test"}
        result = run(paper_id="p1", action="get")
        mock_get.assert_called_once()

    def test_run_get_missing_paper_id(self):
        result = run(paper_id=None, action="get")
        assert "error" in result

    @patch("skills.research.semantic_scholar.get_citations")
    def test_run_citations_action(self, mock_cit):
        mock_cit.return_value = {"paper_id": "p1", "data": [], "count": 0}
        result = run(paper_id="p1", action="citations")
        mock_cit.assert_called_once()

    @patch("skills.research.semantic_scholar.get_references")
    def test_run_references_action(self, mock_ref):
        mock_ref.return_value = {"paper_id": "p1", "data": [], "count": 0}
        result = run(paper_id="p1", action="references")
        mock_ref.assert_called_once()

    def test_run_invalid_action(self):
        result = run(query="test", action="invalid")
        assert "error" in result
        assert "valid_actions" in result


# ─── 分页不许静默截断（2026-10-01 修） ────────────────────────────────────
#
# 原来两个函数都直接 `return {..., "count": len(out)}`，把 S2 响应里的
# `next` 游标整个丢掉。于是：
#
#     一篇被引 17 万次、limit=50   ->  count=50
#     一篇正好被引 50 次           ->  count=50
#
# 两者返回值**逐字段相同**。文献综述场景里这会直接导致错误结论 ——
# 「这篇被引 50 次」和「被引 17 万次、我只看了前 50 条」是完全不同的两件事。
#
# S2 的 citations/references 端点**不返回 total**（只有 data + next），
# 所以 `count` 这个名字本身就有歧义，必须补上无歧义的字段。


def _s2_page(n_items=50, nxt=50):
    key = "citingPaper"
    return {"data": [{key: {"paperId": "p%d" % i, "title": "T%d" % i}}
                     for i in range(n_items)],
            "next": nxt}


class TestPaginationIsVisible:
    def test_还有下一页必须标truncated(self):
        with patch("skills.research.semantic_scholar._http_get", return_value=_s2_page(50, 50)):
            r = get_citations("10.1/x", limit=50)
        assert r["truncated"] is True, \
            "S2 给了 next 游标却不报 —— 17 万次被引看起来和 50 次一样"
        assert r["next_offset"] == 50, "游标要能直接拿去翻页"
        assert r["limit"] == 50

    def test_最后一页不许标truncated(self):
        with patch("skills.research.semantic_scholar._http_get", return_value=_s2_page(50, None)):
            r = get_citations("10.1/x", limit=50)
        assert r["truncated"] is False
        assert r["next_offset"] is None

    def test_两种情况不再同形(self):
        """这是本组的核心判据：可区分比什么都重要。"""
        with patch("skills.research.semantic_scholar._http_get", return_value=_s2_page(50, 50)):
            more = get_citations("10.1/x", limit=50)
        with patch("skills.research.semantic_scholar._http_get", return_value=_s2_page(50, None)):
            last = get_citations("10.1/x", limit=50)
        assert more["count"] == last["count"], "count 本来就该相同（都是 50）"
        assert more["truncated"] != last["truncated"], \
            "两者除了 count 之外完全一样 —— 这就是原缺陷"

    def test_returned是无歧义的别名(self):
        with patch("skills.research.semantic_scholar._http_get", return_value=_s2_page(7, 7)):
            r = get_references("10.1/x", limit=50)
        assert r["returned"] == 7 and r["count"] == 7, "旧消费者仍能读 count"
        assert r["truncated"] is True

    def test_没有数据时也不谎报(self):
        with patch("skills.research.semantic_scholar._http_get", return_value={"data": []}):
            r = get_citations("10.1/x", limit=50)
        assert r["returned"] == 0 and r["truncated"] is False
        assert r["data"] == []
