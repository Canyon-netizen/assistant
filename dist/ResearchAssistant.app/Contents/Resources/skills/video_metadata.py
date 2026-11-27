"""video_metadata skill — 视频元数据提取。"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

SKILL_NAME = "video_metadata"
SKILL_VERSION = "1.0.0"


def _has_ffprobe() -> bool:
    """检查 ffprobe 是否可用。"""
    try:
        subprocess.run(["ffprobe", "-version"], capture_output=True, timeout=5)
        return True
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


@dataclass
class VideoMetadataInput:
    video_path: str
    include_streams: bool = False


@dataclass
class VideoMetadataOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def get_metadata(video_path: str, include_streams: bool = False) -> Dict[str, Any]:
    """提取视频元数据。"""
    if not _has_ffprobe():
        return _mock_metadata(video_path)

    # 验证输入
    if not os.path.exists(video_path):
        return {"error": f"文件不存在: {video_path}"}

    # 执行 ffprobe
    cmd = ["ffprobe", "-v", "quiet", "-print_format", "json"]
    if include_streams:
        cmd.extend(["-show_format", "-show_streams"])
    else:
        cmd.extend(["-show_format"])
    cmd.append(video_path)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            return {"error": f"ffprobe 失败: {result.stderr}"}
    except subprocess.TimeoutExpired:
        return {"error": "ffprobe 超时"}
    except Exception as e:
        return {"error": f"执行失败: {e}"}

    import json
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"error": "无法解析 ffprobe 输出"}

    # 提取关键信息
    fmt = data.get("format", {})
    streams = data.get("streams", [])

    video_stream = None
    audio_stream = None
    for s in streams:
        if s.get("codec_type") == "video":
            video_stream = s
        elif s.get("codec_type") == "audio":
            audio_stream = s

    metadata = {
        "filename": fmt.get("filename"),
        "format_name": fmt.get("format_name"),
        "duration": float(fmt.get("duration", 0)),
        "size": int(fmt.get("size", 0)),
        "bit_rate": int(fmt.get("bit_rate", 0)),
    }

    if video_stream:
        metadata["video"] = {
            "codec": video_stream.get("codec_name"),
            "width": video_stream.get("width"),
            "height": video_stream.get("height"),
            "fps": _parse_fps(video_stream.get("r_frame_rate", "0/1")),
            "bit_rate": video_stream.get("bit_rate"),
        }

    if audio_stream:
        metadata["audio"] = {
            "codec": audio_stream.get("codec_name"),
            "sample_rate": audio_stream.get("sample_rate"),
            "channels": audio_stream.get("channels"),
            "bit_rate": audio_stream.get("bit_rate"),
        }

    if include_streams:
        metadata["streams"] = streams

    return metadata


def _parse_fps(fps_str: str) -> Optional[float]:
    """解析帧率字符串。"""
    try:
        if "/" in fps_str:
            num, den = fps_str.split("/")
            return float(num) / float(den)
        return float(fps_str)
    except (ValueError, ZeroDivisionError):
        return None


def _mock_metadata(video_path: str) -> Dict[str, Any]:
    """Mock 降级实现。"""
    return {
        "filename": os.path.basename(video_path),
        "format_name": "mp4",
        "duration": 180.5,
        "size": 52428800,
        "bit_rate": 2000000,
        "video": {
            "codec": "h264",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "bit_rate": 1800000,
        },
        "audio": {
            "codec": "aac",
            "sample_rate": 48000,
            "channels": 2,
            "bit_rate": 128000,
        },
        "_mock": True,
        "_warning": "ffprobe not available, using mock data",
    }


def run(input_data: VideoMetadataInput) -> VideoMetadataOutput:
    """执行元数据提取。"""
    result = get_metadata(input_data.video_path, input_data.include_streams)
    if "error" in result:
        return VideoMetadataOutput(result=None, metadata=result)
    return VideoMetadataOutput(result=result, metadata={})


def to_dict(obj: VideoMetadataOutput) -> Dict[str, Any]:
    """Serialize to dict."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> VideoMetadataOutput:
    """Deserialize from dict."""
    if "error" in data:
        return VideoMetadataOutput(result=None, metadata=data)
    return VideoMetadataOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("video_metadata", lambda inp: to_dict(run(inp)))
