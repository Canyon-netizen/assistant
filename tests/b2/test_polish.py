"""Tests for polish skill."""
import pytest
from skills.media.polish import (
    PolishInput,
    PolishOutput,
    _scan,
    apply_fixes,
    polish,
    run,
)


class TestPolishScan:
    def test_verbose_phrases(self):
        text = "In order to proceed, please advise."
        issues = _scan(text, ["verbose"], 35)
        assert len(issues) == 1
        assert issues[0]["type"] == "verbose"
        assert "in order to" in issues[0]["found"].lower()

    def test_passive_voice(self):
        text = "The document was sent by the team."
        issues = _scan(text, ["passive"], 35)
        assert len(issues) == 1
        assert issues[0]["type"] == "passive"

    def test_repeated_word(self):
        text = "The the document is ready."
        issues = _scan(text, ["repeated_word"], 35)
        assert len(issues) == 1
        assert issues[0]["type"] == "repeated_word"

    def test_long_sentence(self):
        # Create a sentence with more than 35 words
        text = "This is a very long sentence that goes on and on with many many words to test the functionality of the detection mechanism for sentences that are too long and should be flagged as issues in the polishing process."
        issues = _scan(text, ["long_sentence"], 35)
        assert len(issues) >= 1
        assert issues[0]["type"] == "long_sentence"

    def test_clean_text_no_issues(self):
        text = "Thanks for the update. I will review it today."
        issues = _scan(text, ["verbose", "passive", "long_sentence", "repeated_word"], 35)
        assert len(issues) == 0


class TestPolishApplyFixes:
    def test_apply_verbose_fixes(self):
        text = "In order to help, please be advised that."
        result = apply_fixes(text, ["verbose"])
        assert "In order to" not in result
        assert "to help" in result

    def test_apply_repeated_word_fixes(self):
        text = "The the cat sat on the mat."
        result = apply_fixes(text, ["repeated_word"])
        assert "The the" not in result

    def test_multiple_fixes(self):
        text = "In order to to to proceed."
        result = apply_fixes(text, ["verbose", "repeated_word"])
        assert "In order to" not in result


class TestPolishRun:
    def test_run_with_text(self):
        inp = PolishInput(text="In order to proceed.")
        out = run(inp)
        assert out.result is not None
        assert out.result["issue_count"] > 0
        assert out.result["score"] < 100

    def test_run_with_apply(self):
        inp = PolishInput(text="In order to proceed.", apply=True)
        out = run(inp)
        assert out.result is not None
        assert "polished" in out.result
        assert "In order to" not in out.result["polished"]

    def test_run_empty_text(self):
        inp = PolishInput(text="")
        out = run(inp)
        assert out.result is None
        assert "error" in out.metadata

    def test_run_clean_text(self):
        inp = PolishInput(text="Thanks for the update.")
        out = run(inp)
        assert out.result is not None
        assert out.result["issue_count"] == 0
        assert out.result["score"] == 100


class TestPolishEdgeCases:
    def test_custom_checks(self):
        text = "In order to proceed."
        inp = PolishInput(text=text, checks=["verbose"])
        out = run(inp)
        assert out.result["issue_count"] == 1

    def test_max_sentence_words(self):
        # A clean short sentence that should pass
        short_text = "Thanks for the update. I will review it today."
        inp = PolishInput(text=short_text, max_sentence_words=35)
        out = run(inp)
        assert out.result["issue_count"] == 0
