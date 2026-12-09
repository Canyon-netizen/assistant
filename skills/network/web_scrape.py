"""web_scrape skill — 无头浏览器抓取（playwright）+ 正文抽取（trafilatura/bs4）。"""
from __future__ import annotations

import html as _html
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

SKILL_NAME = "web_scrape"
SKILL_VERSION = "1.1.0"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 research-assistant/1.0"

_SCRIPT_RE = re.compile(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>")
_BLOCK_RE = re.compile(r"(?is)</?(p|div|br|li|h[1-6]|tr|section|article)[^>]*>")
_TAG_RE = re.compile(r"(?s)<[^>]+>")


def _fetch_static(url: str, timeout_ms: int) -> Dict[str, Any]:
    """无 playwright 时的降级：urllib 抓静态 HTML。"""
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout_ms / 1000) as r:
        body = r.read().decode("utf-8", errors="replace")
        return {"status": r.status, "final_url": r.url, "html": body}


def html_to_text(html: str, extract_main: bool = True) -> str:
    """HTML → 纯文本：先去脚本样式，再用 trafilatura 抽正文，最后 bs4 兜底。"""
    if extract_main:
        try:
            import trafilatura
            got = trafilatura.extract(
                html, include_comments=False, include_tables=True,
                favor_precision=True, output_format="txt",
            )
            if got and len(got) > 200:
                return got.strip()
        except ImportError:
            pass
    return _fallback_text(html)


def html_to_markdown(html: str, extract_main: bool = True) -> str:
    """HTML → Markdown，保留标题/列表/表格/链接。"""
    try:
        import trafilatura
        md = trafilatura.extract(
            html, include_comments=False, include_tables=True,
            favor_precision=True, output_format="markdown",
        )
        if md and len(md) > 200:
            return md.strip()
    except ImportError:
        pass
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        for t in soup(["script", "style", "nav", "footer", "aside"]):
            t.decompose()
        text = soup.get_text("\n", strip=True)
    except ImportError:
        text = _fallback_text(html)
    return "\n".join(l for l in text.splitlines() if l.strip())


def _fallback_text(html: str) -> str:
    """无第三方库时的朴素实现：块级标签转换行 + 剥标签。"""
    import html as _html_module
    import unicodedata
    body = _SCRIPT_RE.sub(" ", html)
    body = _BLOCK_RE.sub("\n", body)
    body = _TAG_RE.sub("", body)
    lines = [unicodedata.normalize("NFKC", _html_module.unescape(l)).strip() for l in body.splitlines()]
    return "\n".join(l for l in lines if l)


@dataclass
class WebScrapeInput:
    url: str
    wait_selector: Optional[str] = None
    timeout_ms: int = 20000
    wait_until: str = "networkidle"
    return_format: str = "markdown"
    extract_main: bool = True


@dataclass
class WebScrapeOutput:
    url: str
    final_url: str = ""
    status: int = 0
    title: str = ""
    html: str = ""
    text: str = ""
    elapsed_ms: int = 0


def run(input_data: WebScrapeInput) -> WebScrapeOutput:
    if not input_data.url.startswith(("http://", "https://")):
        raise ValueError(f"url 必须是 http(s)，收到 {input_data.url!r}")
    t0 = time.time()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        data = _fetch_static(input_data.url, input_data.timeout_ms)
    else:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(user_agent=UA)
                resp = page.goto(input_data.url, wait_until=input_data.wait_until, timeout=input_data.timeout_ms)
                if input_data.wait_selector:
                    page.wait_for_selector(input_data.wait_selector, timeout=input_data.timeout_ms)
                html = page.content()
                data = {
                    "status": resp.status if resp else 0,
                    "final_url": page.url,
                    "title": page.title(),
                    "html": html,
                }
            finally:
                browser.close()
    data["url"] = input_data.url
    data.setdefault("title", "")
    data.setdefault("html", "")
    data["elapsed_ms"] = int((time.time() - t0) * 1000)
    fmt = input_data.return_format
    if fmt == "text":
        data["text"] = html_to_text(data.get("html", ""), extract_main=input_data.extract_main)
        data.pop("html", None)
    elif fmt == "markdown":
        data["text"] = html_to_markdown(data.get("html", ""), extract_main=input_data.extract_main)
        data.pop("html", None)
    return WebScrapeOutput(
        url=data.get("url", input_data.url),
        final_url=data.get("final_url", input_data.url),
        status=data.get("status", 0),
        title=data.get("title", ""),
        html=data.get("html", ""),
        text=data.get("text", ""),
        elapsed_ms=data.get("elapsed_ms", 0),
    )


def to_dict(obj: WebScrapeOutput) -> Dict[str, Any]:
    return {
        "url": obj.url, "final_url": obj.final_url, "status": obj.status,
        "title": obj.title, "html": obj.html, "text": obj.text, "elapsed_ms": obj.elapsed_ms,
    }


def from_dict(data: Dict[str, Any]) -> WebScrapeOutput:
    return WebScrapeOutput(
        url=data.get("url", ""), final_url=data.get("final_url", ""),
        status=data.get("status", 0), title=data.get("title", ""),
        html=data.get("html", ""), text=data.get("text", ""),
        elapsed_ms=data.get("elapsed_ms", 0),
    )


def register(router):
    router.register("web_scrape", lambda inp: to_dict(run(inp)))
