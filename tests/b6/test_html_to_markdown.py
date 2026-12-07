"""Tests for html_to_markdown skill."""
import pytest

from skills.research.html_to_markdown import (
    HtmlToMarkdownInput,
    HtmlToMarkdownOutput,
    convert,
    run,
    to_dict,
    from_dict,
)


class TestHtmlToMarkdown:
    def test_convert_heading(self):
        """Test converting heading."""
        result = convert("<h1>Hello</h1>")
        assert "error" not in result
        assert "markdown" in result

    def test_convert_bold(self):
        """Test converting bold text."""
        result = convert("<strong>bold</strong>")
        assert "error" not in result
        assert "bold" in result["markdown"]

    def test_convert_link(self):
        """Test converting link."""
        result = convert('<a href="https://example.com">link</a>')
        assert "error" not in result
        assert "markdown" in result

    def test_convert_code(self):
        """Test converting code block."""
        result = convert("<pre><code>print('hello')</code></pre>")
        assert "error" not in result
        assert "markdown" in result

    def test_run_with_input(self):
        """Test run function with input dataclass."""
        inp = HtmlToMarkdownInput(html_text="<h1>Test</h1>")
        out = run(inp)
        assert isinstance(out, HtmlToMarkdownOutput)

    def test_to_dict(self):
        """Test serialization."""
        inp = HtmlToMarkdownInput(html_text="<h1>Test</h1>")
        out = run(inp)
        d = to_dict(out)
        assert isinstance(d, dict)

    def test_from_dict(self):
        """Test deserialization."""
        d = {"markdown": "# Test", "engine": "simple"}
        obj = from_dict(d)
        assert isinstance(obj, HtmlToMarkdownOutput)
