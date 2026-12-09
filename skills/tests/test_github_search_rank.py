r"""Tests for github_search ranking functions — B-012-2."""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from skills.research.github_search import (
    _recency_score,
    _readme_hit_rate,
    _star_score,
    rank_repos,
    score_repo,
)


# ─── Scoring Functions ──────────────────────────────────────────────────────────


class TestStarScore:
    def test_zero_stars_returns_zero(self):
        assert _star_score(0) == 0.0

    def test_positive_stars_increases(self):
        assert _star_score(100) > _star_score(10)

    def test_cap_at_one(self):
        # Very high stars should not exceed 1.0
        assert _star_score(100000) <= 1.0


class TestRecencyScore:
    def test_none_returns_zero(self):
        assert _recency_score(None) == 0.0

    def test_invalid_date_returns_zero(self):
        assert _recency_score("not-a-date") == 0.0

    def test_recent_date_returns_high_score(self):
        # Very recent push should be close to 1.0
        recent = datetime.now(timezone.utc).isoformat()
        assert _recency_score(recent) > 0.9

    def test_old_date_returns_low_score(self):
        # 2022-01-01 is ~4.7 years ago; score should be very low
        old = "2022-01-01T00:00:00Z"
        score = _recency_score(old)
        assert 0.01 < score < 0.1  # Much lower with ~4.7 year gap


class TestReadmeHitRate:
    def test_empty_readme_returns_zero(self):
        assert _readme_hit_rate("", ["official"]) == 0.0

    def test_empty_keywords_returns_zero(self):
        assert _readme_hit_rate("some text", []) == 0.0

    def test_case_insensitive(self):
        text = "This is the OFFICIAL implementation"
        assert _readme_hit_rate(text, ["official"]) == 1.0

    def test_partial_hits(self):
        # 1 out of 3 keywords hit
        text = "This is the official implementation"
        rate = _readme_hit_rate(text, ["official", "reference", "paper"])
        assert rate == pytest.approx(1 / 3)

    def test_no_hits(self):
        text = "completely unrelated"
        assert _readme_hit_rate(text, ["official", "reference implementation"]) == 0.0


# ─── Score Repo ────────────────────────────────────────────────────────────────


class TestScoreRepo:
    @patch("skills.research.github_search._fetch_readme")
    def test_includes_parts_and_reasons(self, mock_fetch):
        mock_fetch.return_value = "official implementation released with paper"
        repo = {
            "full_name": "owner/repo",
            "owner": "owner",
            "stars": 500,
            "pushed_at": datetime.now(timezone.utc).isoformat(),
        }
        result = score_repo(repo, fetch_readme=False)

        assert "score" in result
        assert "parts" in result
        assert "reasons" in result
        assert 0 <= result["score"] <= 1

    @patch("skills.research.github_search._fetch_readme")
    def test_official_owner_flag(self, mock_fetch):
        mock_fetch.return_value = ""
        repo = {
            "full_name": "owner/repo",
            "owner": "google-research",
            "stars": 100,
            "pushed_at": "2024-01-01T00:00:00Z",
        }
        result = score_repo(
            repo,
            official_owners=["google-research"],
            fetch_readme=False,
        )
        assert result["parts"]["official"] == 1.0
        assert "owner looks official" in result["reasons"]

    @patch("skills.research.github_search._fetch_readme")
    def test_archived_flag_not_halved_here(self, mock_fetch):
        """Archived halving happens in rank_repos, not score_repo."""
        mock_fetch.return_value = ""
        repo = {
            "full_name": "old/repo",
            "owner": "someone",
            "stars": 100,
            "pushed_at": "2020-01-01T00:00:00Z",
            "archived": True,
        }
        result = score_repo(repo, fetch_readme=False)
        # score_repo itself does NOT halve
        assert result["archived"] is True


# ─── Rank Repos ───────────────────────────────────────────────────────────────


class TestRankRepos:
    @patch("skills.research.github_search._fetch_readme")
    def test_archived_halved(self, mock_fetch):
        mock_fetch.return_value = ""
        repos = [
            {"full_name": "active/repo", "owner": "x", "stars": 100, "pushed_at": None, "archived": False},
            {"full_name": "archived/repo", "owner": "x", "stars": 100, "pushed_at": None, "archived": True},
        ]
        ranked = rank_repos(repos, fetch_readme=False)
        active_score = next(r for r in ranked if "active" in r["full_name"])["score"]
        archived_score = next(r for r in ranked if "archived" in r["full_name"])["score"]
        assert archived_score == pytest.approx(active_score * 0.5)

    @patch("skills.research.github_search._fetch_readme")
    def test_sorted_by_score_descending(self, mock_fetch):
        mock_fetch.return_value = ""
        repos = [
            {"full_name": "low/repo", "owner": "x", "stars": 10, "pushed_at": None, "archived": False},
            {"full_name": "high/repo", "owner": "x", "stars": 1000, "pushed_at": None, "archived": False},
        ]
        ranked = rank_repos(repos, fetch_readme=False)
        scores = [r["score"] for r in ranked]
        assert scores == sorted(scores, reverse=True)

    @patch("skills.research.github_search._fetch_readme")
    def test_respects_top_n(self, mock_fetch):
        mock_fetch.return_value = ""
        repos = [
            {"full_name": f"repo{i}", "owner": "x", "stars": i * 10, "pushed_at": None, "archived": False}
            for i in range(10)
        ]
        ranked = rank_repos(repos, top_n=3, fetch_readme=False)
        assert len(ranked) == 3

    @patch("skills.research.github_search._fetch_readme")
    def test_no_fetch_readme_when_disabled(self, mock_fetch):
        mock_fetch.return_value = ""
        repo = {"full_name": "test/repo", "owner": "x", "stars": 100, "pushed_at": None, "archived": False}
        rank_repos([repo], fetch_readme=False)
        mock_fetch.assert_not_called()
