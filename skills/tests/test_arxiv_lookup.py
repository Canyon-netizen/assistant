"""固定 Atom 与可注入调用器验证元数据适配，无网络。"""
from unittest.mock import Mock

import pytest

from core import arxiv_lookup
from skills.research import arxiv_search
from tests.paper_add_fakes import atom, paper


def test_fetch_by_id_success():
    getter = Mock(return_value=atom([paper()]))
    result = arxiv_lookup.fetch_by_id("2610.26994v2", http_get=getter)
    getter.assert_called_once_with("https://export.arxiv.org/api/query?id_list=2610.26994v2")
    assert result["arxiv_id"] == "2610.26994v2"
    assert result["title"] == "A Research Paper"
    assert result["abstract"] and result["authors"] and result["published"]


def test_fetch_empty_feed():
    assert arxiv_lookup.fetch_by_id("2610.26994", http_get=Mock(return_value=atom([]))) is None


@pytest.mark.parametrize("raw", [b"not xml", b"<html/>",
                                  b'<feed xmlns="http://www.w3.org/2005/Atom"><entry/></feed>',
                                  atom([paper("2610.00001v2")]),
                                  atom([paper("2610.26994v1")]), atom([paper(), paper()])])
def test_parse_failures(raw):
    with pytest.raises(LookupError, match="arXiv 返回无法解析"):
        arxiv_lookup.fetch_by_id("2610.26994v2", http_get=Mock(return_value=raw))


def test_network_error():
    with pytest.raises(LookupError, match="没连上 arXiv"):
        arxiv_lookup.fetch_by_id("2610.26994", http_get=Mock(side_effect=OSError("offline")))


def test_default_fetcher_is_reused(monkeypatch):
    getter = Mock(return_value=atom([paper()]))
    monkeypatch.setattr(arxiv_search, "_fetch_with_retry", getter)
    assert arxiv_lookup.fetch_by_id("2610.26994")["arxiv_id"] == "2610.26994v2"
    getter.assert_called_once()


def test_title_quotes_and_rewritten_metadata():
    item = dict(paper(), query_used="ti:reinforcement", query_rewritten_from='ti:"强化学习"')
    runner = Mock(return_value=[item])
    result = arxiv_lookup.search_title('"强化学习"', n=3, runner=runner)
    runner.assert_called_once_with('ti:"强化学习"', max_results=3, sort_by="relevance")
    assert result == {"papers": [item], "query_used": "ti:reinforcement",
                      "query_rewritten_from": 'ti:"强化学习"'}


def test_title_dictionary_result_and_original_query():
    assert arxiv_lookup.search_title("Title", runner=Mock(return_value=[])) == {
        "papers": [], "query_used": 'ti:"Title"', "query_rewritten_from": None}
    result = arxiv_lookup.search_title("Title", runner=Mock(return_value={
        "papers": [paper()], "query_used": "rewritten", "query_rewritten_from": "original"}))
    assert result["query_used"] == "rewritten" and result["query_rewritten_from"] == "original"


def test_title_error_dict():
    with pytest.raises(LookupError):
        arxiv_lookup.search_title("Title", runner=Mock(return_value={"error": "bad feed"}))


def test_semantic_normalized_candidates():
    search = Mock(return_value={"data": [paper(), dict(paper(), arxiv_id=None)]})
    candidates = arxiv_lookup.semantic_candidates("Title", search=search)
    search.assert_called_once_with("Title", limit=5)
    assert candidates[0]["source"] == "semantic_scholar"
    assert candidates[0]["published"] == "2026-10-20"
    assert candidates[0]["year"] == 2026 and len(candidates[0]["authors"]) == 4
    assert candidates[0]["addable"] is True and candidates[1]["addable"] is False
    assert candidates[1]["arxiv_id"] is None and candidates[1]["paper_id"] is None


@pytest.mark.parametrize("search", [Mock(side_effect=OSError("offline")), Mock(return_value={"error": "limited"})])
def test_semantic_failure(search):
    with pytest.raises(LookupError, match="Semantic Scholar 不可用"):
        arxiv_lookup.semantic_candidates("Title", search=search)
