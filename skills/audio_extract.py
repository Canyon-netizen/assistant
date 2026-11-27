"""audio_extract skill — 从视频中提取音频（基于 ffmpeg）。"""
from __future__ import annotations

import json
import os
import subprocess
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)

SKILL_NAME = "audio_extract"
SKILL_VERSION = "1.0.0"

# 支持的音频格式
SUPPORTED_AUDIO_FORMATS = {"mp3", "wav", "aac", "ogg", "flac", "m4a"}
DEFAULT_FORMAT = "mp3"
DEFAULT_BITRATE = "192k"


def _has_ffmpeg() -> bool:
    """检查 ffmpeg 是否可用。"""
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=5)
        return True
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


@dataclass
class AudioExtractInput:
    video_path: str
    output_format: str = DEFAULT_FORMAT
    audio_codec: Optional[str] = None
    bitrate: str = DEFAULT_BITRATE
    sample_rate: Optional[int] = None
    output_path: Optional[str] = None


@dataclass
class AudioExtractOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def extract(
    video_path: str,
    output_format: str = DEFAULT_FORMAT,
    audio_codec: Optional[str] = None,
    bitrate: str = DEFAULT_BITRATE,
    sample_rate: Optional[int] = None,
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """从视频中提取音频。

    ⚠ 2026-10-01：`output_path` 之前在 `AudioExtractInput` 上声明了，
    yaml 的 input_schema 也写了契约（"auto-generated if not specified"），
    但 `run()` 没往下传、`extract()` 也没有这个参数 —— 函数内部反而另起了一个
    同名局部变量 `output_path = os.path.join(".", ...)` 把它盖掉，于是传了等于
    没传，产物恒定落在当前工作目录，返回的 `output_path` 也是 CWD 那个位置。
    声明一个不兑现的字段比不声明更糟：调用方会以为产物在它指定的位置，
    然后在那个位置找不到文件。
    """
    if not _has_ffmpeg():
        return _mock_extract(video_path, output_format, output_path)

    # 验证输入
    if not os.path.exists(video_path):
        return {"error": f"文件不存在: {video_path}"}

    # 验证输出格式
    fmt = output_format.lower()
    if fmt not in SUPPORTED_AUDIO_FORMATS:
        return {"error": f"不支持的格式: {output_format}，支持: {SUPPORTED_AUDIO_FORMATS}"}

    # 构建输出路径
    base, _ = os.path.splitext(os.path.basename(video_path))
    if output_path:
        # 调用方指定了位置就照办。父目录顺手建出来 ——
        # 「输出恒落 CWD」时 CWD 一定存在，所以这条分支从没被走到过；
        # 一旦开始尊重调用方，路径带不存在的目录就会从「静默丢弃」变成「保存失败」。
        try:
            父目录 = os.path.dirname(os.path.abspath(output_path))
            if 父目录:
                os.makedirs(父目录, exist_ok=True)
        except (OSError, TypeError, ValueError) as e:
            return {"error": f"无法创建输出目录: {e}"}
    else:
        output_path = os.path.join(".", f"{base}_audio.{fmt}")

    # 构建 ffmpeg 命令
    cmd = ["ffmpeg", "-i", video_path, "-y"]
    if audio_codec:
        cmd.extend(["-acodec", audio_codec])
    else:
        # 根据格式选择默认编码
        if fmt == "mp3":
            cmd.extend(["-acodec", "libmp3lame"])
        elif fmt == "aac":
            cmd.extend(["-acodec", "aac"])
        elif fmt == "ogg":
            cmd.extend(["-acodec", "libvorbis"])
        elif fmt == "flac":
            cmd.extend(["-acodec", "flac"])
        else:
            cmd.extend(["-acodec", "pcm_s16le"])

    cmd.extend(["-b:a", bitrate])

    if sample_rate:
        cmd.extend(["-ar", str(sample_rate)])

    cmd.append(output_path)

    # 执行
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode != 0:
            return {"error": f"ffmpeg 失败: {result.stderr}"}
    except subprocess.TimeoutExpired:
        return {"error": "ffmpeg 超时"}
    except Exception as e:
        return {"error": f"执行失败: {e}"}

    # 获取音频信息
    audio_info = _get_audio_info(output_path)

    return {
        "output_path": output_path,
        "video_path": video_path,
        "format": fmt,
        "bitrate": bitrate,
        "sample_rate": sample_rate or audio_info.get("sample_rate"),
        "duration": audio_info.get("duration"),
    }


def _get_audio_info(audio_path: str) -> Dict[str, Any]:
    """获取音频信息。"""
    try:
        cmd = ["ffprobe", "-v", "quiet", "-print_format", "json",
               "-show_format", "-show_streams", audio_path]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            data = json.loads(result.stdout)
            for stream in data.get("streams", []):
                if stream.get("codec_type") == "audio":
                    return {
                        "sample_rate": int(stream.get("sample_rate", 0)),
                        "duration": float(data.get("format", {}).get("duration", 0)),
                    }
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError, TypeError) as _exc:
        logger.debug("Ignored error in skills/audio_extract.py:156: %s", _exc)
    return {}


def _mock_extract(
    video_path: str,
    output_format: str,
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Mock 降级实现。"""
    fmt = output_format.lower()
    if fmt not in SUPPORTED_AUDIO_FORMATS:
        return {"error": f"不支持的格式: {output_format}"}

    base, _ = os.path.splitext(os.path.basename(video_path))
    return {
        # 调用方指定了 output_path 就照着报，不指定才编一个 mock 名字。
        # 降级本身由 _mock / _warning 说明，不需要靠路径长相暗示。
        "output_path": output_path or f"mock_{base}_audio.{fmt}",
        "video_path": video_path,
        "format": fmt,
        "bitrate": "192k",
        "sample_rate": 44100,
        "duration": 120.5,
        "_mock": True,
        "_warning": "ffmpeg not available, using mock data",
    }


def run(input_data: AudioExtractInput) -> AudioExtractOutput:
    """执行音频提取。"""
    result = extract(
        video_path=input_data.video_path,
        output_format=input_data.output_format,
        audio_codec=input_data.audio_codec,
        bitrate=input_data.bitrate,
        sample_rate=input_data.sample_rate,
        output_path=input_data.output_path,
    )
    if "error" in result:
        return AudioExtractOutput(result=None, metadata=result)
    return AudioExtractOutput(result=result, metadata={})


def to_dict(obj: AudioExtractOutput) -> Dict[str, Any]:
    """Serialize to dict."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> AudioExtractOutput:
    """Deserialize from dict."""
    if "error" in data:
        return AudioExtractOutput(result=None, metadata=data)
    return AudioExtractOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("audio_extract", lambda inp: to_dict(run(inp)))
