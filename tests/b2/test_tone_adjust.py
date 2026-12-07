"""Tests for tone_adjust skill."""
import pytest
from skills.media.tone_adjust import (
    ToneAdjustInput,
    ToneAdjustOutput,
    TONE_PRESETS,
    adjust_tone,
    run,
)


class TestTonePresets:
    def test_formal_preset(self):
        assert "formal" in TONE_PRESETS
        assert len(TONE_PRESETS["formal"]) > 0

    def test_neutral_preset(self):
        assert "neutral" in TONE_PRESETS
        assert len(TONE_PRESETS["neutral"]) > 0

    def test_casual_preset(self):
        assert "casual" in TONE_PRESETS
        assert len(TONE_PRESETS["casual"]) > 0


class TestAdjustTone:
    def test_formal_tone(self):
        text = "Hi Ann, Thanks for the update. Can you reply ASAP?"
        result = adjust_tone(text, "formal")
        assert result["tone"] == "formal"
        assert "Dear" in result["polished"]
        assert "ASAP" not in result["polished"]
        assert len(result["ops"]) > 0

    def test_casual_tone(self):
        text = "Dear Ann, I would like to confirm the meeting. Best regards"
        result = adjust_tone(text, "casual")
        assert result["tone"] == "casual"
        assert "Hi" in result["polished"]
        assert "Cheers" in result["polished"]

    def test_unknown_tone(self):
        text = "Hello"
        result = adjust_tone(text, "unknown")
        assert "error" in result

    def test_no_matching_rules(self):
        text = "Hello world"
        result = adjust_tone(text, "formal")
        assert result["tone"] == "formal"
        assert result["ops"] == []

    def test_signature_protected(self):
        text = "Hi there.\n--\nBest regards"
        result = adjust_tone(text, "casual", keep_signature=True)
        assert "--" in result["polished"]
        assert "Best regards" in result["polished"]


class TestToneAdjustRun:
    def test_run_with_tone(self):
        inp = ToneAdjustInput(text="Hi Ann, Thanks.", tone="formal")
        out = run(inp)
        assert out.result is not None
        assert out.result["tone"] == "formal"

    def test_run_without_tone(self):
        inp = ToneAdjustInput(text="In order to help.")
        out = run(inp)
        # Falls back to polish
        assert out.result is not None
        assert "issue_count" in out.result

    def test_run_empty_text(self):
        inp = ToneAdjustInput(text="")
        out = run(inp)
        assert out.result is None


class TestToneDiff:
    def test_diff_generated(self):
        text = "Hi Ann"
        result = adjust_tone(text, "formal")
        assert "diff" in result
        assert "before" in result["diff"]
