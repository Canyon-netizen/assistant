"""pytest tests for PDF OCR engine (B-003-2)."""
from __future__ import annotations

import pytest
from unittest.mock import patch
from skills.research.pdf_parser import _detect_ocr_engines, _OCR_INSTALL_HINT


class TestDetectOcrEngines:
    """Test engine detection — patch shutil.which at call site."""

    def _call_with_which(self, ocrmypdf_result, tesseract_result, pytesseract_exists):
        import shutil
        orig_which = shutil.which

        def fake_which(cmd):
            if cmd == "ocrmypdf":
                return "/usr/bin/ocrmypdf" if ocrmypdf_result else None
            if cmd == "tesseract":
                return "/usr/bin/tesseract" if tesseract_result else None
            return None

        shutil.which = fake_which
        # Mock pytesseract import by patching in the pdf_parser module's scope
        import sys
        if pytesseract_exists:
            # Simulate: pytesseract IS importable
            mock_mod = type(sys)("pytesseract")
            sys.modules["pytesseract"] = mock_mod
        else:
            # Simulate: pytesseract NOT importable
            sys.modules.pop("pytesseract", None)

        try:
            result = _detect_ocr_engines()
        finally:
            shutil.which = orig_which
            if pytesseract_exists:
                sys.modules.pop("pytesseract", None)
        return result

    def test_ocrmypdf_preferred_when_available(self):
        result = self._call_with_which(ocrmypdf_result=True, tesseract_result=True, pytesseract_exists=True)
        assert result["preferred"] == "ocrmypdf"
        assert result["ocrmypdf"] is True

    def test_pytesseract_fallback_when_ocrmypdf_absent(self):
        result = self._call_with_which(ocrmypdf_result=False, tesseract_result=True, pytesseract_exists=True)
        assert result["preferred"] == "pytesseract"
        assert result["ocrmypdf"] is False
        assert result["tesseract"] is True

    def test_no_engine_when_ocrmypdf_and_tesseract_absent(self):
        result = self._call_with_which(ocrmypdf_result=False, tesseract_result=False, pytesseract_exists=False)
        assert result["preferred"] is None
        assert result["ocrmypdf"] is False
        assert result["tesseract"] is False

    def test_pytesseract_not_preferred_if_module_missing(self):
        result = self._call_with_which(ocrmypdf_result=False, tesseract_result=True, pytesseract_exists=False)
        assert result["preferred"] is None

    def test_install_hint_mentions_both_engines(self):
        assert "ocrmypdf" in _OCR_INSTALL_HINT
        assert "tesseract" in _OCR_INSTALL_HINT
        assert "brew install" in _OCR_INSTALL_HINT


class TestOcrPageTextsError:
    def test_raises_with_install_hint_when_no_engine(self):
        from skills.research.pdf_parser import _ocr_page_texts
        engines_no_engine = {
            "ocrmypdf": False,
            "tesseract": False,
            "pytesseract_module": False,
            "preferred": None,
        }
        with pytest.raises(RuntimeError) as exc_info:
            _ocr_page_texts(b"fake pdf bytes", [0], engines_no_engine)
        assert "ocrmypdf" in str(exc_info.value) or "tesseract" in str(exc_info.value)

    def test_raises_when_wrong_engine(self):
        from skills.research.pdf_parser import _ocr_page_texts
        engines_wrong = {
            "preferred": "ocrmypdf",  # We only support pytesseract in this step
            "ocrmypdf": True,
            "tesseract": False,
            "pytesseract_module": False,
        }
        with pytest.raises(RuntimeError):
            _ocr_page_texts(b"fake pdf bytes", [0], engines_wrong)
