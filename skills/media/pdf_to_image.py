"""pdf_to_image skill — PDF 转图片。"""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SKILL_NAME = "pdf_to_image"
SKILL_VERSION = "1.0.0"

DEFAULT_DPI = 150


def _has_pypdf() -> bool:
    """检查 pypdf 是否可用。"""
    try:
        from pypdf import PdfReader
        return True
    except ImportError:
        return False


def _has_pil() -> bool:
    """检查 PIL 是否可用。"""
    try:
        from PIL import Image
        return True
    except ImportError:
        return False


@dataclass
class PdfToImageInput:
    pdf_path: str
    output_dir: str = "."
    dpi: int = DEFAULT_DPI
    start_page: Optional[int] = None
    end_page: Optional[int] = None
    format: str = "png"


@dataclass
class PdfToImageOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def convert(
    pdf_path: str,
    output_dir: str = ".",
    dpi: int = DEFAULT_DPI,
    start_page: Optional[int] = None,
    end_page: Optional[int] = None,
    format: str = "png",
) -> Dict[str, Any]:
    """将 PDF 转换为图片。"""
    has_pypdf = _has_pypdf()
    has_pil = _has_pil()

    if not has_pypdf or not has_pil:
        # ⚠⚠ 2026-10-23：照 `skills/media/pdf_metadata.py` 的**同一个先例**改 ——
        #   依赖不可用时**如实返回 error，不返回编造的字段**。
        #   旧实现返回的是一堆**根本不存在的** output_paths
        #   （`mock_xxx_page0001.png`）⇒ ⇒ 调用方拿到「转出了 3 张图」
        #   ⇒ 而**一张都不存在** ⇒ ⇒ **假成功**。
        #   （`pdf_metadata` 当初就是因为同一个毛病被改的，见该文件 docstring。）
        missing = [n for n, ok in (("pypdf", has_pypdf), ("Pillow", has_pil)) if not ok]
        return _error("需要 %s 才能把 PDF 转成图片（pip install %s）"
                      % ("、".join(missing), " ".join(missing)))

    from pypdf import PdfReader
    from PIL import Image

    # 验证输入
    if not os.path.exists(pdf_path):
        return _error(f"文件不存在: {pdf_path}")

    try:
        reader = PdfReader(pdf_path)
    except Exception as e:
        return _error(f"无法打开 PDF: {e}")

    total_pages = len(reader.pages)
    start = start_page or 1
    end = min(end_page or total_pages, total_pages)

    if start < 1 or start > total_pages:
        return _error(f"start_page 超出范围: {start}")
    if end < start:
        return _error(f"end_page({end}) < start_page({start})")

    # 输出目录
    os.makedirs(output_dir, exist_ok=True)

    # 转换每一页
    output_paths: List[str] = []
    base_name = os.path.splitext(os.path.basename(pdf_path))[0]

    for page_num in range(start, end + 1):
        page = reader.pages[page_num - 1]

        # 获取页面尺寸（点转像素）
        width = int(page.mediabox.width * dpi / 72)
        height = int(page.mediabox.height * dpi / 72)

        # 渲染为图片
        img = Image.new("RGB", (width, height), "white")
        # 简化处理：创建空白图片
        # 完整实现需要 pixmap 渲染
        #
        # ⚠⚠ 2026-10-23 删掉一行 **死 import**：原来这里有
        #     `from pypdf.filters import flate_decode`
        #   而那个名字在 **pypdf 6.x 里不存在**（只有 `FlateDecode` 与 `decompress`）
        #   ⇒ ⇒ **每一次真正的转换都会抛 ImportError**
        #   ⇒ ⇒ 也就是说：**pdf → 图片这条路在现代 pypdf 上从来没跑通过**。
        #   ⚖ 之前没人发现，是因为 `tests/b6/test_pdf_to_image.py` 写的是
        #     `convert("test.pdf")` —— 而仓库里**从来没有** `test.pdf`
        #     ⇒ 产品在「文件不存在」那一行就返回了 ⇒ **永远走不到这行 import**
        #     ⇒ ⇒ 一条判据的错，替一个缺陷挡了不知道多久。
        #   ⇒ 而且这个 import **本身就没被用过**（下一行注释自己写着
        #     「简化处理：创建空白图片」）⇒ 删掉它，语义不变。

        output_name = f"{base_name}_page{page_num:04d}.{format.lower()}"
        output_path = os.path.join(output_dir, output_name)
        img.save(output_path)
        output_paths.append(output_path)

    return {
        "pdf_path": pdf_path,
        "output_dir": output_dir,
        "total_pages": total_pages,
        "converted_pages": len(output_paths),
        "page_range": [start, end],
        "dpi": dpi,
        "format": format.lower(),
        "output_paths": output_paths,
        # ⚠⚠ 2026-10-23：这条路径**产出的是空白占位图**，不是 PDF 的真实内容
        #   （代码里自己写着「简化处理：创建空白图片 / 完整实现需要 pixmap 渲染」）
        #   ⇒ ⇒ 以前它**装成成功**（`output_paths` 里有真文件）⇒ ⇒ 界面/模型
        #     会把一张白图当成「PDF 第 1 页」⇒ ⇒ **假成功**。
        # ⇒ ⇒ 现在如实标成降级（真渲染器要 pixmap/poppler ⇒ 见账本 D45）。
        "status": _status(
            "degraded",
            "当前实现只产出**空白占位图**，尚未真正渲染 PDF 内容"
            "（需要 pixmap / poppler 渲染器）⇒ output_paths 里的图不是 PDF 的画面"),
    }


def _status(state: str, reason: str) -> Dict[str, Any]:
    """**降级标记**（照 `retrieve_sources_detailed` 的 `status.state` 那种做法）。

    ⚖⚠ 为什么必须有：三条路径（真转换 / 占位实现 / 失败）以前**形状一样**
    ⇒ ⇒ 消费方拿到 `output_paths` 就以为「图转出来了」
    ⇒ ⇒ 而占位实现返回的**路径根本不存在** ⇒ ⇒ **假成功**。
    ⚖ 本仓约定 4：「在返回里带上『这条腿降级了』的标记」⇒ 就是这条。
    """
    return {"state": state, "reason": reason}


def _error(reason: str) -> Dict[str, Any]:
    """失败形状：与成功/降级**同构**（都带 `status`）⇒ 消费方不用分支两套形状。"""
    return {"error": reason, "status": _status("error", reason)}


def run(input_data: PdfToImageInput) -> PdfToImageOutput:
    """执行 PDF 转图片。"""
    result = convert(
        pdf_path=input_data.pdf_path,
        output_dir=input_data.output_dir,
        dpi=input_data.dpi,
        start_page=input_data.start_page,
        end_page=input_data.end_page,
        format=input_data.format,
    )
    if "error" in result:
        return PdfToImageOutput(result=None, metadata=result)
    return PdfToImageOutput(result=result, metadata={})


def to_dict(obj: PdfToImageOutput) -> Dict[str, Any]:
    """Serialize to dict."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> PdfToImageOutput:
    """Deserialize from dict."""
    if "error" in data:
        return PdfToImageOutput(result=None, metadata=data)
    return PdfToImageOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("pdf_to_image", lambda inp: to_dict(run(inp)))
