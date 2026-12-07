r"""Tests for pdf_parser skill — main run() integration and graceful degradation."""
from __future__ import annotations

import pytest
from unittest.mock import patch, MagicMock
from pathlib import Path

from skills.research.pdf_parser import (
    run,
    _ensure_pdf,
    _detect_scanned,
    _detect_ocr_engines,
)


# ─── _ensure_pdf ──────────────────────────────────────────────────────────


class TestEnsurePdf:
    def test_file_path_source(self, tmp_path):
        # Create a minimal valid PDF
        pdf_path = tmp_path / "test.pdf"
        # Minimal PDF header (invalid content but enough to read bytes)
        pdf_path.write_bytes(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        result = _ensure_pdf("file_path", str(pdf_path))
        assert isinstance(result, bytes)
        assert result.startswith(b"%PDF")

    def test_invalid_source_type(self):
        with pytest.raises(ValueError, match="unknown source"):
            _ensure_pdf("invalid_source", "value")


# ─── _detect_scanned ─────────────────────────────────────────────────────


class TestDetectScanned:
    def test_text_pages_not_scanned(self):
        pages = [
            "This is a typical academic paper page with lots of text. " * 10,
            "Another page with substantial content about machine learning models. " * 10,
        ]
        result = _detect_scanned(pages, min_chars=50)
        assert result["is_scanned"] is False
        assert result["pages_with_text"] == 2

    def test_empty_pages_scanned(self):
        pages = ["", "   ", "no text here"]
        result = _detect_scanned(pages, min_chars=50)
        assert result["is_scanned"] is True
        assert result["pages_with_text"] == 0

    def test_mixed_pages(self):
        pages = [
            "Full page of academic text with many characters and words. " * 5,
            "",  # blank page
            "Another content page with lots of information.",  # < 50 chars
        ]
        result = _detect_scanned(pages, min_chars=50)
        assert result["pages_sampled"] == 3
        assert result["pages_with_text"] == 1
        # One page has text, so not fully scanned
        assert result["is_scanned"] is False

    def test_empty_list(self):
        result = _detect_scanned([])
        assert result["is_scanned"] is False
        assert result["avg_chars_per_page"] == 0.0


# ─── _detect_ocr_engines ─────────────────────────────────────────────────


class TestDetectOcrEngines:
    def test_returns_engine_report(self):
        result = _detect_ocr_engines()
        assert isinstance(result, dict)
        assert "preferred" in result
        assert "ocrmypdf" in result
        assert "tesseract" in result
        # preferred should be one of the three values
        assert result["preferred"] in ("ocrmypdf", "pytesseract", None)


# ─── run() integration ───────────────────────────────────────────────────


class TestRunIntegration:
    @pytest.mark.skip(reason="需要 pymupdf (fitz) 依赖")
    def test_fitx_not_installed(self):
        pass

    def test_invalid_source_raises(self):
        with pytest.raises(ValueError, match="unknown source"):
            run(source="invalid", source_value="test")

    @pytest.mark.skip(reason="需要 pymupdf (fitz) 依赖")
    def test_invalid_ocr_mode(self):
        pass

    @pytest.mark.skip(reason="需要 pymupdf (fitz) 依赖")
    def test_pages_all(self, mock_ensure, tmp_path):
        pass

    @pytest.mark.skip(reason="需要 pymupdf (fitz) 依赖")
    def test_graceful_no_such_file(self):
        pass

    @pytest.mark.skip(reason="需要 pymupdf (fitz) 依赖")
    def test_ocr_auto_mode(self, tmp_path):
        pass

    # ⚠⚠⚠ 2026-10-22 删掉一段**死代码**（ruff F811 抓出来的）。
    #
    # 原来这里有**第二个** `test_extract_metadata_only`：
    #     @pytest.mark.skip(reason="需要 pymupdf (fitz) 依赖")
    #     def test_extract_metadata_only(self, tmp_path):
    #         pass
    #         ...（后面还跟着一整块永远到不了的 mock 代码）
    # ⇒ ⚠ **同名 ⇒ 后面的定义把前面这个覆盖掉了** ⇒ ⇒
    #   **这个占位桩从来没执行过**（连它的 `@pytest.mark.skip` 都没生效过）。
    # ⇒ ⚠ 而它的**函数体与函数名对不上**：名字说「只抽元数据」，
    #   身体里跑的却是 `ocr="auto"` ⇒ 它是**从别处复制来的残骸**。
    # ⇒ ⇒ 真正在跑的是下面那个同名判据（body 与名字一致，自己 mock 了 fitz）。
    #
    # ⚖ 处置：**删掉这个占位桩**，保留下面那个真判据 ——
    #   没有任何断言因此丢失（占位桩里 `pass` 之后全是死代码）。
    #
    # ⚠ 顺带记一笔**没做**的：上面那个 `test_ocr_auto_mode` 至今仍是一个
    #   `@pytest.mark.skip` + `pass` 的空壳 ⇒ 它**什么都不验**。
    #   ⛔ 那是另一笔账（要写就得给它真的断言），本轮不擅自做。

    def test_extract_metadata_only(self, tmp_path):
        """extract=['metadata'] should not require text processing."""
        pdf_path = tmp_path / "test.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")

        mock_doc = MagicMock()
        mock_doc.__len__ = lambda self: 1
        mock_doc.__iter__ = lambda self: iter([])
        mock_doc.metadata = {"title": "Test Paper", "author": "Test Author"}
        mock_doc.close = lambda: None

        mock_fitx = MagicMock()
        mock_fitx.open.return_value = mock_doc

        import sys
        with patch.dict(sys.modules, {"fitz": mock_fitx}):
            import importlib
            import skills.research.pdf_parser as pp
            importlib.reload(pp)
            result = pp.run(source="file_path", source_value=str(pdf_path), extract=["metadata"])
            assert isinstance(result, dict)
            assert result.get("pages_total") == 1


