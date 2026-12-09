"""pytest tests for PDF image extraction (B-004-2)."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
import pytest
from unittest.mock import MagicMock
from skills.research.pdf_parser import _extract_images, _default_image_dir


class TestDefaultImageDir:
    def test_with_cache_dir(self):
        result = _default_image_dir(Path("/tmp/cache"), "/url/path.pdf")
        assert result == Path("/tmp/cache/images")

    def test_without_cache_dir(self):
        result = _default_image_dir(None, "/some/path/paper.pdf")
        assert result == Path("paper_images")

    def test_url_becomes_stem(self):
        result = _default_image_dir(None, "https://example.com/paper.pdf")
        assert result == Path("paper_images")

    def test_no_stem_falls_back_to_pdf(self):
        # http://example.com has no extension so stem is "example" (the hostname)
        result = _default_image_dir(None, "http://example.com")
        assert result == Path("example_images")


class TestExtractImages:
    def _mock_page(self, xrefs):
        """Create a mock page whose get_images returns given xrefs."""
        mock_page = MagicMock()
        mock_page.get_images = lambda full=True: [(xref,) for xref in xrefs]
        return mock_page

    def _mock_doc(self, page_list):
        """page_list: list of lists of xrefs, per page."""
        mock_doc = MagicMock()
        mock_doc.__getitem__.side_effect = [self._mock_page(xrefs) for xrefs in page_list]
        return mock_doc

    def test_extracts_manifest(self):
        mock_doc = self._mock_doc([[42]])
        mock_doc.extract_image.return_value = {
            "image": b"x" * 2048,
            "ext": "png",
            "width": 800,
            "height": 600,
            "colorspace": "RGB",
        }
        with tempfile.TemporaryDirectory() as tmp:
            result = _extract_images(mock_doc, [0], Path(tmp), min_bytes=1024)
            item = result[0]
            assert len(result) == 1
            assert item["page"] == 1
            assert item["xref"] == 42
            assert item["width"] == 800
            assert item["height"] == 600
            assert item["ext"] == "png"
            assert item["bytes"] == 2048
            assert item["file"] == "p1_x42.png"
            assert item["file"] in os.listdir(tmp)
            assert os.path.exists(item["path"])

    def test_small_image_filtered(self):
        mock_doc = self._mock_doc([[1]])
        mock_doc.extract_image.return_value = {"image": b"tiny", "ext": "png"}
        with tempfile.TemporaryDirectory() as tmp:
            result = _extract_images(mock_doc, [0], Path(tmp), min_bytes=1024)
        assert len(result) == 0
        assert not os.path.exists(os.path.join(tmp, "p1_x1.png"))

    def test_xref_error_continues(self):
        mock_doc = self._mock_doc([[1, 2]])
        mock_doc.extract_image.side_effect = [
            RuntimeError("corrupt"),
            {"image": b"x" * 2048, "ext": "png"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            result = _extract_images(mock_doc, [0], Path(tmp), min_bytes=1024)
        assert len(result) == 2
        assert result[0]["xref"] == 1
        assert "error" in result[0]
        assert result[1]["xref"] == 2
        assert "error" not in result[1]

    def test_multipage(self):
        mock_doc = self._mock_doc([[10], [20]])
        mock_doc.extract_image.side_effect = [
            {"image": b"x" * 2048, "ext": "png"},
            {"image": b"y" * 2048, "ext": "jpg"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            result = _extract_images(mock_doc, [0, 1], Path(tmp), min_bytes=1024)
            assert len(result) == 2
            assert result[0]["page"] == 1
            assert result[1]["page"] == 2
            assert result[0]["file"] == "p1_x10.png"
            assert result[1]["file"] == "p2_x20.jpg"
