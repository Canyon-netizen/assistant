"""html_to_markdown skill — HTML 转 Markdown。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

SKILL_NAME = "html_to_markdown"
SKILL_VERSION = "1.0.0"


def _has_markdown() -> bool:
    """检查 markdownify 库是否可用。"""
    try:
        import markdownify
        return True
    except ImportError:
        return False


@dataclass
class HtmlToMarkdownInput:
    html_text: str
    escape_asterisks: bool = True
    escape_backticks: bool = True
    heading_style: str = "atx"  # atx | setext
    code_language: Optional[str] = None


@dataclass
class HtmlToMarkdownOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def convert(
    html_text: str,
    escape_asterisks: bool = True,
    escape_backticks: bool = True,
    heading_style: str = "atx",
    code_language: Optional[str] = None,
) -> Dict[str, Any]:
    """将 HTML 转换为 Markdown。"""
    if _has_markdown():
        import markdownify
        md = markdownify.markdownify(
            html_text,
            heading_style=heading_style.upper(),
            code_language=code_language,
        )
        # markdownify 已处理完毕，不需要转义
        return {"markdown": md, "engine": "markdownify", "heading_style": heading_style}

    # 回退到简单转换
    md = _simple_convert(html_text, heading_style)
    if escape_asterisks:
        md = md.replace("*", r"\*")
    if escape_backticks:
        md = md.replace("`", r"\`")

    return {"markdown": md, "engine": "simple", "heading_style": heading_style}


def _simple_convert(html: str, heading_style: str = "atx") -> str:
    """简单的 HTML 到 Markdown 转换。"""
    md = html

    # 移除注释
    md = re.sub(r"<!--.*?-->", "", md, flags=re.DOTALL)

    # 代码块
    md = re.sub(r"<pre><code(?:\s+class=\"language-(\w+)\")?>(.*?)</code></pre>",
                lambda m: f"```{m.group(1) or ''}\n{m.group(2)}\n```", md, flags=re.DOTALL)

    # 行内代码
    md = re.sub(r"<code>(.*?)</code>", r"`\1`", md)

    # 标题
    if heading_style == "atx":
        md = re.sub(r"<h(\d)>(.*?)</h\1>", r"## \2", md)
    else:
        # setext 风格
        md = re.sub(r"<h1>(.*?)</h1>", r"\1\n=====\n", md)
        md = re.sub(r"<h2>(.*?)</h2>", r"\1\n-----\n", md)

    # 粗体
    md = re.sub(r"<(?:strong|b)>(.*?)</(?:strong|b)>", r"**\1**", md)

    # 斜体
    md = re.sub(r"<(?:em|i)>(.*?)</(?:em|i)>", r"*\1*", md)

    # 链接
    md = re.sub(r"<a(?:\s+href=\"([^\"]*)\")?>(.*?)</a>", r"[\2](\1)", md)

    # 图片
    md = re.sub(r"<img(?:\s+src=\"([^\"]*)\")?(?:\s+alt=\"([^\"]*)\")?.*?/?>",
                r"![\2](\1)", md)

    # 列表
    md = re.sub(r"<li>(.*?)</li>", r"- \1", md)
    md = re.sub(r"(<ul>|</ul>|<ol>|</ol>)", "\n", md)

    # 段落
    md = re.sub(r"<p>(.*?)</p>", r"\1\n\n", md, flags=re.DOTALL)

    # 换行
    md = re.sub(r"<br\s*/?>", "\n", md)

    # 清理
    md = re.sub(r"\n{3,}", "\n\n", md)
    md = md.strip()

    return md


def run(input_data: HtmlToMarkdownInput) -> HtmlToMarkdownOutput:
    """执行 HTML 到 Markdown 转换。"""
    result = convert(
        html_text=input_data.html_text,
        escape_asterisks=input_data.escape_asterisks,
        escape_backticks=input_data.escape_backticks,
        heading_style=input_data.heading_style,
        code_language=input_data.code_language,
    )
    if "error" in result:
        return HtmlToMarkdownOutput(result=None, metadata=result)
    return HtmlToMarkdownOutput(result=result, metadata={})


def to_dict(obj: HtmlToMarkdownOutput) -> Dict[str, Any]:
    """Serialize to dict."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> HtmlToMarkdownOutput:
    """Deserialize from dict."""
    if "error" in data:
        return HtmlToMarkdownOutput(result=None, metadata=data)
    return HtmlToMarkdownOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("html_to_markdown", lambda inp: to_dict(run(inp)))
