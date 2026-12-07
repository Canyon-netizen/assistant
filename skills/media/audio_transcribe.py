"""audio_transcribe skill — 音频转文字（基于 Whisper）。"""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SKILL_NAME = "audio_transcribe"
SKILL_VERSION = "1.0.0"

# 支持的 Whisper 模型
WHISPER_MODELS = {"tiny", "base", "small", "medium", "large", "large-v2", "large-v3"}
DEFAULT_MODEL = "base"


def _has_whisper() -> bool:
    """检查 Whisper 是否可用。"""
    try:
        import whisper
        return True
    except ImportError:
        return False


@dataclass
class AudioTranscribeInput:
    audio_path: str
    model: str = DEFAULT_MODEL
    language: Optional[str] = None
    task: str = "transcribe"  # transcribe | translate
    output_format: str = "text"  # text | srt | vtt | json
    beam_size: int = 5
    best_of: int = 5


@dataclass
class AudioTranscribeOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def transcribe(
    audio_path: str,
    model: str = DEFAULT_MODEL,
    language: Optional[str] = None,
    task: str = "transcribe",
    output_format: str = "text",
    beam_size: int = 5,
    best_of: int = 5,
) -> Dict[str, Any]:
    """转录音频为文字。"""
    if not _has_whisper():
        return _mock_transcribe(audio_path, language)

    import whisper

    # 验证输入
    if not os.path.exists(audio_path):
        return {"error": f"文件不存在: {audio_path}"}

    # 验证模型
    if model not in WHISPER_MODELS:
        return {"error": f"不支持的模型: {model}，支持: {WHISPER_MODELS}"}

    # 加载模型
    try:
        whisper_model = whisper.load_model(model)
    except Exception as e:
        return {"error": f"加载模型失败: {e}"}

    # 执行转录
    try:
        result = whisper_model.transcribe(
            audio_path,
            language=language,
            task=task,
            beam_size=beam_size,
            best_of=best_of,
        )
    except Exception as e:
        return {"error": f"转录失败: {e}"}

    # 格式化输出
    if output_format == "text":
        text = result["text"].strip()
    elif output_format == "srt":
        text = _to_srt(result.get("segments", []))
    elif output_format == "vtt":
        text = _to_vtt(result.get("segments", []))
    elif output_format == "json":
        text = result
    else:
        text = result["text"].strip()

    return {
        "text": text if output_format != "json" else None,
        "segments": result.get("segments", []),
        "language": result.get("language"),
        "model": model,
        "duration": result.get("duration", 0),
    }


def _to_srt(segments: List[Dict]) -> str:
    """将 segments 转为 SRT 格式。"""
    lines = []
    for i, seg in enumerate(segments, 1):
        start = _format_timestamp(seg["start"])
        end = _format_timestamp(seg["end"])
        lines.append(f"{i}\n{start} --> {end}\n{seg['text'].strip()}\n")
    return "\n".join(lines)


def _to_vtt(segments: List[Dict]) -> str:
    """将 segments 转为 VTT 格式。"""
    lines = ["WEBVTT\n"]
    for seg in segments:
        start = _format_timestamp(seg["start"])
        end = _format_timestamp(seg["end"])
        lines.append(f"{start} --> {end}\n{seg['text'].strip()}\n")
    return "\n".join(lines)


def _format_timestamp(seconds: float) -> str:
    """格式化时间戳。"""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds % 1) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _mock_transcribe(audio_path: str, language: Optional[str]) -> Dict[str, Any]:
    """Mock 降级实现。"""
    return {
        "text": f"[Mock transcript for {os.path.basename(audio_path)}]",
        "segments": [
            {"start": 0.0, "end": 5.0, "text": "[Mock audio content]"}
        ],
        "language": language or "en",
        "model": "mock",
        "duration": 5.0,
        "_mock": True,
        "_warning": "Whisper not available, using mock data",
    }


def run(input_data: AudioTranscribeInput) -> AudioTranscribeOutput:
    """执行音频转录。"""
    result = transcribe(
        audio_path=input_data.audio_path,
        model=input_data.model,
        language=input_data.language,
        task=input_data.task,
        output_format=input_data.output_format,
        beam_size=input_data.beam_size,
        best_of=input_data.best_of,
    )
    if "error" in result:
        return AudioTranscribeOutput(result=None, metadata=result)
    return AudioTranscribeOutput(result=result, metadata={})


def to_dict(obj: AudioTranscribeOutput) -> Dict[str, Any]:
    """Serialize to dict."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> AudioTranscribeOutput:
    """Deserialize from dict."""
    if "error" in data:
        return AudioTranscribeOutput(result=None, metadata=data)
    return AudioTranscribeOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("audio_transcribe", lambda inp: to_dict(run(inp)))
