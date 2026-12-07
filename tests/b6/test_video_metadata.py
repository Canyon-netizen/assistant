"""Tests for video_metadata skill."""
import pytest

from skills.media.video_metadata import (
    VideoMetadataInput,
    VideoMetadataOutput,
    get_metadata,
    run,
    to_dict,
    from_dict,
)


class TestVideoMetadata:
    def test_get_metadata(self):
        """Test getting video metadata."""
        result = get_metadata("test.mp4")
        assert "error" not in result
        assert "filename" in result or "_mock" in result

    def test_get_metadata_with_streams(self):
        """Test getting metadata with streams info."""
        result = get_metadata("test.mp4", include_streams=True)
        assert "error" not in result

    def test_run_with_input(self):
        """Test run function with input dataclass."""
        inp = VideoMetadataInput(video_path="test.mp4")
        out = run(inp)
        assert isinstance(out, VideoMetadataOutput)

    def test_to_dict(self):
        """Test serialization."""
        inp = VideoMetadataInput(video_path="test.mp4")
        out = run(inp)
        d = to_dict(out)
        assert isinstance(d, dict)

    def test_from_dict(self):
        """Test deserialization."""
        d = {"filename": "test.mp4", "duration": 100.0}
        obj = from_dict(d)
        assert isinstance(obj, VideoMetadataOutput)
