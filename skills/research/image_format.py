"""image_format skill — 图片格式转换。"""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

SKILL_NAME = "image_format"
SKILL_VERSION = "1.0.0"

# 支持的输出格式
SUPPORTED_FORMATS = {"jpg", "jpeg", "png", "webp", "bmp", "gif", "tiff", "ppm"}

# 输出格式 → PIL 的 format key。
#
# ⚠ 2026-10-02 实测修掉的真 bug：原来是 `fmt.upper()`，于是 `jpg` 变成 `"JPG"`，
#   而 Pillow 注册的 key 是 `"JPEG"` —— **这个 skill 一直转不出 JPEG**，
#   每次都返回 `{"error": "保存失败: 'JPG'"}`。8 个格式里只有 jpg 坏
#   （jpeg/png/webp/bmp/gif/tiff/ppm 都能存），偏偏坏在最常用的那个别名上。
#
#   为什么藏了这么久：`tests/b6/test_image_format.py` 原先拿不存在的
#   `test.png` 去调 `convert()`，装了 Pillow 就早退成「文件不存在」，
#   只有在**没装** Pillow（走 mock）时才绿 —— 真实保存分支从来没被执行过。
#   改测试去跑真路径，第一条就撞上了它。
PIL_FORMAT = {
    "jpg": "JPEG",       # ← 唯一与 .upper() 不同的一处
    "jpeg": "JPEG",
    "png": "PNG",
    "webp": "WEBP",
    "bmp": "BMP",
    "gif": "GIF",
    "tiff": "TIFF",
    "ppm": "PPM",
}

DEFAULT_OUTPUT_DIR = "."


def _has_pil() -> bool:
    """检查 PIL 是否可用。"""
    try:
        from PIL import Image
        return True
    except ImportError:
        return False


@dataclass
class ImageFormatInput:
    input_path: str
    output_format: str
    output_path: Optional[str] = None
    quality: int = 95
    optimize: bool = True


@dataclass
class ImageFormatOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def convert(
    input_path: str,
    output_format: str,
    quality: int = 95,
    optimize: bool = True,
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """转换图片格式。

    ⚠ 2026-10-02：`output_path` 之前在 `ImageFormatInput` 上声明了，
    但 `run()` 没往下传、`convert()` 也没有这个参数 —— 传了等于没传，
    输出恒定落在 `DEFAULT_OUTPUT_DIR`（值是 `"."`，即调用方的工作目录）。
    声明一个不兑现的字段比不声明更糟：调用方会以为产物在它指定的位置，
    然后在那个位置找不到文件。

    不传时行为与历史完全一致（`DEFAULT_OUTPUT_DIR` + 原文件名），
    所以既有调用方零影响。
    """
    if not _has_pil():
        return _mock_convert(input_path, output_format, output_path)

    from PIL import Image

    # 验证输入
    if not os.path.exists(input_path):
        return {"error": f"文件不存在: {input_path}"}

    # 验证输出格式
    fmt = output_format.lower()
    if fmt not in SUPPORTED_FORMATS:
        return {"error": f"不支持的格式: {output_format}，支持: {SUPPORTED_FORMATS}"}

    # JPEG 不支持透明，转 RGB
    try:
        img = Image.open(input_path)
        orig_mode = img.mode
        if fmt in ("jpg", "jpeg") and img.mode in ("RGBA", "LA", "P"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "P":
                img = img.convert("RGBA")
            background.paste(img, mask=img.split()[-1] if img.mode in ("RGBA", "LA") else None)
            img = background
        elif img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
    except Exception as e:
        return {"error": f"无法打开图片: {e}"}

    # 构建输出路径
    if output_path:
        # 显式指定了位置就照办。父目录顺手建出来 ——
        # 原来「输出恒落 CWD」时 CWD 一定存在，所以从没暴露过这个问题；
        # 一旦开始尊重调用方，路径带不存在的目录就会变成保存失败。
        try:
            父目录 = os.path.dirname(os.path.abspath(output_path))
            if 父目录:
                os.makedirs(父目录, exist_ok=True)
        except (OSError, TypeError, ValueError) as e:
            return {"error": f"无法创建输出目录: {e}"}
    else:
        base, _ = os.path.splitext(os.path.basename(input_path))
        output_path = os.path.join(DEFAULT_OUTPUT_DIR, f"{base}.{fmt}")

    # 保存
    try:
        save_kwargs = {"format": PIL_FORMAT[fmt], "optimize": optimize}
        if fmt in ("jpg", "jpeg", "webp"):
            save_kwargs["quality"] = quality
        img.save(output_path, **save_kwargs)
    except Exception as e:
        return {"error": f"保存失败: {e}"}

    return {
        "output_path": output_path,
        "original_path": input_path,
        "output_format": fmt,
        "original_mode": orig_mode,
        "new_mode": img.mode,
    }


def _mock_convert(input_path: str, output_format: str,
                  output_path: Optional[str] = None) -> Dict[str, Any]:
    """Mock 降级实现。

    调用方指定了 `output_path` 就照着报，不指定才编一个 mock 名字。
    降级本身由 `_mock` / `_warning` 两个字段说明，不需要靠路径长相来暗示 ——
    降级时还编一个和请求无关的路径，仍然是在静默丢弃调用方的意图。
    """
    fmt = output_format.lower()
    if fmt not in SUPPORTED_FORMATS:
        return {"error": f"不支持的格式: {output_format}"}

    base, _ = os.path.splitext(os.path.basename(input_path))
    return {
        "output_path": output_path or f"mock_{base}.{fmt}",
        "original_path": input_path,
        "output_format": fmt,
        "original_mode": "RGBA",
        "new_mode": "RGB",
        "_mock": True,
        "_warning": "PIL not available, using mock data",
    }


def run(input_data: ImageFormatInput) -> ImageFormatOutput:
    """执行格式转换。"""
    result = convert(
        input_path=input_data.input_path,
        output_format=input_data.output_format,
        quality=input_data.quality,
        optimize=input_data.optimize,
        output_path=input_data.output_path,
    )
    if "error" in result:
        return ImageFormatOutput(result=None, metadata=result)
    return ImageFormatOutput(result=result, metadata={})


def to_dict(obj: ImageFormatOutput) -> Dict[str, Any]:
    """Serialize to dict."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> ImageFormatOutput:
    """Deserialize from dict."""
    if "error" in data:
        return ImageFormatOutput(result=None, metadata=data)
    return ImageFormatOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("image_format", lambda inp: to_dict(run(inp)))
