"""Tests for markdown_render skill."""
import pytest

from skills.research.markdown_render import (
    MarkdownRenderInput,
    MarkdownRenderOutput,
    render,
    run,
    to_dict,
    from_dict,
)


class TestMarkdownRender:
    def test_render_heading(self):
        """Test rendering heading."""
        result = render("# Hello World")
        assert "error" not in result
        assert "html" in result
        assert "h1" in result["html"].lower() or "Hello" in result["html"]

    def test_render_bold(self):
        """Test rendering bold text."""
        result = render("**bold**")
        assert "error" not in result
        assert "strong" in result["html"] or "bold" in result["html"]

    def test_render_link(self):
        """Test rendering link."""
        result = render("[link](https://example.com)")
        assert "error" not in result
        assert "html" in result

    def test_render_code(self):
        """Test rendering code block."""
        result = render("```python\nprint('hello')\n```")
        assert "error" not in result
        assert "html" in result

    def test_run_with_input(self):
        """Test run function with input dataclass."""
        inp = MarkdownRenderInput(markdown_text="# Test")
        out = run(inp)
        assert isinstance(out, MarkdownRenderOutput)

    def test_to_dict(self):
        """Test serialization."""
        inp = MarkdownRenderInput(markdown_text="# Test")
        out = run(inp)
        d = to_dict(out)
        assert isinstance(d, dict)

    def test_from_dict(self):
        """Test deserialization."""
        d = {"html": "<h1>Test</h1>", "engine": "simple"}
        obj = from_dict(d)
        assert isinstance(obj, MarkdownRenderOutput)
