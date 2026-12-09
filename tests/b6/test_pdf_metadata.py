"""Tests for pdf_metadata skill.

⚠ 2026-10-01（A6）本文件的三条用例被改写过：旧用例断言的是「拿不到元数据时
返回一个 page_count=10 / file_size=1MB 的 mock 字典」，而那两个字段全是编的，
且 `_warning` 键匹配不上 workflows/engine.py 的 _ERROR_KEYS（精确匹配），
于是一个根本不存在的文件被引擎判成 ok。依赖缺失现在一律返回顶层 error。
完整契约见 skills/tests/test_pdf_metadata_honesty.py。
"""
import pytest

from skills.media.pdf_metadata import (
    PdfMetadataInput,
    PdfMetadataOutput,
    get_metadata,
    run,
    to_dict,
    from_dict,
)


class TestPdfMetadata:
    def test_get_metadata(self, tmp_path):
        """Test getting PDF metadata."""
        missing = str(tmp_path / "test.pdf")
        result = get_metadata(missing)
        assert "error" in result
        # 拿不到就必须说拿不到，不能编一套字段出来
        assert "page_count" not in result
        assert "_mock" not in result

    def test_get_metadata_with_outline(self, tmp_path):
        """Test getting metadata with outline."""
        result = get_metadata(str(tmp_path / "test.pdf"), include_outline=True)
        assert "error" in result

    def test_run_with_input(self, tmp_path):
        """Test run function with input dataclass."""
        inp = PdfMetadataInput(pdf_path=str(tmp_path / "test.pdf"))
        out = run(inp)
        # 必须是 dict：工作流引擎的 _result_error_signals 只看 dict
        assert isinstance(out, dict)
        assert "error" in out

    def test_to_dict(self, tmp_path):
        """Test serialization."""
        inp = PdfMetadataInput(pdf_path=str(tmp_path / "test.pdf"))
        out = run(inp)
        d = to_dict(out)
        assert isinstance(d, dict)

    def test_from_dict(self):
        """Test deserialization."""
        d = {"page_count": 10, "title": "Test"}
        obj = from_dict(d)
        assert isinstance(obj, PdfMetadataOutput)
