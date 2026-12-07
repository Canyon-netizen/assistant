"""image_resize skill — 图片缩放（基于 PIL）。"""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

SKILL_NAME = "image_resize"
SKILL_VERSION = "1.0.0"

# 支持的插值算法
INTERPOLATION_MAP = {
    "nearest": 0,      # NEAREST
    "bilinear": 2,     # BILINEAR
    "bicubic": 3,      # BICUBIC
    "lanczos": 5,      # LANCZOS
    "box": 4,          # BOX
    "hamming": 2,      # BILINEAR (近似)
}

# 默认输出目录
DEFAULT_OUTPUT_DIR = "."


def _has_pil() -> bool:
    """检查 PIL 是否可用。"""
    try:
        from PIL import Image
        return True
    except ImportError:
        return False


@dataclass
class ImageResizeInput:
    input_path: str
    width: Optional[int] = None
    height: Optional[int] = None
    scale: Optional[float] = None
    interpolation: str = "lanczos"
    output_path: Optional[str] = None
    maintain_aspect: bool = True


@dataclass
class ImageResizeOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def resize(
    input_path: str,
    width: Optional[int] = None,
    height: Optional[int] = None,
    scale: Optional[float] = None,
    interpolation: str = "lanczos",
    maintain_aspect: bool = True,
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """缩放图片，返回新图片路径和尺寸。

    ⚠ 2026-10-02：`output_path` 之前在 `ImageResizeInput` 上声明了，
    但 `run()` 没往下传、`resize()` 也没有这个参数 —— 传了等于没传，
    输出恒定落在 `DEFAULT_OUTPUT_DIR`（值是 `"."`，即调用方的工作目录）。
    声明一个不兑现的字段比不声明更糟：调用方会以为产物在它指定的位置，
    然后在那个位置找不到文件。

    不传时行为与历史完全一致（`DEFAULT_OUTPUT_DIR` + 随机名），
    所以既有调用方零影响。
    """
    if not _has_pil():
        # 优雅降级：返回 mock 数据
        return _mock_resize(input_path, width, height, scale, maintain_aspect,
                            output_path)

    from PIL import Image

    # 验证输入文件
    if not os.path.exists(input_path):
        return {"error": f"文件不存在: {input_path}"}

    # 加载图片
    try:
        img = Image.open(input_path)
    except Exception as e:
        return {"error": f"无法打开图片: {e}"}

    orig_w, orig_h = img.size

    # 计算目标尺寸
    if scale is not None:
        width = int(orig_w * scale)
        height = int(orig_h * scale)
    elif width is None and height is None:
        return {"error": "必须指定 width、height 或 scale 之一"}
    elif maintain_aspect:
        if width is not None:
            ratio = width / orig_w
            height = int(orig_h * ratio)
        elif height is not None:
            ratio = height / orig_h
            width = int(orig_w * ratio)
    else:
        width = width or orig_w
        height = height or orig_h

    # 获取插值方法
    interp = INTERPOLATION_MAP.get(interpolation.lower(), 5)

    # 执行缩放
    try:
        resized = img.resize((width, height), interp)
    except Exception as e:
        return {"error": f"缩放失败: {e}"}

    # 保存结果
    if output_path:
        # 显式指定了位置就照办。父目录顺手建出来 ——
        # 「输出恒落 CWD」时 CWD 一定存在，所以从没暴露过这个问题；
        # 一旦开始尊重调用方，路径带不存在的目录就会变成保存失败。
        try:
            父目录 = os.path.dirname(os.path.abspath(output_path))
            if 父目录:
                os.makedirs(父目录, exist_ok=True)
        except (OSError, TypeError, ValueError) as e:
            return {"error": f"无法创建输出目录: {e}"}
    else:
        output_path = os.path.join(DEFAULT_OUTPUT_DIR,
                                   f"resized_{uuid.uuid4().hex[:8]}.png")
    try:
        resized.save(output_path)
    except Exception as e:
        return {"error": f"保存失败: {e}"}

    return {
        "output_path": output_path,
        "original_size": {"width": orig_w, "height": orig_h},
        "new_size": {"width": width, "height": height},
        "scale": scale or (width / orig_w),
    }


def _mock_resize(
    input_path: str,
    width: Optional[int],
    height: Optional[int],
    scale: Optional[float],
    maintain_aspect: bool,
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Mock 降级实现。"""
    orig_w, orig_h = 1920, 1080  # 假设原图尺寸

    # 没有指定任何尺寸时返回错误
    if width is None and height is None and scale is None:
        return {"error": "必须指定 width、height 或 scale 之一"}

    if scale is not None:
        width = int(orig_w * scale)
        height = int(orig_h * scale)
    elif maintain_aspect:
        if width is not None:
            ratio = width / orig_w
            height = int(orig_h * ratio)
        elif height is not None:
            ratio = height / orig_h
            width = int(orig_w * ratio)
    else:
        width = width or orig_w
        height = height or orig_h

    return {
        # 调用方指定了 output_path 就照着报，不指定才编一个 mock 名字。
        # 降级本身由 _mock / _warning 说明，不需要靠路径长相暗示。
        "output_path": output_path or f"mock_resized_{uuid.uuid4().hex[:8]}.png",
        "original_size": {"width": orig_w, "height": orig_h},
        "new_size": {"width": width, "height": height},
        "scale": scale or (width / orig_w),
        "_mock": True,
        "_warning": "PIL not available, using mock data",
    }


def run(input_data: ImageResizeInput) -> ImageResizeOutput:
    """执行图片缩放。"""
    result = resize(
        input_path=input_data.input_path,
        width=input_data.width,
        height=input_data.height,
        scale=input_data.scale,
        interpolation=input_data.interpolation,
        maintain_aspect=input_data.maintain_aspect,
        output_path=input_data.output_path,
    )
    if "error" in result:
        return ImageResizeOutput(result=None, metadata=result)
    return ImageResizeOutput(result=result, metadata={})


def to_dict(obj: ImageResizeOutput) -> Dict[str, Any]:
    """Serialize to dict."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> ImageResizeOutput:
    """Deserialize from dict."""
    if "error" in data:
        return ImageResizeOutput(result=None, metadata=data)
    return ImageResizeOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("image_resize", lambda inp: to_dict(run(inp)))
