"""pytest tests for PDF OCR detection (B-003-1)."""
from __future__ import annotations

import pytest
from skills.research.pdf_parser import _detect_scanned


class TestDetectScanned:
    """Test _detect_scanned() logic — pure function, no real PDF needed."""

    def test_normal_pdf_not_scanned(self):
        """Normal paper pages all have >50 non-space chars."""
        pages = [
            "This is a typical academic paper page with lots of text. " * 10,
            "Another page full of content about machine learning and neural networks. " * 10,
            "Third page continuing the discussion of the proposed methodology. " * 10,
        ]
        result = _detect_scanned(pages)
        assert result["is_scanned"] is False
        assert result["pages_sampled"] == 3
        assert result["pages_with_text"] == 3

    def test_pure_scanned_is_scanned(self):
        """Pages with no extractable text → scanned."""
        pages = ["", "  \n  ", ""]
        result = _detect_scanned(pages)
        assert result["is_scanned"] is True
        assert result["pages_sampled"] == 3
        assert result["pages_with_text"] == 0
        assert result["avg_chars_per_page"] == 0.0

    def test_mixed_pages_not_scanned(self):
        """Even if some pages are blank, one page with text means it's not a pure scan."""
        pages = ["", "Some text content here with enough characters to pass.", "  "]
        result = _detect_scanned(pages)
        assert result["is_scanned"] is False
        assert result["pages_with_text"] == 1

    def test_empty_list(self):
        result = _detect_scanned([])
        assert result["is_scanned"] is False
        assert result["pages_sampled"] == 0
        assert result["avg_chars_per_page"] == 0.0

    def test_threshold_boundary(self):
        """Exactly threshold chars should count as having text."""
        pages = ["a" * 50]  # exactly 50 non-space chars
        result = _detect_scanned(pages, min_chars=50)
        assert result["pages_with_text"] == 1
        assert result["is_scanned"] is False

    def test_just_below_threshold(self):
        """Just below threshold means no text layer."""
        pages = ["a" * 49]
        result = _detect_scanned(pages, min_chars=50)
        assert result["pages_with_text"] == 0
        assert result["is_scanned"] is True

    def test_threshold_zero(self):
        """min_chars=0 means every page counts as having text."""
        pages = ["", "  ", "short"]
        result = _detect_scanned(pages, min_chars=0)
        assert result["is_scanned"] is False
        assert result["pages_with_text"] == 3

    def test_none_text_handled(self):
        """None in page list should be treated as empty."""
        pages = [None, "x" * 100, None]
        result = _detect_scanned(pages)
        assert result["is_scanned"] is False
        assert result["pages_with_text"] == 1

    def test_avg_chars_per_page_calculation(self):
        pages = ["aaa", "bbbbb", "cc"]  # 3, 5, 2 chars
        result = _detect_scanned(pages)
        assert result["avg_chars_per_page"] == pytest.approx(3.3, rel=1e-1)

    def test_min_chars_stored(self):
        result = _detect_scanned(["x" * 100], min_chars=30)
        assert result["min_chars_threshold"] == 30
