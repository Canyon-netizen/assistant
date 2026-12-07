r"""Tests for github_search skill — GitHub Search API wrapper."""
from __future__ import annotations

import json
import urllib.error
from http.client import HTTPMessage
from unittest.mock import Mock, patch

import pytest

from skills.research.github_search import _http_get, _normalize_repo, _rewrite_query, run


# ─── Query Rewriting ────────────────────────────────────────────────────────────


class TestRewriteQuery:
    def test_removes_punctuation(self):
        # "Is" is kept because len("Is") == 2 > 1
        assert _rewrite_query("Attention Is All You Need!") == "Attention Is All You Need"

    def test_removes_short_words(self):
        # "A" (len=1) is removed; only "Neural" and "Network" remain
        assert _rewrite_query("A Neural Network") == "Neural Network"
        # "is" (len=2) is kept per len>1 rule
        assert "is" in _rewrite_query("This is a test")

    def test_limits_to_8_words(self):
        result = _rewrite_query("one two three four five six seven eight nine ten")
        assert len(result.split()) == 8

    def test_preserves_hyphenated_words(self):
        result = _rewrite_query("State-of-the-art Model")
        assert "State-of-the-art" in result

    def test_extra_qualifiers_appended(self):
        result = _rewrite_query("Test Paper", extra="in:readme")
        assert result.endswith("in:readme")


# ─── Repo Normalization ────────────────────────────────────────────────────────


class TestNormalizeRepo:
    def test_extracts_all_fields(self):
        raw = {
            "full_name": "owner/repo",
            "owner": {"login": "owner"},
            "description": "A test repo",
            "html_url": "https://github.com/owner/repo",
            "stargazers_count": 100,
            "forks_count": 20,
            "language": "Python",
            "topics": ["ml", "nlp"],
            "pushed_at": "2024-01-01T00:00:00Z",
            "archived": False,
        }
        result = _normalize_repo(raw)
        assert result["full_name"] == "owner/repo"
        assert result["owner"] == "owner"
        assert result["stars"] == 100
        assert result["topics"] == ["ml", "nlp"]
        assert result["archived"] is False

    def test_handles_missing_fields(self):
        raw = {"full_name": "owner/repo"}
        result = _normalize_repo(raw)
        assert result["full_name"] == "owner/repo"
        assert result["stars"] == 0
        assert result["topics"] == []


# ─── HTTP Layer ────────────────────────────────────────────────────────────────


class TestHttpGet:
    @patch("skills.research.github_search.urllib.request.urlopen")
    def test_success_returns_json(self, mock_urlopen):
        mock_resp = Mock()
        mock_resp.read.return_value = b'{"items": [], "total_count": 0}'
        mock_urlopen.return_value.__enter__ = Mock(return_value=mock_resp)
        mock_urlopen.return_value.__exit__ = Mock(return_value=False)

        result = _http_get("https://api.github.com/search/repositories?q=test")
        assert "items" in result

    @patch("skills.research.github_search.urllib.request.urlopen")
    def test_rate_limit_raises_runtime_error(self, mock_urlopen):
        headers = HTTPMessage()
        headers["X-RateLimit-Remaining"] = "0"
        headers["X-RateLimit-Reset"] = "1700000000"

        mock_error = urllib.error.HTTPError(
            url="https://api.github.com",
            code=403,
            msg="Forbidden",
            hdrs=headers,
            fp=None,
        )
        mock_urlopen.side_effect = mock_error

        with pytest.raises(RuntimeError) as exc_info:
            _http_get("https://api.github.com/search/repositories?q=test")
        assert "限流" in str(exc_info.value)

    @patch("skills.research.github_search.urllib.request.urlopen")
    def test_other_http_error_raises(self, mock_urlopen):
        headers = HTTPMessage()
        mock_error = urllib.error.HTTPError(
            url="https://api.github.com",
            code=404,
            msg="Not Found",
            hdrs=headers,
            fp=None,
        )
        mock_urlopen.side_effect = mock_error

        with pytest.raises(RuntimeError) as exc_info:
            _http_get("https://api.github.com/search/repositories?q=test")
        assert "404" in str(exc_info.value)


# ─── Main Run ─────────────────────────────────────────────────────────────────


class TestRun:
    def test_requires_query_or_paper_title(self):
        result = run()
        assert "error" in result
        assert result["data"] == []

    def test_rewrite_paper_title_to_query(self):
        with patch("skills.research.github_search._http_get") as mock_get:
            mock_get.return_value = {"items": [], "total_count": 0}
            result = run(paper_title="Attention Is All You Need")
            # Query should not contain punctuation or short words
            assert "Attention" in result["query"]
            assert "!" not in result["query"]

    def test_limit_clamped_to_30(self):
        with patch("skills.research.github_search._http_get") as mock_get:
            mock_get.return_value = {"items": [], "total_count": 0}
            result = run(query="test", limit=999)
            # Should call with per_page <= 30
            call_args = mock_get.call_args[0][0]
            assert "per_page=30" in call_args

    @patch("skills.research.github_search._http_get")
    def test_rate_limit_error_returned(self, mock_get):
        mock_get.side_effect = RuntimeError("GitHub 限流")
        result = run(query="test")
        assert "error" in result
        assert "限流" in result["error"]

    @patch("skills.research.github_search._http_get")
    def test_language_filter_appended(self, mock_get):
        mock_get.return_value = {"items": [], "total_count": 0}
        run(query="test", language="python")
        call_args = mock_get.call_args[0][0]
        assert "language%3Apython" in call_args  # URL-encoded colon
