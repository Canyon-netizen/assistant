"""Tests for translation_glossary skill."""
import pytest
import json
import tempfile
from pathlib import Path
from skills.media.translation_glossary import (
    TranslationGlossaryInput,
    TranslationGlossaryOutput,
    _load_glossary,
    _build_glossary_hint,
    _check_terms,
    run,
)


class TestLoadGlossary:
    def test_load_inline_glossary(self):
        glossary = {"Research Scientist": "研究员", "AI": "人工智能"}
        result = _load_glossary(glossary=glossary)
        assert result["terms"] == glossary
        assert result["source"] == "inline"

    def test_load_from_file(self):
        # Create temp glossary file
        with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
            json.dump({"Test": "测试"}, f)
            temp_path = f.name

        try:
            result = _load_glossary(glossary_path=temp_path)
            assert result["terms"]["Test"] == "测试"
        finally:
            Path(temp_path).unlink()

    def test_load_nonexistent_file(self):
        result = _load_glossary(glossary_path="/nonexistent/path.json")
        assert result["terms"] == {}
        assert "warning" in result

    def test_load_nested_glossary(self):
        # Test {"en->zh": {...}} format
        with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
            json.dump({"en->zh": {"Test": "测试"}}, f)
            temp_path = f.name

        try:
            result = _load_glossary(glossary_path=temp_path)
            assert result["terms"]["Test"] == "测试"
        finally:
            Path(temp_path).unlink()


class TestBuildGlossaryHint:
    def test_build_hint_with_terms(self):
        terms = {"Test": "测试", "AI": "人工智能"}
        hint = _build_glossary_hint(terms)
        assert "MUST be translated as" in hint
        assert "Test" in hint

    def test_build_hint_empty(self):
        hint = _build_glossary_hint({})
        assert hint == ""


class TestCheckTerms:
    def test_check_terms_hit(self):
        source = "The Research Scientist works on AI."
        translated = "研究员研究人工智能。"
        terms = {"Research Scientist": "研究员", "AI": "人工智能"}
        result = _check_terms(source, translated, terms, enforce=False)
        assert result["term_hit_rate"] == 1.0

    def test_check_terms_miss(self):
        source = "The Research Scientist works on AI."
        translated = "研究员研究AI。"  # AI not translated
        terms = {"Research Scientist": "研究员", "AI": "人工智能"}
        result = _check_terms(source, translated, terms, enforce=True)
        assert result["term_hit_rate"] < 1.0

    def test_check_terms_enforce(self):
        source = "The Research Scientist works."
        translated = "The Research Scientist works."  # Not translated
        terms = {"Research Scientist": "研究员"}
        result = _check_terms(source, translated, terms, enforce=True)
        assert "研究员" in result["text"]

    def test_check_terms_source_not_present(self):
        source = "Hello world"
        translated = "你好世界"
        terms = {"Research Scientist": "研究员"}
        result = _check_terms(source, translated, terms, enforce=False)
        assert result["term_hit_rate"] == 1.0  # Not in source, not counted


class TestTranslationGlossaryRun:
    def test_run_empty_text(self):
        inp = TranslationGlossaryInput(text="", target_lang="zh")
        out = run(inp)
        assert out.result is None

    def test_run_no_llm(self):
        inp = TranslationGlossaryInput(text="Hello", target_lang="zh")
        out = run(inp)
        # Should fail without LLM
        assert out.result is None or "error" in out.metadata
