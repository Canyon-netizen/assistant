"""Tests for translate skill."""
import pytest
from unittest.mock import MagicMock
from skills.media.translate import (
    TranslateInput,
    TranslateOutput,
    _mask,
    _restore,
    run,
)


class TestMaskRestore:
    def test_mask_placeholders(self):
        text = "Hello {name}, your order is ready."
        masked, spans = _mask(text)
        assert "[[PH_" in masked
        assert "{name}" in spans.values()

    def test_mask_urls(self):
        text = "See https://example.com for details."
        masked, spans = _mask(text)
        assert "[[PH_" in masked
        assert "https://example.com" in spans.values()

    def test_mask_emails(self):
        text = "Contact test@example.com please."
        masked, spans = _mask(text)
        assert "test@example.com" in spans.values()

    def test_mask_order_id(self):
        text = "Order A-12345 is ready."
        masked, spans = _mask(text)
        assert "A-12345" in spans.values()

    def test_restore(self):
        text = "Hello [[PH_0]]!"
        spans = {"[[PH_0]]": "World"}
        restored, lost = _restore(text, spans)
        assert "World" in restored
        assert lost == []

    def test_lost_tokens(self):
        text = "Hello World!"
        spans = {"[[PH_0]]": "Missing"}
        restored, lost = _restore(text, spans)
        assert lost == ["[[PH_0]]"]


class TestTranslateRun:
    def test_run_empty_text(self):
        inp = TranslateInput(text="", target_lang="zh")
        out = run(inp)
        assert out.result is None
        assert "error" in out.metadata

    def test_run_no_llm(self):
        inp = TranslateInput(text="Hello", target_lang="zh")
        out = run(inp)
        # Should fail without LLM
        assert out.result is None or "error" in out.metadata


class TestTranslatePreserveSignature:
    def test_preserve_signature(self):
        text = "Hello\n--\nBest regards, John"
        masked, spans = _mask(text, preserve_signature=True)
        assert "[[PH_" in masked
