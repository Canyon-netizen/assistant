"""markdown_render skill — Markdown 渲染。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

SKILL_NAME = "markdown_render"
SKILL_VERSION = "1.0.0"


def _has_markdown() -> bool:
    """检查 markdown 库是否可用。"""
    try:
        import markdown
        return True
    except ImportError:
        return False


def _has_mistune() -> bool:
    """检查 mistune 库是否可用。"""
    try:
        import mistune
        return True
    except ImportError:
        return False


@dataclass
class MarkdownRenderInput:
    markdown_text: str
    engine: str = "auto"  # auto | markdown | mistune | html
    extensions: Optional[list] = None
    output_format: str = "html"


@dataclass
class MarkdownRenderOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def render(
    markdown_text: str,
    engine: str = "auto",
    extensions: Optional[list] = None,
    output_format: str = "html",
) -> Dict[str, Any]:
    """渲染 Markdown 为 HTML 或其他格式。"""
    # 自动选择引擎
    if engine == "auto":
        if _has_markdown():
            engine = "markdown"
        elif _has_mistune():
            engine = "mistune"
        else:
            engine = "html"

    exts = extensions or []

    # markdown 库
    if engine == "markdown":
        import markdown
        try:
            html = markdown.markdown(markdown_text, extensions=exts)
            return {"html": html, "engine": "markdown", "extensions": exts}
        except Exception as e:
            return {"error": f"markdown 渲染失败: {e}"}

    # mistune 库
    elif engine == "mistune":
        import mistune
        try:
            md = mistune.create_markdown(plugins=exts)
            html = md(markdown_text)
            return {"html": html, "engine": "mistune", "extensions": exts}
        except Exception as e:
            return {"error": f"mistune 渲染失败: {e}"}

    # 简单 HTML 降级
    elif engine == "html":
        html = _simple_render(markdown_text)
        return {"html": html, "engine": "simple", "extensions": []}

    else:
        return {"error": f"不支持的引擎: {engine}"}


def _simple_render(text: str) -> str:
    """简单的 Markdown 到 HTML 转换（无外部依赖）。"""
    import re

    html = text

    # 转义 HTML
    html = html.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    # 代码块
    html = re.sub(r"```(\w*)\n(.*?)```", r'<pre><code class="language-\1">\2</code></pre>', html, flags=re.DOTALL)

    # 行内代码
    html = re.sub(r"`([^`]+)`", r"<code>\1</code>", html)

    # 标题
    for i in range(6, 0, -1):
        pattern = r"^" + r"#" * i + r"\s+(.+)$"
        replacement = r"<h" + str(i) + r">\1</h" + str(i) + ">"
        html = re.sub(pattern, replacement, html, flags=re.MULTILINE)

    # 粗体
    html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html)
    html = re.sub(r"__(.+?)__", r"<strong>\1</strong>", html)

    # 斜体
    html = re.sub(r"\*(.+?)\*", r"<em>\1</em>", html)
    html = re.sub(r"_(.+?)_", r"<em>\1</em>", html)

    # 链接
    html = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', html)

    # 图片
    html = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", r'<img src="\2" alt="\1">', html)

    # 列表
    html = re.sub(r"^\s*[-*]\s+(.+)$", r"<li>\1</li>", html, flags=re.MULTILINE)
    html = re.sub(r"(<li>.*</li>\n?)+", r"<ul>\g<0></ul>", html)

    # 段落
    html = re.sub(r"\n\n+", "</p><p>", html)
    html = f"<p>{html}</p>"

    return html


def run(input_data: MarkdownRenderInput) -> MarkdownRenderOutput:
    """执行 Markdown 渲染。"""
    result = render(
        markdown_text=input_data.markdown_text,
        engine=input_data.engine,
        extensions=input_data.extensions,
        output_format=input_data.output_format,
    )
    if "error" in result:
        return MarkdownRenderOutput(result=None, metadata=result)
    return MarkdownRenderOutput(result=result, metadata={})


def to_dict(obj: MarkdownRenderOutput) -> Dict[str, Any]:
    """Serialize to dict."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> MarkdownRenderOutput:
    """Deserialize from dict."""
    if "error" in data:
        return MarkdownRenderOutput(result=None, metadata=data)
    return MarkdownRenderOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("markdown_render", lambda inp: to_dict(run(inp)))
