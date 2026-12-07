"""Tests for audio_transcribe skill."""
import pytest

from skills.media.audio_transcribe import (
    AudioTranscribeInput,
    AudioTranscribeOutput,
    transcribe,
    run,
    to_dict,
    from_dict,
)


class TestAudioTranscribe:
    def test_transcribe_text_format(self):
        """Test transcription with text format."""
        result = transcribe("test.mp3", output_format="text")
        assert "error" not in result
        assert "text" in result

    def test_transcribe_json_format(self):
        """Test transcription with JSON format."""
        result = transcribe("test.mp3", output_format="json")
        assert "error" not in result

    def test_transcribe_srt_format(self):
        """Test transcription with SRT format."""
        result = transcribe("test.mp3", output_format="srt")
        assert "error" not in result
        assert "text" in result

    def test_run_with_input(self):
        """Test run function with input dataclass."""
        inp = AudioTranscribeInput(audio_path="test.mp3")
        out = run(inp)
        assert isinstance(out, AudioTranscribeOutput)

    def test_to_dict(self):
        """Test serialization."""
        inp = AudioTranscribeInput(audio_path="test.mp3")
        out = run(inp)
        d = to_dict(out)
        assert isinstance(d, dict)

    def test_from_dict(self):
        """Test deserialization."""
        d = {"text": "test", "language": "en"}
        obj = from_dict(d)
        assert isinstance(obj, AudioTranscribeOutput)
