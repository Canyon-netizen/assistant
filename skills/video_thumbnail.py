"""video_thumbnail skill — 视频缩略图生成。"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

SKILL_NAME = "video_thumbnail"
SKILL_VERSION = "1.0.0"

DEFAULT_TIME = "00:00:01"  # 默认提取第1秒


def _has_ffmpeg() -> bool:
    """检查 ffmpeg 是否可用。"""
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=5)
        return True
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


@dataclass
class VideoThumbnailInput:
    video_path: str
    time: str = DEFAULT_TIME
    width: Optional[int] = None
    height: Optional[int] = None
    output_path: Optional[str] = None
    format: str = "jpg"


@dataclass
class VideoThumbnailOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def generate_thumbnail(
    video_path: str,
    time: str = DEFAULT_TIME,
    width: Optional[int] = None,
    height: Optional[int] = None,
    format: str = "jpg",
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """生成视频缩略图。"""
    if not _has_ffmpeg():
        return _mock_thumbnail(video_path, time, format, output_path)

    # 验证输入
    if not os.path.exists(video_path):
        return {"error": f"文件不存在: {video_path}"}

    # 验证格式
    fmt = format.lower()
    if fmt not in ("jpg", "jpeg", "png", "webp"):
        return {"error": f"不支持的格式: {format}"}

    # 构建输出路径
    base, _ = os.path.splitext(os.path.basename(video_path))
    if output_path:
        # 调用方指定了位置就照办。父目录顺手建出来 ——
        # 「输出恒落 CWD」时 CWD 一定存在，所以从没暴露过这个问题；
        # 一旦开始尊重调用方，路径带不存在的目录就会从「静默丢弃」变成「保存失败」。
        try:
            父目录 = os.path.dirname(os.path.abspath(output_path))
            if 父目录:
                os.makedirs(父目录, exist_ok=True)
        except (OSError, TypeError, ValueError) as e:
            return {"error": f"无法创建输出目录: {e}"}
    else:
        output_path = os.path.join(".", f"{base}_thumb.{fmt}")

    # 构建 ffmpeg 命令
    cmd = [
        "ffmpeg", "-y", "-ss", time, "-i", video_path,
        "-vframes", "1",
    ]

    if width or height:
        scale = f"{width or -1}:{height or -1}"
        cmd.extend(["-vf", f"scale={scale}"])

    cmd.append(output_path)

    # 执行
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode != 0:
            return {"error": f"ffmpeg 失败: {result.stderr}"}
    except subprocess.TimeoutExpired:
        return {"error": "ffmpeg 超时"}
    except Exception as e:
        return {"error": f"执行失败: {e}"}

    # 获取缩略图信息
    size = os.path.getsize(output_path) if os.path.exists(output_path) else 0

    return {
        "output_path": output_path,
        "video_path": video_path,
        "time": time,
        "width": width,
        "height": height,
        "format": fmt,
        "size": size,
    }


def _mock_thumbnail(
    video_path: str,
    time: str,
    format: str,
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Mock 降级实现。"""
    base, _ = os.path.splitext(os.path.basename(video_path))
    return {
        # 调用方指定了 output_path 就照着报，不指定才编一个 mock 名字。
        # 降级本身由 _mock / _warning 说明，不需要靠路径长相暗示。
        "output_path": output_path or f"mock_{base}_thumb.{format}",
        "video_path": video_path,
        "time": time,
        "width": 320,
        "height": 180,
        "format": format,
        "size": 0,
        "_mock": True,
        "_warning": "ffmpeg not available, using mock data",
    }


def run(input_data: VideoThumbnailInput) -> VideoThumbnailOutput:
    """执行缩略图生成。"""
    result = generate_thumbnail(
        video_path=input_data.video_path,
        time=input_data.time,
        width=input_data.width,
        height=input_data.height,
        format=input_data.format,
        output_path=input_data.output_path,
    )
    if "error" in result:
        return VideoThumbnailOutput(result=None, metadata=result)
    return VideoThumbnailOutput(result=result, metadata={})


def to_dict(obj: VideoThumbnailOutput) -> Dict[str, Any]:
    """Serialize to dict."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> VideoThumbnailOutput:
    """Deserialize from dict."""
    if "error" in data:
        return VideoThumbnailOutput(result=None, metadata=data)
    return VideoThumbnailOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("video_thumbnail", lambda inp: to_dict(run(inp)))
