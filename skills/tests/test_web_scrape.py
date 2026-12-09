"""Tests for web_scrape skill."""
from __future__ import annotations

import pytest

from skills.network.web_scrape import (
    WebScrapeInput, WebScrapeOutput,
    html_to_text, html_to_markdown, _fallback_text,
    _fetch_static, run, to_dict, from_dict,
)


HTML_WITH_SCRIPT = """
<html><head><script>alert('bad');</script></head>
<body><p>Hello World</p><nav>Nav</nav></body></html>
"""

HTML_TABLE = """
<html><body>
<table><tr><td>A</td><td>B</td></tr></table>
<p>Paragraph text here</p>
</body></html>
"""


class TestFallbackText:
    def test_removes_scripts(self):
        result = _fallback_text(HTML_WITH_SCRIPT)
        assert "alert" not in result
        assert "Hello" in result

    def test_preserves_paragraphs(self):
        result = _fallback_text("<p>Para1</p><p>Para2</p>")
        assert "Para1" in result
        assert "Para2" in result

    def test_unescapes_entities(self):
        result = _fallback_text("<p>Hello&nbsp;World</p>")
        assert "Hello World" in result


class TestHtmlToText:
    def test_returns_string(self):
        result = html_to_text("<p>Test</p>", extract_main=False)
        assert isinstance(result, str)

    def test_extract_main_false_skips_trafilatura(self):
        result = html_to_text(HTML_WITH_SCRIPT, extract_main=False)
        assert "Hello" in result


class TestHtmlToMarkdown:
    def test_returns_string(self):
        result = html_to_markdown("<p>Test</p>", extract_main=False)
        assert isinstance(result, str)


class TestRun:
    def test_rejects_invalid_url(self):
        inp = WebScrapeInput(url="ftp://invalid.com")
        with pytest.raises(ValueError, match="http"):
            run(inp)

    def test_returns_web_scrape_output(self, monkeypatch):
        # Mock the network call so test doesn't depend on external connectivity
        monkeypatch.setattr(
            "skills.network.web_scrape._fetch_static",
            lambda url, timeout_ms: {
                "status": 200, "final_url": url,
                "html": "<html><body><p>Test content here for scraping</p></body></html>",
            },
        )
        monkeypatch.setattr(
            "skills.network.web_scrape.html_to_text",
            lambda html, extract_main=True: "Test content here for scraping",
        )
        inp = WebScrapeInput(url="https://example.com", return_format="text", timeout_ms=5000)
        out = run(inp)
        assert isinstance(out, WebScrapeOutput)
        assert out.url == "https://example.com"


class TestSerialization:
    def test_to_dict(self):
        obj = WebScrapeOutput(url="https://example.com", title="Example", status=200, text="hello", elapsed_ms=100)
        d = to_dict(obj)
        assert d["url"] == "https://example.com"
        assert d["title"] == "Example"

    def test_from_dict(self):
        d = {"url": "https://example.com", "title": "Example", "status": 200, "text": "hello", "elapsed_ms": 100}
        obj = from_dict(d)
        assert obj.url == "https://example.com"
