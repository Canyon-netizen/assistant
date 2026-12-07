"""pytest tests for BibTeX export (B-002-2)."""
from __future__ import annotations

import os, tempfile
from unittest.mock import patch
import pytest
from pathlib import Path


def _minimal_xml(arxiv_id="2301.00001", title="Test", author="A Author"):
    return (
        '<?xml version="1.0"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom">\n'
        f'<entry><id>http://arxiv.org/abs/{arxiv_id}</id>'
        f'<title>{title}</title><summary>Abstract</summary>'
        '<published>2023-01-01T00:00:00Z</published>'
        f'<author><name>{author}</name></author>'
        '</entry></feed>'
    ).encode()


class TestBibtexExport:
    @pytest.fixture
    def tmp_dir(self):
        with tempfile.TemporaryDirectory() as d:
            yield d

    def test_export_returns_dict_shape(self, tmp_dir):
        out_path = os.path.join(tmp_dir, "refs.bib")
        xml_data = _minimal_xml()

        class FakeResp:
            def read(self): return xml_data
            def __enter__(self): return self
            def __exit__(self, *a): pass

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            from skills.research.arxiv_search import run
            result = run(query="test", export_bibtex=True, bibtex_out=out_path, max_results=5)

        assert isinstance(result, dict)
        assert "papers" in result
        assert "bibtex_path" in result
        assert "bibtex_entries" in result
        assert result["bibtex_path"] == out_path
        assert result["bibtex_entries"] == 1
        assert os.path.exists(out_path)
        content = open(out_path).read()
        assert "@misc{" in content

    def test_no_export_returns_list(self):
        xml_data = _minimal_xml()

        class FakeResp:
            def read(self): return xml_data
            def __enter__(self): return self
            def __exit__(self, *a): pass

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            from skills.research.arxiv_search import run
            result = run(query="test", export_bibtex=False, max_results=5)

        assert isinstance(result, list)
        assert len(result) == 1

    def test_write_error_returns_error_field(self, tmp_dir):
        xml_data = _minimal_xml()

        class FakeResp:
            def read(self): return xml_data
            def __enter__(self): return self
            def __exit__(self, *a): pass

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            from skills.research.arxiv_search import run
            # /proc is not writable on most systems
            result = run(query="test", export_bibtex=True, bibtex_out="/proc/test.bib", max_results=5)

        assert isinstance(result, dict)
        assert "write_error" in result
        assert result["bibtex_path"] is None
        assert result["bibtex_entries"] == 0
        assert "papers" in result  # papers list is still returned

    def test_bib_file_contains_entry(self, tmp_dir):
        out_path = os.path.join(tmp_dir, "refs.bib")
        xml_data = _minimal_xml(arxiv_id="2301.00001", title="Attention", author="A Author")

        class FakeResp:
            def read(self): return xml_data
            def __enter__(self): return self
            def __exit__(self, *a): pass

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            from skills.research.arxiv_search import run
            result = run(query="test", export_bibtex=True, bibtex_out=out_path, max_results=5)

        content = open(out_path).read()
        assert "title" in content
        assert "author" in content
        assert "year" in content

    def test_tilde_expands_in_path(self, tmp_dir, monkeypatch):
        """~/papers.bib should be expanded to an absolute path."""
        # 重定向 HOME 到 tmp_dir，避免假设真实家目录可写
        monkeypatch.setenv("HOME", tmp_dir)
        monkeypatch.setenv("USERPROFILE", tmp_dir)
        # 重建 Path.expanduser 缓存
        Path("~").expanduser()
        out_path = os.path.join(tmp_dir, "papers.bib")
        xml_data = _minimal_xml()

        class FakeResp:
            def read(self): return xml_data
            def __enter__(self): return self
            def __exit__(self, *a): pass

        with patch("urllib.request.urlopen", return_value=FakeResp()):
            from skills.research.arxiv_search import run
            # Use ~ path
            result = run(query="test", export_bibtex=True, bibtex_out="~/papers.bib", max_results=5)

        # bibtex_path should be absolute
        assert result.get("bibtex_path") is not None, f"write_error: {result.get('write_error')}"
        assert os.path.isabs(result["bibtex_path"])
        assert os.path.exists(result["bibtex_path"])
