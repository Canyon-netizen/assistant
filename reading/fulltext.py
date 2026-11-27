"""jina Markdown 优先；失败时复用 A 的 PDF 文本获取。"""
from __future__ import annotations

import os
import tempfile
import time
import urllib.request
from pathlib import Path

from core.sections import is_reference_section
from db.arxiv_source import MIN_CACHED_BYTES, fetch_fulltext, fulltext_path, pdf_url_of


class FulltextError(RuntimeError):
    """jina 与 PDF 抽取均未取得全文。"""


def text_from_chunks(papers_conn, paper_id) -> tuple[str, str]:
    """只拼接正文，顺序沿用库内 seq，参考文献判据由 core.sections 维护。"""
    rows = papers_conn.execute(
        "SELECT section,text FROM chunks WHERE paper_id=? ORDER BY seq,id", (paper_id,))
    text = "\n\n".join(body.strip() for section, body in rows
                       if not is_reference_section(section) and body and body.strip())
    if not text:
        raise FulltextError("库里没有这篇的正文块")
    return text, "chunks"


def _http_get(url, *, timeout):
    # urllib 默认使用环境变量中的代理。
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.status, response.read().decode("utf-8")


def _cache_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def get_text(arxiv_id, *, dest_root=None, http_get=None, sleep=time.sleep) -> tuple[str, str]:
    cache = fulltext_path(arxiv_id, dest_root).with_suffix(".jina.md")
    jina_error = "尚未请求"
    try:
        if cache.is_file() and cache.stat().st_size >= MIN_CACHED_BYTES:
            return cache.read_text(encoding="utf-8"), "jina-cache"
    except (OSError, UnicodeError):
        # 缓存损坏或不可读时重新获取。
        pass
    getter = http_get if http_get is not None else _http_get
    url = "https://r.jina.ai/" + pdf_url_of(arxiv_id)
    for attempt in range(1, 4):
        try:
            status, text = getter(url, timeout=60)
            text = (text or "").strip()
            text_bytes = len(text.encode("utf-8"))
            # 本项目新增：D 只判非空；这里与缓存的最低字节数门槛一致。
            if status == 200 and text_bytes >= MIN_CACHED_BYTES:
                _cache_text(cache, text)
                return text, "jina"
            jina_error = (f"HTTP 200（正文只有 {text_bytes} 字节，少于 {MIN_CACHED_BYTES}）"
                          if status == 200 else f"HTTP {status}")
        except Exception as exc:
            jina_error = f"{type(exc).__name__}: {exc}"
        # D fetch_paper_markdown_via_jina 连最后一次失败也等待。
        sleep(2 * attempt)
    result = fetch_fulltext(arxiv_id, dest_root=dest_root)
    pdf_error = result.get("error")
    if result.get("ok"):
        try:
            return Path(result["path"]).read_text(encoding="utf-8"), "pymupdf"
        except (OSError, UnicodeError) as exc:
            pdf_error = f"{type(exc).__name__}: {exc}"
    raise FulltextError(f"全文获取失败：jina: {jina_error}; fetch_fulltext: {pdf_error}")
