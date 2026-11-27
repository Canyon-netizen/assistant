"""pdf_metadata skill — PDF 元数据提取。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SKILL_NAME = "pdf_metadata"
SKILL_VERSION = "1.0.0"


def _has_pypdf() -> bool:
    """检查 pypdf 是否可用。"""
    try:
        from pypdf import PdfReader
        return True
    except ImportError:
        return False


@dataclass
class PdfMetadataInput:
    pdf_path: str
    include_outline: bool = False


@dataclass
class PdfMetadataOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def get_metadata(pdf_path: str, include_outline: bool = False) -> Dict[str, Any]:
    """提取 PDF 元数据。

    ⚠ 依赖不可用时**如实返回 error，不返回编造的字段**。旧实现返回一个
    伪造的 mock 字典（page_count=10 / file_size=1MB / pdf_version="1.4"），
    而 `_warning` 键带下划线前缀、工作流引擎的 _ERROR_KEYS 是精确匹配 →
    一个根本不存在的文件被判成「成功提取到 10 页的 PDF」。
    """
    # 顺序要紧：文件不存在时先说文件不存在，不该先抱怨 pypdf 没装
    if not pdf_path:
        return {"error": "缺少 pdf_path 参数（收到空路径）"}
    if not os.path.exists(pdf_path):
        return {"error": f"文件不存在: {pdf_path}"}
    if not os.path.isfile(pdf_path):
        return {"error": f"不是文件: {pdf_path}"}

    if not _has_pypdf():
        return {"error": "需要 pypdf 才能提取 PDF 元数据: pip install pypdf",
                "pdf_path": pdf_path}

    from pypdf import PdfReader

    try:
        reader = PdfReader(pdf_path)
    except Exception as e:
        return {"error": f"无法打开 PDF: {e}"}

    # 提取元数据
    meta = reader.metadata or {}
    metadata = {
        "title": meta.get("/Title", ""),
        "author": meta.get("/Author", ""),
        "subject": meta.get("/Subject", ""),
        "creator": meta.get("/Creator", ""),
        "producer": meta.get("/Producer", ""),
        "creation_date": str(meta.get("/CreationDate", "")),
        "modification_date": str(meta.get("/ModDate", "")),
    }

    # 页面信息
    metadata["page_count"] = len(reader.pages)

    # 文档信息
    metadata["pdf_version"] = reader.pdf_version if hasattr(reader, "pdf_version") else None

    # 提取大纲（可选）
    if include_outline:
        try:
            outline = reader.outline
            metadata["outline"] = _flatten_outline(outline)
        except Exception:
            metadata["outline"] = []

    # 文件大小
    metadata["file_size"] = os.path.getsize(pdf_path)

    return metadata


def _flatten_outline(outline: List, level: int = 0) -> List[Dict[str, Any]]:
    """扁平化 PDF 大纲。"""
    items = []
    for item in outline:
        if isinstance(item, list):
            items.extend(_flatten_outline(item, level + 1))
        elif isinstance(item, dict):
            items.append({
                "title": item.get("/Title", ""),
                "level": level,
            })
        else:
            items.append({"title": str(item), "level": level})
    return items


def run(pdf_path: Any, include_outline: bool = False) -> Dict[str, Any]:
    """执行元数据提取，**返回 dict**。

    为什么不是 PdfMetadataOutput：工作流引擎的 `_result_error_signals` 第一行
    就是 `if not isinstance(result, dict): return []`（workflows/engine.py:205），
    返回 dataclass 等于把所有失败信号挡在引擎视野之外 —— 判据是「返回值 dict 的
    顶层 error 键」，所以这里必须直接给 dict，而不是在注册处套一层 to_dict
    （套了也只能救 router 那一条路，模块级 run() 依旧是引擎看不见的 dataclass）。

    Args:
        pdf_path: PDF 路径；也接受旧的 PdfMetadataInput / 它的 dict 形式
        include_outline: 是否提取大纲
    """
    if isinstance(pdf_path, PdfMetadataInput):
        include_outline = pdf_path.include_outline or include_outline
        pdf_path = pdf_path.pdf_path
    elif isinstance(pdf_path, dict):
        # 老调用方（含工作流 params 直传）会把整个输入 dict 塞进来，
        # 旧实现对此抛 AttributeError: 'dict' object has no attribute 'pdf_path'
        if "pdf_path" not in pdf_path:
            return {"error": f"缺少 pdf_path 参数: 收到 {sorted(pdf_path)}"}
        include_outline = bool(pdf_path.get("include_outline")) or include_outline
        pdf_path = pdf_path["pdf_path"]
    if not isinstance(pdf_path, str):
        return {"error": f"pdf_path 必须是字符串，收到 {type(pdf_path).__name__}: "
                         f"{pdf_path!r}"}
    return get_metadata(pdf_path, include_outline)


def to_dict(obj: Any) -> Dict[str, Any]:
    """Serialize to dict。run() 现在直接返回 dict，这里只做向后兼容。"""
    if isinstance(obj, dict):
        return obj
    if isinstance(obj, PdfMetadataOutput):
        if obj.result is None:
            return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
        return obj.result
    return {"error": f"无法序列化的返回值类型: {type(obj).__name__}"}


def from_dict(data: Dict[str, Any]) -> PdfMetadataOutput:
    """Deserialize from dict."""
    if "error" in data:
        return PdfMetadataOutput(result=None, metadata=data)
    return PdfMetadataOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router。

    直接注册 run：返回值已经是 dict，注册处不需要再包 to_dict 适配层
    （包一层只能救 router 这一条路，模块级 run() 仍是引擎看不见的形状）。
    """
    router.register("pdf_metadata", run)
