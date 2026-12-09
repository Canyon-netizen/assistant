"""pytest tests for arxiv_search year filter (B-001-1)."""
import pytest
from skills.research.arxiv_search import _filter_by_year, _parse_year


class TestParseYear:
    """Test _parse_year validation."""

    def test_none_returns_none(self):
        assert _parse_year(None, "year_start") is None

    def test_empty_string_returns_none(self):
        assert _parse_year("", "year_start") is None

    def test_valid_int(self):
        assert _parse_year(2023, "year_start") == 2023

    def test_valid_string_int(self):
        assert _parse_year("2024", "year_end") == 2024

    def test_valid_string_with_whitespace(self):
        assert _parse_year("  2023  ", "year_start") == 2023

    def test_string_raises(self):
        with pytest.raises(ValueError, match="必须是 4 位年份整数"):
            _parse_year("twenty twenty three", "year_start")

    def test_float_raises(self):
        with pytest.raises(ValueError, match="必须是 4 位年份整数"):
            _parse_year(2023.5, "year_start")

    def test_out_of_range_too_low(self):
        with pytest.raises(ValueError, match="超出合理范围 1900-2100"):
            _parse_year(1899, "year_start")

    def test_out_of_range_too_high(self):
        with pytest.raises(ValueError, match="超出合理范围 1900-2100"):
            _parse_year(2101, "year_end")

    def test_negative_raises(self):
        with pytest.raises(ValueError):
            _parse_year(-1, "year_start")


class TestFilterByYear:
    """Test _filter_by_year filtering logic."""

    def _paper(self, year: str, **kw) -> dict:
        base = {
            "arxiv_id": "2301.00001",
            "title": "Test Paper",
            "published": f"{year}-01-01T00:00:00Z",
        }
        base.update(kw)
        return base

    def test_no_filter_returns_all(self):
        papers = [self._paper("2023"), self._paper("2024"), self._paper("2025")]
        assert _filter_by_year(papers) == papers

    def test_start_only(self):
        papers = [self._paper("2022"), self._paper("2023"), self._paper("2024"), self._paper("2025")]
        result = _filter_by_year(papers, year_start=2023)
        assert [p["published"][:4] for p in result] == ["2023", "2024", "2025"]

    def test_end_only(self):
        papers = [self._paper("2022"), self._paper("2023"), self._paper("2024"), self._paper("2025")]
        result = _filter_by_year(papers, year_end=2024)
        assert [p["published"][:4] for p in result] == ["2022", "2023", "2024"]

    def test_range_inclusive(self):
        papers = [self._paper("2022"), self._paper("2023"), self._paper("2024"), self._paper("2025")]
        result = _filter_by_year(papers, year_start=2023, year_end=2024)
        assert [p["published"][:4] for p in result] == ["2023", "2024"]

    def test_boundary_inclusive(self):
        """Both ends are inclusive."""
        papers = [self._paper("2022"), self._paper("2023"), self._paper("2024"), self._paper("2025")]
        result = _filter_by_year(papers, year_start=2023, year_end=2023)
        assert len(result) == 1 and result[0]["published"][:4] == "2023"

    def test_missing_published_skipped(self):
        papers = [{"arxiv_id": "1"}, self._paper("2024"), {"arxiv_id": "2"}]
        result = _filter_by_year(papers, year_start=2024, year_end=2024)
        assert len(result) == 1

    def test_empty_list(self):
        assert _filter_by_year([], year_start=2020, year_end=2025) == []

    def test_filter_removes_all(self):
        """When filter removes all results, return empty list."""
        papers = [self._paper("2020"), self._paper("2021")]
        assert _filter_by_year(papers, year_start=2023, year_end=2025) == []


class TestRunReversedRange:
    """Test that run() raises when year_start > year_end."""

    def test_reversed_range_raises(self):
        from unittest.mock import patch
        from skills.research.arxiv_search import run

        # Mock the HTTP layer — we only care about the parameter validation
        with patch("skills.research.arxiv_search._http_get", return_value=b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
</feed>
"""):
            with pytest.raises(ValueError, match="不能大于 year_end"):
                run(query="test", year_start=2025, year_end=2023)