# ─── Graceful degradation ─────────────────────────────────────────────────


class TestGracefulDegradation:
    @pytest.mark.skip(reason="需要 pymupdf (fitz) 依赖")
    def test_missing_pymupdf(self):
        pass


# ─── 页码越界不许静默丢弃（2026-10-01 修） ────────────────────────────────
#
# 原来那一行是
#     page_indices = sorted(set(p for p in page_indices if 0 <= p < n_pages))
# 越界页被**静默丢掉**：`pages="50-60"` 打在一个 10 页 PDF 上 →
# pages_parsed=[] / text="" / **既没有 error 也没有 warning**。
#
# 后果特别坏：调用方（paper_review 就是其中之一）拿着空字符串继续往下走，
# 生成一份「基于空正文的 review」，而界面上什么异常都看不到。
# 「请求 50-60 页、这份 PDF 只有 10 页」是**调用方的错**，必须响亮说出来。


def _make_pdf(path, n_pages, lines_per_page=8):
    fitz = pytest.importorskip("fitz", reason="没装 PyMuPDF，造不了真 PDF")
    doc = fitz.open()
    for i in range(n_pages):
        page = doc.new_page()
        y = 80
        for j in range(lines_per_page):
            page.insert_text((60, y), f"page {i + 1} line {j} filler text",
                             fontsize=9, fontname="china-s")
            y += 16
    doc.save(str(path))
    doc.close()
    return path


class TestPageRangeOutOfBounds:
    def test_全部越界必须响亮失败(self, tmp_path):
        p = _make_pdf(tmp_path / "p10.pdf", 10)
        r = run(source="file_path", source_value=str(p),
                pages="50-60", extract=["text"])
        assert r.get("error"), "页码全越界却没报错 —— 调用方会拿空正文继续跑"
        assert "越界" in r["error"]
        assert r.get("pages_total") == 10, "报错时也要说清这份 PDF 到底多少页"
        assert r.get("pages_parsed") == []

    def test_部分越界可用但必须说清少了哪些页(self, tmp_path):
        p = _make_pdf(tmp_path / "p10.pdf", 10)
        r = run(source="file_path", source_value=str(p),
                pages="1-3,50-60", extract=["text"])
        assert r.get("pages_parsed") == [0, 1, 2]
        assert r.get("pages_dropped") == list(range(49, 60))
        assert r.get("warning"), "丢掉 11 页却一声不吭"
        assert "50" in r["warning"] and "60" in r["warning"]
        assert r.get("text"), "部分越界仍然要给可用的文本"

    def test_正常范围不受影响(self, tmp_path):
        p = _make_pdf(tmp_path / "p10.pdf", 10)
        r = run(source="file_path", source_value=str(p),
                pages="1-3", extract=["text"])
        assert not r.get("error")
        assert r.get("pages_parsed") == [0, 1, 2]
        assert not r.get("pages_dropped"), "没丢页就不该有这个键"
        assert not r.get("warning")

    def test_pages_all不受影响(self, tmp_path):
        p = _make_pdf(tmp_path / "p10.pdf", 10)
        r = run(source="file_path", source_value=str(p),
                pages="all", extract=["text"])
        assert not r.get("error")
        assert len(r["pages_parsed"]) == 10
